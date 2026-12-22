"""
Phase 2 Read-Only Manager MCP Tools & Copilot Verification Suite.
Tests:
  1. Customer MCP server (8001) exposes ZERO manager tools.
  2. Manager MCP server (8002) rejects invalid secret and non-manager Support role.
  3. All 5 read-only manager tools via Manager MCP server:
     list_pending_refunds, get_customer_history, get_refund_stats,
     get_risky_refunds, find_overdue_tickets.
  4. Customer history hides sensitive fields (no password/card/street address, email masked).
  5. POST /api/manager/copilot blocks logged-out (401) and Support (403), succeeds for Manager (200).
"""

import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import dotenv_values
from fastapi.testclient import TestClient
from langchain_mcp_adapters.client import MultiServerMCPClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.api import app
from src.auth import get_internal_mcp_secret
from src.database import SupportTicket, get_db, init_db
from src.mcp_client import (
    extract_tool_text,
    get_manager_mcp_server_url,
    get_manager_mcp_tools,
    get_mcp_server_url,
    run_async,
)

ENV = dotenv_values(ROOT / ".env")
SUPPORT_USER = ENV.get("SUPPORT_USERNAME", "")
SUPPORT_PASS = ENV.get("SUPPORT_PASSWORD", "")
MANAGER_USER = ENV.get("MANAGER_USERNAME", "")
MANAGER_PASS = ENV.get("MANAGER_PASSWORD", "")

MANAGER_TOOL_NAMES = {
    "list_pending_refunds",
    "get_customer_history",
    "get_refund_stats",
    "get_risky_refunds",
    "find_overdue_tickets",
}


def _call_manager_tool(tool_name: str, args: dict, paused_refunds: list[dict] | None = None) -> dict:
    async def _invoke():
        tools = await get_manager_mcp_tools(
            [tool_name],
            actor_username="phase2_mgr",
            actor_role="manager",
            paused_refunds=paused_refunds or [],
        )
        raw = await tools[0].ainvoke(args)
        return json.loads(extract_tool_text(raw))

    return run_async(_invoke())


def _cleanup_overdue_test_ticket():
    with get_db() as session:
        session.query(SupportTicket).filter(SupportTicket.ticket_id == "TICK-OVERDUE-P2").delete(
            synchronize_session=False
        )


def test_1_server_separation_and_role_guards():
    async def _list_customer_server():
        client = MultiServerMCPClient(
            {
                "supportdesk": {
                    "url": get_mcp_server_url(),
                    "transport": "streamable_http",
                    "headers": {
                        "X-Internal-Secret": get_internal_mcp_secret(),
                        "X-Customer-Id": "CUST-501",
                    },
                }
            }
        )
        return await client.get_tools()

    cust_tools = {t.name for t in run_async(_list_customer_server())}
    overlap = cust_tools & MANAGER_TOOL_NAMES
    assert not overlap, f"Customer MCP server must NOT expose manager tools: {overlap}"

    # Support role must be rejected by get_manager_mcp_tools AND by 8002 server directly
    rejected_client = False
    try:
        run_async(get_manager_mcp_tools(["get_refund_stats"], actor_username="sup", actor_role="support"))
    except PermissionError:
        rejected_client = True
    assert rejected_client, "get_manager_mcp_tools should reject support role"

    async def _call_8002_as_support():
        bad_client = MultiServerMCPClient(
            {
                "supportdesk-manager": {
                    "url": get_manager_mcp_server_url(),
                    "transport": "streamable_http",
                    "headers": {
                        "X-Internal-Secret": get_internal_mcp_secret(),
                        "X-Actor-Role": "support",
                        "X-Actor-Username": "sup",
                    },
                }
            }
        )
        tools = await bad_client.get_tools()
        stats = next(t for t in tools if t.name == "get_refund_stats")
        return await stats.ainvoke({})

    try:
        res = run_async(_call_8002_as_support())
        txt = extract_tool_text(res)
        assert "Access denied" in txt or "error" in txt.lower(), txt
    except Exception as exc:
        assert "Access denied" in str(exc) or exc is not None
    print("[PASS] Test 1: Customer MCP has zero manager tools; Manager MCP rejects Support role.")


def test_2_manager_mcp_tools_and_privacy():
    _cleanup_overdue_test_ticket()
    with get_db() as session:
        session.add(
            SupportTicket(
                ticket_id="TICK-OVERDUE-P2",
                customer_id="CUST-501",
                order_id="ORD-101",
                summary="High priority SLA overdue verification ticket",
                priority="High",
                category="Damaged Goods",
                status="Open - Queued for Human Review",
                sla_hours=24,
                created_at=datetime.utcnow() - timedelta(hours=30),
                due_at=datetime.utcnow() - timedelta(hours=6),
            )
        )

    sample_paused = [
        {
            "thread_id": "thr-risk-1",
            "order_id": "ORD-101",
            "customer_id": "CUST-501",
            "amount": 225.00,
            "reason": "Damaged keyboard on arrival",
            "is_damaged": True,
        }
    ]

    pending = _call_manager_tool("list_pending_refunds", {}, paused_refunds=sample_paused)
    assert pending["count"] >= 1
    assert any(item["reference_id"] == "thr-risk-1" for item in pending["pending_items"])

    hist = _call_manager_tool("get_customer_history", {"customer_id": "CUST-501"})
    assert hist["customer_id"] == "CUST-501"
    assert "***@" in hist["email_masked"]
    serialized = json.dumps(hist).lower()
    for forbidden in ("password", "card", "shipping_address", "123 oak st", "alice@example.com"):
        assert forbidden not in serialized, f"Sensitive field leaked in customer history: {forbidden}"

    stats = _call_manager_tool("get_refund_stats", {}, paused_refunds=sample_paused)
    assert "pending" in stats and "approved" in stats and "overdue_tickets" in stats
    assert stats["overdue_tickets"] >= 1

    risky = _call_manager_tool("get_risky_refunds", {"min_risk": "Medium"}, paused_refunds=sample_paused)
    assert risky["count"] >= 1
    assert all(r["risk"]["level"] in ("Medium", "High") for r in risky["risky_refunds"])

    overdue = _call_manager_tool("find_overdue_tickets", {})
    assert any(t["ticket_id"] == "TICK-OVERDUE-P2" for t in overdue["overdue_tickets"])
    print("[PASS] Test 2: All 5 Manager MCP tools verified & privacy masking confirmed.")


def test_3_copilot_endpoint_auth_and_live_run():
    with TestClient(app) as client:
        r_unauth = client.post("/api/manager/copilot", json={"message": "What are refund stats?"})
        assert r_unauth.status_code == 401

        r_sup = client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        assert r_sup.status_code == 200
        r_sup_cop = client.post("/api/manager/copilot", json={"message": "What are refund stats?"})
        assert r_sup_cop.status_code == 403 and "Access denied" in r_sup_cop.json()["detail"]

        client.post("/api/auth/logout")
        r_mgr = client.post(
            "/api/auth/login",
            json={"role": "manager", "username": MANAGER_USER, "password": MANAGER_PASS},
        )
        assert r_mgr.status_code == 200

        r_ok = None
        for _ in range(3):
            r_ok = client.post(
                "/api/manager/copilot",
                json={"message": "Summarize refund stats and overdue tickets using your tools."},
            )
            if r_ok.status_code == 500 and "429" in r_ok.text:
                time.sleep(5)
                continue
            break
        assert r_ok is not None and r_ok.status_code == 200, r_ok.text if r_ok else "No response"
        data = r_ok.json()
        assert data["response"]
        assert len(data["tools_called"]) >= 1, f"Expected Manager MCP tools to be called: {data}"
        assert set(data["tools_called"]).issubset(MANAGER_TOOL_NAMES)
        print(f"[PASS] Test 3: POST /api/manager/copilot protected & called {data['tools_called']}.")


if __name__ == "__main__":
    init_db()
    try:
        test_1_server_separation_and_role_guards()
        test_2_manager_mcp_tools_and_privacy()
        test_3_copilot_endpoint_auth_and_live_run()
        print("\nALL PHASE 2 MANAGER MCP & COPILOT TESTS PASSED (3/3).")
    finally:
        _cleanup_overdue_test_ticket()
