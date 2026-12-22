"""
tests/test_feature1_multi_intent.py
--------------------------------------------------------------------------------
Feature 1 (Multi-Intent) live end-to-end tests:
  1. Single-intent fast path ("Where is ORD-102?")
  2. Multi-intent parallel execution without refund (order + policy)
  3. Multi-intent with auto-approved refund < $50 (policy + ORD-103)
  4. Multi-intent with HITL refund >= $50 (policy + ORD-101) -> pauses for
     manager approval, then combines both answers upon resume.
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

from src.database import RefundRecord, get_db

API_BASE_URL = "http://127.0.0.1:8000"


def _manager_auth_headers() -> dict[str, str]:
    env = dotenv_values(ROOT_DIR / ".env")
    user = env.get("MANAGER_USERNAME", "")
    pw = env.get("MANAGER_PASSWORD", "")
    assert user and pw, "MANAGER_USERNAME and MANAGER_PASSWORD must be set in .env"
    token = base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def _post_with_retry(client: httpx.Client, path: str, payload: dict, headers: dict | None = None, retries: int = 3) -> httpx.Response:
    for attempt in range(retries):
        resp = client.post(path, json=payload, headers=headers)
        if resp.status_code == 500 and "429" in resp.text and attempt < retries - 1:
            time.sleep(5)
            continue
        return resp
    return resp


def main():
    client = httpx.Client(base_url=API_BASE_URL, timeout=90.0)
    auth_headers = _manager_auth_headers()

    try:
        print("\n[1/4] Testing single-intent fast path...")
        r1 = _post_with_retry(client, "/api/chat", {"message": "Where is ORD-102?"})
        assert r1.status_code == 200, r1.text
        d1 = r1.json()
        assert d1["status"] == "completed" and d1["routed_agent"] == "order_agent", d1
        assert "TRK-54321" in d1["response"] or "UPS" in d1["response"], d1
        print(f"  OK: routed_agent={d1['routed_agent']} | {d1['response'][:110]}...")

        time.sleep(3)
        print("\n[2/4] Testing multi-intent (order + policy in parallel)...")
        r2 = _post_with_retry(
            client,
            "/api/chat",
            {"message": "Where is my order ORD-102 and what is your return policy?"},
        )
        assert r2.status_code == 200, r2.text
        d2 = r2.json()
        assert d2["status"] == "completed", d2
        assert d2["routed_agent"] and d2["routed_agent"].startswith("multi_intent:"), d2
        assert "order_agent" in d2["routed_agent"] and "policy_agent" in d2["routed_agent"], d2
        assert ("TRK-54321" in d2["response"] or "UPS" in d2["response"]) and "30" in d2["response"], d2
        print(f"  OK: routed_agent={d2['routed_agent']}")
        print(f"  Combined reply: {d2['response'][:220]}...")

        time.sleep(5)
        print("\n[3/4] Testing multi-intent with auto-approved refund (< $50)...")
        r3 = _post_with_retry(
            client,
            "/api/chat",
            {"message": "What is your warranty for electronics, and please refund my order ORD-103"},
        )
        assert r3.status_code == 200, r3.text
        d3 = r3.json()
        assert d3["status"] == "completed", d3
        assert d3["routed_agent"] and "policy_agent" in d3["routed_agent"] and "refund_agent" in d3["routed_agent"], d3
        assert "REF-" in d3["response"] and ("warranty" in d3["response"].lower() or "1-year" in d3["response"].lower() or "1\u2011year" in d3["response"].lower()), d3
        print(f"  OK: routed_agent={d3['routed_agent']}")
        print(f"  Combined reply: {d3['response'][:220]}...")

        time.sleep(5)
        print("\n[4/4] Testing multi-intent with HITL refund (>= $50) + Manager Approval...")
        r4 = _post_with_retry(
            client,
            "/api/chat",
            {"message": "What is your warranty for electronics, and please refund my order ORD-101"},
        )
        assert r4.status_code == 200, r4.text
        d4 = r4.json()
        assert d4["status"] == "interrupted", d4
        assert d4["interrupt_data"] and d4["interrupt_data"]["order_id"] == "ORD-101", d4
        assert d4["interrupt_data"]["amount"] == 129.99, d4
        print(f"  OK: Paused for manager approval (routed_agent={d4['routed_agent']}, amount=${d4['interrupt_data']['amount']})")

        time.sleep(3)
        r4_res = _post_with_retry(
            client,
            "/api/resume",
            {
                "thread_id": d4["thread_id"],
                "action": "approve",
                "feedback": "feature1 multi-intent test approval",
            },
            headers=auth_headers,
        )
        assert r4_res.status_code == 200, r4_res.text
        d4_res = r4_res.json()
        assert d4_res["status"] == "completed", d4_res
        assert "REF-" in d4_res["response"] and "129.99" in d4_res["response"], d4_res
        assert "warranty" in d4_res["response"].lower() or "1-year" in d4_res["response"].lower() or "1\u2011year" in d4_res["response"].lower(), d4_res
        print(f"  OK: Resumed & combined warranty + approved refund!")
        print(f"  Combined reply: {d4_res['response'][:240]}...")

        print("\nALL FEATURE 1 MULTI-INTENT TESTS PASSED!")
    finally:
        with get_db() as session:
            session.query(RefundRecord).filter(
                RefundRecord.manager_feedback.in_([
                    "Auto-approved (< $50 threshold, verified order)",
                    "feature1 multi-intent test approval",
                ])
            ).delete(synchronize_session=False)


if __name__ == "__main__":
    main()
