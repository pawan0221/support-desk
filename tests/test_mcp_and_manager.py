"""
tests/test_mcp_and_manager.py
--------------------------------------------------------------------------------
Verification suite for:
  Part 1 (MCP):
    - "Where is ORD-102?" uses MCP server tools (lookup_order / track_shipment).
  Part 2 (/manager login page & protected APIs):
    - "/" stays customer chat with no approve/reject controls.
    - "/manager" serves the separate manager login page (no browser storage).
    - Manager endpoints refuse requests with no login (401) and wrong password (401).
    - Refund >= $50 appears in GET /api/manager/pending, approves via POST /api/resume,
      refuses a second approval, and appears in customer chat history.
    - Damaged-item photo upload creates an open ticket visible in GET /api/manager/pending,
      resolves via POST /api/tickets/{ticket_id}/resolve, and refuses a second decision.
--------------------------------------------------------------------------------
"""

import base64
import sys
import time
from pathlib import Path

import httpx
from dotenv import dotenv_values

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.database import RefundRecord, SupportTicket, get_db

API_BASE_URL = "http://127.0.0.1:8000"

# Minimal valid 1x1 PNG bytes
TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
    b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _auth_header(username: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def _manager_headers() -> dict[str, str]:
    env = dotenv_values(ROOT_DIR / ".env")
    user = env.get("MANAGER_USERNAME", "")
    pw = env.get("MANAGER_PASSWORD", "")
    assert user and pw, "MANAGER_USERNAME and MANAGER_PASSWORD must be set in .env"
    return _auth_header(user, pw)


def _request_with_retry(
    client: httpx.Client,
    method: str,
    path: str,
    retries: int = 3,
    **kwargs,
) -> httpx.Response:
    for attempt in range(retries):
        resp = client.request(method, path, **kwargs)
        if resp.status_code == 500 and "429" in resp.text and attempt < retries - 1:
            time.sleep(5)
            continue
        return resp
    return resp


def main():
    client = httpx.Client(base_url=API_BASE_URL, timeout=90.0)
    mgr_headers = _manager_headers()
    wrong_headers = _auth_header("wrong_manager_user", "wrong_password_test")
    created_tickets: list[str] = []
    uploaded_paths: list[Path] = []

    try:
        print("\n[1/5] Testing '/' and '/manager' HTML pages...")
        r_home = client.get("/")
        assert r_home.status_code == 200
        assert "Waiting for manager approval" in r_home.text
        assert "Approve Refund" not in r_home.text
        assert "Reject Refund" not in r_home.text
        assert "openManagerDesk" not in r_home.text
        assert "/api/resume" not in r_home.text

        r_mgr = client.get("/manager")
        assert r_mgr.status_code == 200
        assert "Manager Login" in r_mgr.text
        assert "Logout" in r_mgr.text and "Refresh" in r_mgr.text
        assert "/api/manager/pending" in r_mgr.text
        assert "localStorage" not in r_mgr.text and "sessionStorage" not in r_mgr.text
        print("  OK: '/' has no approve/reject controls; '/manager' serves clean login & portal.")

        print("\n[2/5] Testing MCP tool call via 'Where is ORD-102?'...")
        r_ord = _request_with_retry(client, "POST", "/api/chat", json={"message": "Where is ORD-102?"})
        assert r_ord.status_code == 200, r_ord.text
        d_ord = r_ord.json()
        assert d_ord["status"] == "completed" and d_ord["routed_agent"] == "order_agent", d_ord
        assert "TRK-54321" in d_ord["response"] or "UPS" in d_ord["response"], d_ord
        print(f"  OK: routed_agent={d_ord['routed_agent']} | {d_ord['response'][:110]}...")

        print("\n[3/5] Testing manager endpoints with NO login and WRONG password...")
        protected = [
            ("GET", "/api/manager/pending", None),
            ("GET", "/api/tickets", None),
            ("POST", "/api/resume", {"thread_id": "nonexistent", "action": "approve", "feedback": ""}),
            ("POST", "/api/tickets/TICK-0000/resolve", {"action": "approve", "feedback": ""}),
        ]
        for method, path, body in protected:
            r_no = client.request(method, path, json=body)
            r_bad = client.request(method, path, json=body, headers=wrong_headers)
            assert r_no.status_code == 401, (method, path, r_no.status_code, r_no.text)
            assert r_bad.status_code == 401, (method, path, r_bad.status_code, r_bad.text)
        print("  OK: All 4 manager endpoints returned 401 for missing login and wrong password.")

        time.sleep(3)
        print("\n[4/5] Testing refund >= $50 (ORD-101) -> approve on /manager -> customer history...")
        r_ref = _request_with_retry(
            client,
            "POST",
            "/api/chat",
            json={"message": "Please refund my order ORD-101"},
        )
        assert r_ref.status_code == 200, r_ref.text
        d_ref = r_ref.json()
        assert d_ref["status"] == "interrupted" and d_ref["interrupt_data"]["amount"] == 129.99, d_ref
        tid = d_ref["thread_id"]

        r_pending = client.get("/api/manager/pending", headers=mgr_headers)
        assert r_pending.status_code == 200, r_pending.text
        pending_threads = [p["thread_id"] for p in r_pending.json()["paused_refunds"]]
        assert tid in pending_threads, r_pending.json()
        print(f"  OK: Paused refund thread {tid} ($129.99) listed in GET /api/manager/pending.")

        r_approve = client.post(
            "/api/resume",
            headers=mgr_headers,
            json={"thread_id": tid, "action": "approve", "feedback": "Approved in manager portal test"},
        )
        assert r_approve.status_code == 200, r_approve.text
        d_app = r_approve.json()
        assert d_app["status"] == "completed" and "REF-" in d_app["response"], d_app

        r_dup = client.post(
            "/api/resume",
            headers=mgr_headers,
            json={"thread_id": tid, "action": "approve", "feedback": "Duplicate attempt"},
        )
        assert r_dup.status_code == 400, r_dup.text

        r_hist = client.get(f"/api/history/{tid}")
        assert r_hist.status_code == 200, r_hist.text
        hist = r_hist.json()
        assert hist["state"]["human_approval_decision"] == "approve", hist
        assert "approved" in hist["messages"][-1]["content"].lower(), hist
        print(f"  OK: Approved {tid}; duplicate attempt blocked (400); customer chat updated with decision.")

        time.sleep(3)
        print("\n[5/5] Testing damaged-item photo claim -> decide on /manager...")
        up = client.post("/api/upload", files={"file": ("test_damage.png", TINY_PNG, "image/png")})
        assert up.status_code == 200, up.text
        up_data = up.json()
        uploaded_file = ROOT_DIR / up_data["file_url"].lstrip("/")
        uploaded_paths.append(uploaded_file)

        r_dmg = _request_with_retry(
            client,
            "POST",
            "/api/chat",
            json={
                "message": "My keyboard from ORD-101 arrived broken, here is the photo",
                "attachment": up_data,
            },
        )
        assert r_dmg.status_code == 200, r_dmg.text
        d_dmg = r_dmg.json()
        ticket_id = d_dmg.get("ticket_id")
        assert ticket_id and ticket_id.startswith("TICK-"), d_dmg
        created_tickets.append(ticket_id)

        r_pending_2 = client.get("/api/manager/pending", headers=mgr_headers)
        assert r_pending_2.status_code == 200, r_pending_2.text
        dmg_ids = [t["ticket_id"] for t in r_pending_2.json()["damaged_tickets"]]
        assert ticket_id in dmg_ids, r_pending_2.json()
        print(f"  OK: Damaged-item ticket {ticket_id} with photo listed in GET /api/manager/pending.")

        r_res_tkt = client.post(
            f"/api/tickets/{ticket_id}/resolve",
            headers=mgr_headers,
            json={"action": "approve", "feedback": "Damage confirmed in photo"},
        )
        assert r_res_tkt.status_code == 200, r_res_tkt.text
        assert r_res_tkt.json()["status"] == "Resolved - Refund Approved", r_res_tkt.json()

        r_res_dup = client.post(
            f"/api/tickets/{ticket_id}/resolve",
            headers=mgr_headers,
            json={"action": "approve", "feedback": "Duplicate attempt"},
        )
        assert r_res_dup.status_code == 409, r_res_dup.text
        print(f"  OK: Ticket {ticket_id} approved; duplicate decision blocked (409 Conflict).")

        print("\nALL MCP AND MANAGER PORTAL TESTS PASSED!")
    finally:
        with get_db() as session:
            if created_tickets:
                session.query(SupportTicket).filter(
                    SupportTicket.ticket_id.in_(created_tickets)
                ).delete(synchronize_session=False)
            session.query(RefundRecord).filter(
                RefundRecord.manager_feedback.in_([
                    "Approved in manager portal test",
                    "Damage confirmed in photo",
                ])
            ).delete(synchronize_session=False)
        for path in uploaded_paths:
            if path.exists():
                path.unlink()


if __name__ == "__main__":
    main()
