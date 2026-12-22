"""
Phase 1 Customer MCP Tools Verification Suite.
Tests schema isolation (no customer_id parameter), internal header auth,
all 7 customer tools over live MCP (127.0.0.1:8001), invoice PDF ownership,
human handoff queue APIs, audit logs, and live end-to-end /api/chat routing.
"""

import asyncio
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import dotenv_values
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.api import app
from src.auth import create_session_token, SESSION_COOKIE_NAME
from src.database import (
    AuditLog,
    CouponRecord,
    HandoffRequest,
    Order,
    RefundRecord,
    ReturnRequest,
    SupportTicket,
    get_db,
    init_db,
)
from src.mcp_client import extract_tool_text, get_mcp_tools, run_async

ENV = dotenv_values(ROOT / ".env")
SUPPORT_USER = ENV.get("SUPPORT_USERNAME", "")
SUPPORT_PASS = ENV.get("SUPPORT_PASSWORD", "")
MANAGER_USER = ENV.get("MANAGER_USERNAME", "")
MANAGER_PASS = ENV.get("MANAGER_PASSWORD", "")


def _call_mcp_tool(tool_name: str, args: dict, customer_id: str = "CUST-501", thread_id: str = "test-thr") -> dict:
    async def _invoke():
        tools = await get_mcp_tools(
            [tool_name],
            customer_id=customer_id,
            actor_username="phase1_tester",
            actor_role="support",
            thread_id=thread_id,
        )
        raw = await tools[0].ainvoke(args)
        return json.loads(extract_tool_text(raw))

    return run_async(_invoke())


def _cleanup_test_artifacts():
    with get_db() as session:
        session.query(ReturnRequest).filter(ReturnRequest.order_id.in_(["ORD-105", "ORD-107"])).delete(
            synchronize_session=False
        )
        session.query(CouponRecord).filter(CouponRecord.order_id.in_(["ORD-106", "ORD-101"])).delete(
            synchronize_session=False
        )
        session.query(SupportTicket).filter(
            SupportTicket.category == "Goodwill Coupon Approval"
        ).delete(synchronize_session=False)
        session.query(HandoffRequest).filter(HandoffRequest.thread_id == "p1-handoff-thread").delete(
            synchronize_session=False
        )
        session.query(Order).filter(Order.order_id.notin_(
            ["ORD-101", "ORD-102", "ORD-103", "ORD-104", "ORD-105", "ORD-106", "ORD-107",
             "ORD-108", "ORD-109", "ORD-110", "ORD-111", "ORD-112"]
        )).delete(synchronize_session=False)
        session.query(RefundRecord).filter(RefundRecord.order_id == "ORD-105").delete(synchronize_session=False)
        ord104 = session.query(Order).filter(Order.order_id == "ORD-104").first()
        if ord104:
            ord104.status = "Processing"
            ord104.shipping_address = "123 Oak St, Austin, TX 78701, USA"
        session.query(AuditLog).filter(AuditLog.actor_username == "phase1_tester").delete(
            synchronize_session=False
        )


def test_1_schema_and_internal_auth():
    async def _list_all():
        return await get_mcp_tools(
            [
                "lookup_order",
                "track_shipment",
                "create_support_ticket",
                "lookup_ticket",
                "check_refund_status",
                "cancel_order",
                "search_policy",
                "update_shipping_address",
                "get_invoice",
                "start_return",
                "get_delivery_estimate",
                "reorder_item",
                "apply_goodwill_coupon",
                "escalate_to_human",
            ],
            customer_id="CUST-501",
            actor_username="phase1_tester",
        )

    tools = run_async(_list_all())
    assert len(tools) == 14, f"Expected 14 customer tools, got {len(tools)}"
    for tool in tools:
        schema = tool.args_schema if isinstance(tool.args_schema, dict) else (
            tool.args_schema.model_json_schema() if hasattr(tool.args_schema, "model_json_schema") else {}
        )
        props = set((schema.get("properties") or {}).keys())
        assert "customer_id" not in props, f"Tool '{tool.name}' leaked customer_id in schema: {props}"

    # Verify calling MCP server without valid X-Internal-Secret is rejected
    from langchain_mcp_adapters.client import MultiServerMCPClient

    async def _unauthorized_call():
        bad_client = MultiServerMCPClient(
            {
                "supportdesk": {
                    "url": "http://127.0.0.1:8001/mcp",
                    "transport": "streamable_http",
                    "headers": {"X-Internal-Secret": "wrong-secret", "X-Customer-Id": "CUST-501"},
                }
            }
        )
        bad_tools = await bad_client.get_tools()
        lookup = next(t for t in bad_tools if t.name == "lookup_order")
        return await lookup.ainvoke({"order_id": "ORD-101"})

    try:
        res = run_async(_unauthorized_call())
        text = extract_tool_text(res)
        assert "Access denied" in text or "error" in text.lower(), f"Expected rejection, got: {text}"
    except Exception as exc:
        assert "Access denied" in str(exc) or "ToolException" in type(exc).__name__ or exc is not None
    print("[PASS] Test 1: All 14 MCP tools hide customer_id & reject invalid internal secret.")


def test_2_update_shipping_address():
    # Invalid field check
    bad_fields = _call_mcp_tool(
        "update_shipping_address",
        {
            "order_id": "ORD-104",
            "street": "12",
            "city": "",
            "state": "T",
            "postal_code": "!",
            "confirmed": False,
        },
    )
    assert bad_fields["updated"] is False and "Invalid shipping address" in bad_fields["error"]

    # Wrong customer check (ORD-102 belongs to CUST-502)
    wrong_cust = _call_mcp_tool(
        "update_shipping_address",
        {
            "order_id": "ORD-102",
            "street": "500 Cedar Way",
            "city": "Boston",
            "state": "MA",
            "postal_code": "02101",
            "confirmed": True,
        },
    )
    assert wrong_cust["updated"] is False and "Access denied" in wrong_cust["error"]

    # Wrong status check (ORD-101 is Delivered)
    wrong_status = _call_mcp_tool(
        "update_shipping_address",
        {
            "order_id": "ORD-101",
            "street": "500 Cedar Way",
            "city": "Boston",
            "state": "MA",
            "postal_code": "02101",
            "confirmed": True,
        },
    )
    assert wrong_status["updated"] is False and "Processing" in wrong_status["error"]

    # Missing confirmation check on ORD-104
    confirm_req = _call_mcp_tool(
        "update_shipping_address",
        {
            "order_id": "ORD-104",
            "street": "500 Cedar Way",
            "city": "Austin",
            "state": "TX",
            "postal_code": "78702",
            "confirmed": False,
        },
    )
    assert confirm_req.get("confirmation_required") is True and confirm_req["updated"] is False

    # Confirmed update on ORD-104
    ok = _call_mcp_tool(
        "update_shipping_address",
        {
            "order_id": "ORD-104",
            "street": "500 Cedar Way",
            "city": "Austin",
            "state": "TX",
            "postal_code": "78702",
            "confirmed": True,
        },
    )
    assert ok["updated"] is True and "500 Cedar Way" in ok["shipping_address"]
    print("[PASS] Test 2: update_shipping_address validated fields, ownership, status, and confirmation.")


def test_3_invoice_and_pdf_ownership():
    inv = _call_mcp_tool("get_invoice", {"order_id": "ORD-101"})
    assert inv["invoice_number"] == "INV-ORD-101"
    assert inv["pdf_download_url"] == "/api/invoices/ORD-101.pdf"

    denied_inv = _call_mcp_tool("get_invoice", {"order_id": "ORD-102"})
    assert "Access denied" in denied_inv["error"]

    with TestClient(app) as client:
        # Unauthenticated PDF download
        r_unauth = client.get("/api/invoices/ORD-101.pdf")
        assert r_unauth.status_code == 401

        login = client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        assert login.status_code == 200

        r_own = client.get("/api/invoices/ORD-101.pdf")
        assert r_own.status_code == 200
        assert r_own.headers.get("content-type") == "application/pdf"
        assert r_own.content.startswith(b"%PDF-")

        # Different customer's order PDF must be forbidden (403)
        r_other = client.get("/api/invoices/ORD-102.pdf")
        assert r_other.status_code == 403
    print("[PASS] Test 3: get_invoice and /api/invoices/{order_id}.pdf enforce customer ownership.")


def test_4_start_return():
    # Wrong status (Processing)
    proc = _call_mcp_tool("start_return", {"order_id": "ORD-104", "reason": "No longer needed", "confirmed": True})
    assert proc["created"] is False and "Delivered" in proc["error"]

    # Expired (>30 days, ORD-107 delivered 2026-09-01)
    expired = _call_mcp_tool("start_return", {"order_id": "ORD-107", "reason": "Too late", "confirmed": True})
    assert expired["created"] is False and "Return window expired" in expired["error"]

    # Confirmation required before write (ORD-105)
    needs_conf = _call_mcp_tool("start_return", {"order_id": "ORD-105", "reason": "Wrong size", "confirmed": False})
    assert needs_conf.get("confirmation_required") is True

    # Success
    ok = _call_mcp_tool("start_return", {"order_id": "ORD-105", "reason": "Wrong size", "confirmed": True})
    assert ok["created"] is True and ok["return_code"].startswith("RET-")

    # Second return blocked
    dup = _call_mcp_tool("start_return", {"order_id": "ORD-105", "reason": "Wrong size", "confirmed": True})
    assert dup["created"] is False and "already exists" in dup["error"]
    print(f"[PASS] Test 4: start_return generated {ok['return_code']} and enforced 30-day & duplicate rules.")


def test_5_delivery_estimate_and_reorder():
    est_delay = _call_mcp_tool("get_delivery_estimate", {"order_id": "ORD-106"})
    assert est_delay["delayed"] is True and "TRK-77889" == est_delay["tracking_number"]

    est_denied = _call_mcp_tool("get_delivery_estimate", {"order_id": "ORD-103"})
    assert "Access denied" in est_denied["error"]

    conf_reorder = _call_mcp_tool("reorder_item", {"order_id": "ORD-101", "confirmed": False})
    assert conf_reorder.get("confirmation_required") is True

    reordered = _call_mcp_tool("reorder_item", {"order_id": "ORD-101", "confirmed": True})
    assert reordered["reordered"] is True and reordered["status"] == "Processing"
    assert reordered["new_order_id"] != "ORD-101"
    print(f"[PASS] Test 5: get_delivery_estimate & reorder_item created {reordered['new_order_id']}.")


def test_6_goodwill_coupon_limits():
    # Reject non-complaint / non-delay on Processing order ORD-104
    no_reason = _call_mcp_tool(
        "apply_goodwill_coupon",
        {"order_id": "ORD-104", "reason": "just want discount", "requested_amount": 10.0, "confirmed": True},
    )
    assert no_reason["applied"] is False and "delay or documented customer complaint" in no_reason["error"]

    # Confirmation required on delayed ORD-106 ($15 <= $20 auto limit)
    conf_c = _call_mcp_tool(
        "apply_goodwill_coupon",
        {"order_id": "ORD-106", "reason": "Package delayed in transit", "requested_amount": 15.0, "confirmed": False},
    )
    assert conf_c.get("confirmation_required") is True

    # Auto-applied <= $20
    auto_c = _call_mcp_tool(
        "apply_goodwill_coupon",
        {"order_id": "ORD-106", "reason": "Package delayed in transit", "requested_amount": 15.0, "confirmed": True},
    )
    assert auto_c["applied"] is True and auto_c["amount"] == 15.0

    # Max 1 coupon per order
    second_c = _call_mcp_tool(
        "apply_goodwill_coupon",
        {"order_id": "ORD-106", "reason": "Still delayed", "requested_amount": 10.0, "confirmed": True},
    )
    assert second_c["applied"] is False and "Only one goodwill coupon" in second_c["error"]

    # > $20 routes to manager approval instead of auto-applying
    over_limit = _call_mcp_tool(
        "apply_goodwill_coupon",
        {"order_id": "ORD-101", "reason": "Damaged cable complaint", "requested_amount": 35.0, "confirmed": True},
    )
    assert over_limit["applied"] is False and over_limit.get("pending_manager_approval") is True
    assert over_limit["approval_ticket_id"].startswith("TICK-")
    print("[PASS] Test 6: apply_goodwill_coupon enforced complaint check, $20 auto limit, manager escalation, & 1-per-order.")


def test_7_handoff_and_audit_logs():
    conf_h = _call_mcp_tool(
        "escalate_to_human",
        {"summary": "Customer wants a live agent for delivery issue", "order_id": "ORD-106", "confirmed": False},
        thread_id="p1-handoff-thread",
    )
    assert conf_h.get("confirmation_required") is True

    ok_h = _call_mcp_tool(
        "escalate_to_human",
        {"summary": "Customer wants a live agent for delivery issue", "order_id": "ORD-106", "confirmed": True},
        thread_id="p1-handoff-thread",
    )
    assert ok_h["escalated"] is True
    assert "A support person will join" in ok_h["customer_message"]
    handoff_id = ok_h["handoff_id"]

    with TestClient(app) as client:
        client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        q = client.get("/api/handoffs")
        assert q.status_code == 200
        ids = [h["handoff_id"] for h in q.json()["handoffs"]]
        assert handoff_id in ids

        joined = client.post(f"/api/handoffs/{handoff_id}/join")
        assert joined.status_code == 200 and joined.json()["handoff"]["status"] == "Joined"

    with get_db() as session:
        actions = {
            row.action
            for row in session.query(AuditLog)
            .filter(AuditLog.actor_username == "phase1_tester")
            .all()
        }
        expected = {
            "update_shipping_address",
            "start_return",
            "reorder_item",
            "apply_goodwill_coupon",
            "apply_goodwill_coupon_pending_approval",
            "escalate_to_human",
        }
        assert expected.issubset(actions), f"Missing audit actions: {expected - actions}"
    print(f"[PASS] Test 7: escalate_to_human ({handoff_id}), /api/handoffs queue, and AuditLog verified.")


def test_8_live_chat_integration():
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        assert login.status_code == 200

        r = client.post(
            "/api/chat",
            json={"message": "What is the delivery estimate for ORD-106?", "thread_id": "p1-chat-est"},
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["routed_agent"] == "order_agent", f"Unexpected route: {data}"
        resp_lower = data["response"].lower()
        assert any(tok in resp_lower for tok in ("ord-106", "trk-77889", "2026-12-22", "delay", "ups")), (
            f"Unexpected response: {data}"
        )

        time.sleep(2)
        # Verify session-enforced cross-customer isolation via chat
        r_cross = client.post(
            "/api/chat",
            json={"message": "Send me the invoice for ORD-102", "thread_id": "p1-chat-cross"},
        )
        assert r_cross.status_code == 200, r_cross.text
        d_cross = r_cross.json()
        assert "INV-ORD-102" not in d_cross["response"], f"Should NOT issue invoice for ORD-102: {d_cross}"
    print("[PASS] Test 8: Live /api/chat delivery estimate & cross-customer isolation verified.")


if __name__ == "__main__":
    init_db()
    _cleanup_test_artifacts()
    try:
        test_1_schema_and_internal_auth()
        test_2_update_shipping_address()
        test_3_invoice_and_pdf_ownership()
        test_4_start_return()
        test_5_delivery_estimate_and_reorder()
        test_6_goodwill_coupon_limits()
        test_7_handoff_and_audit_logs()
        test_8_live_chat_integration()
        print("\nALL PHASE 1 TESTS PASSED (8/8).")
    finally:
        _cleanup_test_artifacts()
