"""
tests/test_role_login.py
--------------------------------------------------------------------------------
End-to-end verification for unified /login with Support & Manager roles:
  1. "/" redirects to /login; /login shows Support & Manager tabs; no allow-all CORS.
  2. Opening /manager, /support, and APIs without login is blocked (302 / 401).
  3. Wrong password returns 401 with a clear error message and no session cookie.
  4. Logging in as Support issues an HttpOnly, SameSite=Strict, 8-hour cookie,
     allows chat on /support (and requests a >= $50 refund), and gets "Access denied"
     (403) on /manager and all manager APIs.
  5. Switching account to Manager allows opening /manager and approving the
     pending refund, updating customer chat history.
--------------------------------------------------------------------------------
"""

import sys
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.database import RefundRecord, get_db

API_BASE_URL = "http://127.0.0.1:8000"


def _post_with_retry(client: httpx.Client, path: str, payload: dict, retries: int = 3) -> httpx.Response:
    for attempt in range(retries):
        resp = client.post(path, json=payload)
        if resp.status_code == 500 and "429" in resp.text and attempt < retries - 1:
            time.sleep(5)
            continue
        return resp
    return resp


def main():
    env = dotenv_values(ROOT_DIR / ".env")
    sup_user = env.get("SUPPORT_USERNAME", "")
    sup_pass = env.get("SUPPORT_PASSWORD", "")
    mgr_user = env.get("MANAGER_USERNAME", "")
    mgr_pass = env.get("MANAGER_PASSWORD", "")
    assert sup_user and sup_pass and mgr_user and mgr_pass and env.get("SESSION_SECRET")

    client = httpx.Client(base_url=API_BASE_URL, timeout=90.0, follow_redirects=False)

    try:
        print("\n[1/5] Testing '/', '/login', and CORS removal...")
        r_root = client.get("/")
        assert r_root.status_code == 302 and r_root.headers.get("location") == "/login", r_root.status_code
        r_login_page = client.get("/login", headers={"Origin": "http://example.com"})
        assert r_login_page.status_code == 200
        assert "Support" in r_login_page.text and "Manager" in r_login_page.text
        assert r_login_page.headers.get("access-control-allow-origin") is None
        print("  OK: '/' redirects to /login (302); /login serves both role tabs; no allow-all CORS.")

        print("\n[2/5] Testing pages & APIs WITHOUT login...")
        assert client.get("/support").status_code == 302
        assert client.get("/manager").status_code == 302
        for method, path, body in [
            ("GET", "/api/auth/me", None),
            ("POST", "/api/chat", {"message": "Where is ORD-102?"}),
            ("GET", "/api/manager/pending", None),
            ("GET", "/api/tickets", None),
            ("POST", "/api/resume", {"thread_id": "x", "action": "approve"}),
        ]:
            r_unauth = client.request(method, path, json=body)
            assert r_unauth.status_code == 401, (method, path, r_unauth.status_code, r_unauth.text)
        print("  OK: /support and /manager redirect (302); all protected APIs return 401 without login.")

        print("\n[3/5] Testing WRONG password for Support and Manager...")
        r_bad_sup = client.post(
            "/api/auth/login",
            json={"role": "support", "username": sup_user, "password": "wrong_password_1"},
        )
        r_bad_mgr = client.post(
            "/api/auth/login",
            json={"role": "manager", "username": mgr_user, "password": "wrong_password_2"},
        )
        assert r_bad_sup.status_code == 401 and "Invalid" in r_bad_sup.json()["detail"], r_bad_sup.text
        assert r_bad_mgr.status_code == 401 and "Invalid" in r_bad_mgr.json()["detail"], r_bad_mgr.text
        assert "supportdesk_session" not in client.cookies
        print(f"  OK: Wrong password refused (401) -> '{r_bad_sup.json()['detail']}'")

        print("\n[4/5] Logging in as Support -> using chat -> checking /manager access denied...")
        r_sup_login = client.post(
            "/api/auth/login",
            json={"role": "support", "username": sup_user, "password": sup_pass},
        )
        assert r_sup_login.status_code == 200, r_sup_login.text
        set_cookie = r_sup_login.headers.get("set-cookie", "")
        assert "supportdesk_session=" in set_cookie
        assert "HttpOnly" in set_cookie and "SameSite=strict" in set_cookie and "Max-Age=28800" in set_cookie, set_cookie

        r_sup_page = client.get("/support")
        assert r_sup_page.status_code == 200
        assert "Switch account" in r_sup_page.text and "Logout" in r_sup_page.text

        # Chat as Support (order inquiry + >= $50 refund request)
        r_chat = _post_with_retry(client, "/api/chat", {"message": "Where is ORD-102?"})
        assert r_chat.status_code == 200 and r_chat.json()["routed_agent"] == "order_agent", r_chat.text

        time.sleep(3)
        r_ref = _post_with_retry(client, "/api/chat", {"message": "Please refund my order ORD-101"})
        assert r_ref.status_code == 200, r_ref.text
        d_ref = r_ref.json()
        assert d_ref["status"] == "interrupted" and d_ref["interrupt_data"]["amount"] == 129.99, d_ref
        tid = d_ref["thread_id"]
        print(f"  OK: Support used /support chat & requested $129.99 refund (paused thread {tid}).")

        # Support must get Access Denied (403) on /manager and manager APIs
        r_mgr_as_sup = client.get("/manager")
        assert r_mgr_as_sup.status_code == 403 and "Access Denied" in r_mgr_as_sup.text, r_mgr_as_sup.status_code
        for method, path, body in [
            ("GET", "/api/manager/pending", None),
            ("GET", "/api/tickets", None),
            ("POST", "/api/resume", {"thread_id": tid, "action": "approve"}),
            ("POST", "/api/tickets/TICK-0000/resolve", {"action": "approve"}),
        ]:
            r_denied = client.request(method, path, json=body)
            assert r_denied.status_code == 403 and "Access denied" in r_denied.json()["detail"], (
                method,
                path,
                r_denied.status_code,
                r_denied.text,
            )
        print("  OK: Support received 403 Access Denied on /manager and all manager APIs.")

        print("\n[5/5] Switching account to Manager -> approving pending refund...")
        r_logout = client.post("/api/auth/logout")
        assert r_logout.status_code == 200

        r_mgr_login = client.post(
            "/api/auth/login",
            json={"role": "manager", "username": mgr_user, "password": mgr_pass},
        )
        assert r_mgr_login.status_code == 200 and r_mgr_login.json()["role"] == "manager", r_mgr_login.text

        r_mgr_page = client.get("/manager")
        assert r_mgr_page.status_code == 200
        assert "Switch account" in r_mgr_page.text and "Logout" in r_mgr_page.text

        r_pending = client.get("/api/manager/pending")
        assert r_pending.status_code == 200, r_pending.text
        assert any(p["thread_id"] == tid for p in r_pending.json()["paused_refunds"]), r_pending.json()

        r_approve = client.post(
            "/api/resume",
            json={"thread_id": tid, "action": "approve", "feedback": "Role login test approval"},
        )
        assert r_approve.status_code == 200, r_approve.text
        assert r_approve.json()["status"] == "completed" and "REF-" in r_approve.json()["response"]

        r_hist = client.get(f"/api/history/{tid}")
        assert r_hist.status_code == 200
        assert r_hist.json()["state"]["human_approval_decision"] == "approve"
        print(f"  OK: Manager approved paused refund {tid}; decision recorded in chat history.")

        print("\nALL TWO-ROLE LOGIN TESTS PASSED!")
    finally:
        with get_db() as session:
            session.query(RefundRecord).filter(
                RefundRecord.manager_feedback == "Role login test approval"
            ).delete(synchronize_session=False)


if __name__ == "__main__":
    main()
