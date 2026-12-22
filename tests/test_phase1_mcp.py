"""
tests/test_phase1_mcp.py
--------------------------------------------------------------------------------
Phase 1 verification suite:
  1. MCP streamable-HTTP server on 127.0.0.1:8001 exposes all 7 tools.
  2. Each agent receives only its allowed subset of MCP tools.
  3. cancel_order refuses shipped/delivered orders and requires confirmation
     before cancelling a 'Processing' order (ORD-104).
  4. Live end-to-end chat workflows through http://127.0.0.1:8000/api/chat:
     - Order lookup (ORD-102)
     - Policy search (return policy)
     - Refund status check (ORD-103)
     - Ticket creation + follow-up lookup
     - Two-turn cancellation confirmation (ORD-104)
--------------------------------------------------------------------------------
"""

import asyncio
import json
import os
import sys
from pathlib import Path

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.agents.order_agent import ORDER_AGENT_TOOL_NAMES
from src.agents.policy_agent import POLICY_AGENT_TOOL_NAMES
from src.agents.ticket_agent import TICKET_AGENT_TOOL_NAMES
from src.database import Order, SupportTicket, get_db
from src.mcp_client import extract_tool_text, get_mcp_tools


API_BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:8000")

ALL_EXPECTED_TOOLS = {
    "lookup_order",
    "track_shipment",
    "create_support_ticket",
    "lookup_ticket",
    "check_refund_status",
    "cancel_order",
    "search_policy",
}


async def test_mcp_tools_and_allowlists():
    print("\n[1/3] Checking MCP server tools & per-agent allowlists...")
    all_tools = await get_mcp_tools(ALL_EXPECTED_TOOLS)
    assert {t.name for t in all_tools} == ALL_EXPECTED_TOOLS
    print(f"  OK: MCP server exposes all 7 tools: {sorted(ALL_EXPECTED_TOOLS)}")

    order_tools = await get_mcp_tools(ORDER_AGENT_TOOL_NAMES)
    assert {t.name for t in order_tools} == {
        "lookup_order",
        "track_shipment",
        "cancel_order",
        "check_refund_status",
        "create_support_ticket",
    }

    policy_tools = await get_mcp_tools(POLICY_AGENT_TOOL_NAMES)
    assert {t.name for t in policy_tools} == {
        "search_policy",
        "create_support_ticket",
    }

    ticket_tools = await get_mcp_tools(TICKET_AGENT_TOOL_NAMES)
    assert {t.name for t in ticket_tools} == {
        "create_support_ticket",
        "lookup_ticket",
    }
    print("  OK: Order (5), Policy (2), and Ticket (2) tool allowlists verified.")

    tool_map = {t.name: t for t in all_tools}

    # Test cancel_order Python guardrails via MCP
    delivered_res = json.loads(
        extract_tool_text(await tool_map["cancel_order"].ainvoke({"order_id": "ORD-101", "confirmed": True}))
    )
    assert delivered_res["cancelled"] is False
    print(f"  OK: cancel_order refused Delivered ORD-101 -> {delivered_res['error']}")

    transit_res = json.loads(
        extract_tool_text(await tool_map["cancel_order"].ainvoke({"order_id": "ORD-102", "confirmed": True}))
    )
    assert transit_res["cancelled"] is False
    print(f"  OK: cancel_order refused In Transit ORD-102 -> {transit_res['error']}")

    unconfirmed_res = json.loads(
        extract_tool_text(await tool_map["cancel_order"].ainvoke({"order_id": "ORD-104", "confirmed": False}))
    )
    assert unconfirmed_res["cancelled"] is False and unconfirmed_res["confirmation_required"] is True
    print("  OK: cancel_order required confirmation for Processing ORD-104.")

    confirmed_res = json.loads(
        extract_tool_text(await tool_map["cancel_order"].ainvoke({"order_id": "ORD-104", "confirmed": True}))
    )
    assert confirmed_res["cancelled"] is True and confirmed_res["status"] == "Cancelled"
    print("  OK: cancel_order cancelled ORD-104 when confirmed=True.")

    # Reset ORD-104 back to Processing for live chat cancellation test
    with get_db() as session:
        ord_104 = session.query(Order).filter(Order.order_id == "ORD-104").first()
        if ord_104:
            ord_104.status = "Processing"


def test_live_chat_workflows():
    print("\n[2/3] Running live end-to-end chat tests via FastAPI...")
    client = httpx.Client(base_url=API_BASE_URL, timeout=60.0)
    created_tickets: list[str] = []

    try:
        health = client.get("/api/health")
        assert health.status_code == 200 and health.json()["status"] == "healthy"

        # 1. Order lookup (ORD-102)
        r_order = client.post("/api/chat", json={"message": "Where is ORD-102?"})
        assert r_order.status_code == 200, r_order.text
        d_order = r_order.json()
        assert d_order["status"] == "completed" and d_order["routed_agent"] == "order_agent"
        assert "TRK-54321" in d_order["response"] or "UPS" in d_order["response"]
        print(f"  OK: 'Where is ORD-102?' -> {d_order['routed_agent']} | {d_order['response'][:110]}...")

        # 2. Policy search
        r_policy = client.post("/api/chat", json={"message": "What is your return policy?"})
        assert r_policy.status_code == 200, r_policy.text
        d_policy = r_policy.json()
        assert d_policy["status"] == "completed" and d_policy["routed_agent"] == "policy_agent"
        assert "30" in d_policy["response"]
        print(f"  OK: 'What is your return policy?' -> {d_policy['routed_agent']} | {d_policy['response'][:110]}...")

        # 3. Check refund status
        r_ref_status = client.post("/api/chat", json={"message": "What is the status of my refund for ORD-103?"})
        assert r_ref_status.status_code == 200, r_ref_status.text
        d_ref_status = r_ref_status.json()
        assert d_ref_status["status"] == "completed" and d_ref_status["routed_agent"] == "order_agent"
        print(f"  OK: 'Refund status ORD-103' -> {d_ref_status['routed_agent']} | {d_ref_status['response'][:110]}...")

        # 4. Ticket creation + follow-up lookup
        r_ticket = client.post(
            "/api/chat",
            json={
                "message": "Open a support ticket: I was charged twice on alice@example.com for $50 today for order ORD-101"
            },
        )
        assert r_ticket.status_code == 200, r_ticket.text
        d_ticket = r_ticket.json()
        assert d_ticket["status"] == "completed" and d_ticket["routed_agent"] == "ticket_agent"
        ticket_id = d_ticket.get("ticket_id")
        assert ticket_id and ticket_id.startswith("TICK-"), d_ticket
        created_tickets.append(ticket_id)
        print(f"  OK: Ticket created -> {ticket_id} (saved to AgentState)")

        r_lookup = client.post(
            "/api/chat",
            json={
                "thread_id": d_ticket["thread_id"],
                "message": f"What is the status of ticket {ticket_id}?",
            },
        )
        assert r_lookup.status_code == 200, r_lookup.text
        d_lookup = r_lookup.json()
        assert d_lookup["status"] == "completed" and d_lookup["routed_agent"] == "ticket_agent"
        assert ticket_id in d_lookup["response"]
        print(f"  OK: Ticket lookup -> {ticket_id} | {d_lookup['response'][:110]}...")

        # 5. Two-turn cancellation on Processing order ORD-104
        r_cancel_1 = client.post("/api/chat", json={"message": "Please cancel my order ORD-104"})
        assert r_cancel_1.status_code == 200, r_cancel_1.text
        d_cancel_1 = r_cancel_1.json()
        assert d_cancel_1["status"] == "completed" and d_cancel_1["routed_agent"] == "order_agent"
        with get_db() as session:
            ord_104 = session.query(Order).filter(Order.order_id == "ORD-104").first()
            assert ord_104 is not None and ord_104.status == "Processing"
        print("  OK: Cancel turn 1 asked confirmation; ORD-104 still 'Processing'.")

        r_cancel_2 = client.post(
            "/api/chat",
            json={
                "thread_id": d_cancel_1["thread_id"],
                "message": "Yes, I confirm. Please cancel ORD-104 now.",
            },
        )
        assert r_cancel_2.status_code == 200, r_cancel_2.text
        d_cancel_2 = r_cancel_2.json()
        assert d_cancel_2["status"] == "completed" and d_cancel_2["routed_agent"] == "order_agent"
        with get_db() as session:
            ord_104 = session.query(Order).filter(Order.order_id == "ORD-104").first()
            assert ord_104 is not None and ord_104.status == "Cancelled"
        print("  OK: Cancel turn 2 confirmed; ORD-104 status updated to 'Cancelled'.")
    finally:
        # Restore ORD-104 to Processing and clean up test tickets
        with get_db() as session:
            ord_104 = session.query(Order).filter(Order.order_id == "ORD-104").first()
            if ord_104:
                ord_104.status = "Processing"
            if created_tickets:
                session.query(SupportTicket).filter(
                    SupportTicket.ticket_id.in_(created_tickets)
                ).delete(synchronize_session=False)


def main():
    asyncio.run(test_mcp_tools_and_allowlists())
    test_live_chat_workflows()
    print("\n[3/3] ALL PHASE 1 MCP TESTS PASSED!")


if __name__ == "__main__":
    main()
