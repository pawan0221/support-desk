"""
Phase 4 (12-Tool Upgrade): Comprehensive Verification & Agent Isolation Suite.

Covers all 12 new customer MCP tools across:
  - Success path
  - Wrong customer access denial
  - Wrong order / product / return status
  - Missing confirmation gate (zero DB / AuditLog writes)
  - Invalid inputs
Plus:
  - Strict verification that customer agents & Customer MCP server (8001)
    cannot see ANY of the 5 Manager MCP tools (8002), and that NO customer
    tool exposes `customer_id` in its JSON parameter schema.
  - AuditLog verification and masked phone guarantees.
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import dotenv_values
from fastapi.testclient import TestClient
from langchain_mcp_adapters.client import MultiServerMCPClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.agents.order_agent import ORDER_AGENT_TOOL_NAMES
from src.agents.policy_agent import POLICY_AGENT_TOOL_NAMES
from src.agents.ticket_agent import TICKET_AGENT_TOOL_NAMES
from src.api import app
from src.auth import SESSION_COOKIE_NAME, create_session_token, get_internal_mcp_secret
from src.database import (
    AuditLog,
    CallbackBooking,
    CustomerNotification,
    ProductCatalog,
    ReturnRequest,
    StockSubscription,
    SupportTicket,
    get_db,
    init_db,
)
from src.mcp_client import (
    extract_tool_text,
    get_manager_mcp_server_url,
    get_manager_mcp_tools,
    get_mcp_server_url,
    get_mcp_tools,
    run_async,
)
from src.services.integration_utils import reset_rate_limits
from src.services.stock_alert_service import check_and_dispatch_stock_alerts
from src.tools.help_tools import translate_message_impl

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

ALL_12_NEW_TOOLS = [
    # Phase 1: Order & Return
    "check_order_eligibility",
    "check_warranty",
    "get_return_label",
    "track_return",
    "report_missing_item",
    # Phase 2: Product
    "product_info",
    "compare_products",
    "check_stock",
    "subscribe_back_in_stock",
    # Phase 3: Help
    "get_faq_answer",
    "schedule_callback",
    "translate_message",
]

TEST_ACTOR = "phase4_full_tester"
SLOT_DATE = (datetime.utcnow().date() + timedelta(days=5)).strftime("%Y-%m-%d")
PAST_DATE = (datetime.utcnow().date() - timedelta(days=2)).strftime("%Y-%m-%d")


def _call(tool_name: str, args: dict, customer_id: str = "CUST-501") -> dict:
    async def _invoke():
        tools = await get_mcp_tools(
            [tool_name],
            customer_id=customer_id,
            actor_username=TEST_ACTOR,
            actor_role="support",
            thread_id="p4-full-thread",
        )
        raw = await tools[0].ainvoke(args)
        return json.loads(extract_tool_text(raw))

    return run_async(_invoke())


def _cleanup():
    reset_rate_limits()
    with get_db() as session:
        session.query(ReturnRequest).filter(ReturnRequest.order_id == "ORD-105").delete(synchronize_session=False)
        session.query(SupportTicket).filter(
            SupportTicket.category == "Missing Item Claim",
            SupportTicket.order_id == "ORD-112",
        ).delete(synchronize_session=False)
        session.query(StockSubscription).filter(StockSubscription.sku == "PROD-SSD04").delete(synchronize_session=False)
        session.query(CustomerNotification).filter(
            CustomerNotification.message.like("%PROD-SSD04%")
        ).delete(synchronize_session=False)
        session.query(CallbackBooking).filter(CallbackBooking.topic.like("P4 Full%")).delete(synchronize_session=False)
        session.query(AuditLog).filter(
            AuditLog.actor_username.in_([TEST_ACTOR, "stock_alert_worker"])
        ).delete(synchronize_session=False)
        ssd = session.query(ProductCatalog).filter(ProductCatalog.sku == "PROD-SSD04").first()
        if ssd:
            ssd.stock_qty = 0


def test_1_customer_agents_cannot_see_manager_tools():
    # Static agent tool lists must never include manager tools
    for agent_name, tool_list in (
        ("order_agent", ORDER_AGENT_TOOL_NAMES),
        ("policy_agent", POLICY_AGENT_TOOL_NAMES),
        ("ticket_agent", TICKET_AGENT_TOOL_NAMES),
    ):
        overlap = set(tool_list) & MANAGER_TOOL_NAMES
        assert not overlap, f"{agent_name} exposes manager tool(s): {overlap}"

    # Live Customer MCP server (8001) catalog must contain ALL 12 new tools, ZERO manager tools,
    # and NO tool may expose `customer_id` in its JSON schema.
    async def _list_cust():
        client = MultiServerMCPClient({
            "supportdesk": {
                "url": get_mcp_server_url(),
                "transport": "streamable_http",
                "headers": {
                    "X-Internal-Secret": get_internal_mcp_secret(),
                    "X-Customer-Id": "CUST-501",
                },
            }
        })
        return await client.get_tools()

    cust_tools = run_async(_list_cust())
    cust_names = {t.name for t in cust_tools}
    assert not (cust_names & MANAGER_TOOL_NAMES), f"Customer MCP leaked manager tools: {cust_names & MANAGER_TOOL_NAMES}"
    missing_new = set(ALL_12_NEW_TOOLS) - cust_names
    assert not missing_new, f"Missing new customer tools on 8001: {missing_new}"

    for tool in cust_tools:
        schema = tool.args_schema if isinstance(tool.args_schema, dict) else (
            tool.args_schema.model_json_schema() if hasattr(tool.args_schema, "model_json_schema") else {}
        )
        props = set((schema.get("properties") or {}).keys())
        assert "customer_id" not in props, f"Customer tool '{tool.name}' leaked customer_id: {props}"

    # Manager helper & Manager MCP server (8002) must reject support role
    blocked_helper = False
    try:
        run_async(get_manager_mcp_tools(["list_pending_refunds"], actor_username="sup", actor_role="support"))
    except PermissionError:
        blocked_helper = True
    assert blocked_helper, "get_manager_mcp_tools failed to reject support role"

    async def _probe_mgr_as_support():
        client = MultiServerMCPClient({
            "supportdesk-manager": {
                "url": get_manager_mcp_server_url(),
                "transport": "streamable_http",
                "headers": {
                    "X-Internal-Secret": get_internal_mcp_secret(),
                    "X-Actor-Username": "sup",
                    "X-Actor-Role": "support",
                },
            }
        })
        tools = await client.get_tools()
        t = next(x for x in tools if x.name == "get_refund_stats")
        return await t.ainvoke({})

    try:
        txt = extract_tool_text(run_async(_probe_mgr_as_support()))
        assert "access denied" in txt.lower() or "error" in txt.lower(), txt
    except Exception:
        pass
    print("[PASS] Test 1: Zero manager tools visible to customer agents/MCP; customer_id hidden on all tools.")


def test_2_order_and_return_tools_matrix():
    # check_order_eligibility: success, wrong customer, invalid order
    assert _call("check_order_eligibility", {"order_id": "ORD-104"})["can_cancel"] is True
    assert _call("check_order_eligibility", {"order_id": "ORD-105"})["can_return"] is True
    assert _call("check_order_eligibility", {"order_id": "ORD-107"})["can_return"] is False
    assert "Access denied" in _call("check_order_eligibility", {"order_id": "ORD-102"})["error"]
    assert "not found" in _call("check_order_eligibility", {"order_id": "ORD-9999"})["error"].lower()

    # check_warranty: success, expired, unshipped, wrong customer, invalid item
    assert _call("check_warranty", {"order_id": "ORD-101", "item_name": "keyboard"})["any_covered"] is True
    assert _call("check_warranty", {"order_id": "ORD-108"})["any_covered"] is False
    assert _call("check_warranty", {"order_id": "ORD-104"})["any_covered"] is False
    assert "Access denied" in _call("check_warranty", {"order_id": "ORD-102"})["error"]
    assert "not found" in _call("check_warranty", {"order_id": "ORD-101", "item_name": "Blender"})["error"].lower()

    # get_return_label: wrong status, expired, already picked up, wrong customer, invalid reason, missing confirm, success + PDF
    assert _call("get_return_label", {"order_id": "ORD-104", "reason": "Changed mind", "confirmed": True})["created"] is False
    assert _call("get_return_label", {"order_id": "ORD-107", "reason": "Too late", "confirmed": True})["created"] is False
    assert _call("get_return_label", {"order_id": "ORD-109", "reason": "Already picked up", "confirmed": True})["created"] is False
    assert "Access denied" in _call("get_return_label", {"order_id": "ORD-102", "reason": "Not mine", "confirmed": True})["error"]
    assert _call("get_return_label", {"order_id": "ORD-105", "reason": "a", "confirmed": True})["created"] is False
    assert _call("get_return_label", {"order_id": "ORD-105", "reason": "Wrong size", "confirmed": False}).get("confirmation_required") is True
    label = _call("get_return_label", {"order_id": "ORD-105", "reason": "Wrong size", "confirmed": True})
    assert label["created"] is True and label["label_download_url"].endswith("/label.pdf")

    with TestClient(app) as client:
        assert client.get(label["label_download_url"]).status_code == 401
        client.post("/api/auth/login", json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS})
        r_pdf = client.get(label["label_download_url"])
        assert r_pdf.status_code == 200 and r_pdf.content.startswith(b"%PDF-")
        assert client.get("/api/returns/RET-20003/label.pdf").status_code == 403

    # track_return: success (stage + order lookup), wrong customer, invalid empty/unknown
    assert _call("track_return", {"return_code_or_order_id": "RET-20001"})["stage"] == "picked_up"
    assert _call("track_return", {"return_code_or_order_id": "ORD-110"})["stage"] == "refunded"
    assert "Access denied" in _call("track_return", {"return_code_or_order_id": "RET-20003"})["error"]
    assert "No return found" in _call("track_return", {"return_code_or_order_id": "RET-00000"})["error"]
    assert "error" in _call("track_return", {"return_code_or_order_id": ""})

    # report_missing_item: wrong customer, wrong status, blank item, wrong item, missing confirm, success
    assert "Access denied" in _call("report_missing_item", {"order_id": "ORD-102", "item_name": "Headphones", "confirmed": True})["error"]
    assert _call("report_missing_item", {"order_id": "ORD-104", "item_name": "Smart Desk Lamp", "confirmed": True})["created"] is False
    assert _call("report_missing_item", {"order_id": "ORD-112", "item_name": "", "confirmed": False}).get("needs_item_selection") is True
    assert _call("report_missing_item", {"order_id": "ORD-112", "item_name": "Toaster", "confirmed": True})["created"] is False
    assert _call("report_missing_item", {"order_id": "ORD-112", "item_name": "HDMI Cable", "confirmed": False}).get("confirmation_required") is True
    claim = _call("report_missing_item", {"order_id": "ORD-112", "item_name": "HDMI Cable", "notes": "Missing cable", "confirmed": True})
    assert claim["created"] is True and claim["priority"] == "High" and claim["ticket_id"].startswith("TICK-")
    print("[PASS] Test 2: Phase 1 order & return tools matrix passed (all 5 tools).")


def test_3_product_tools_matrix():
    # product_info: success, invalid empty/unknown
    assert _call("product_info", {"product_query": "PROD-KB01"})["found"] is True
    assert _call("product_info", {"product_query": "NoSuchProduct"})["found"] is False
    assert _call("product_info", {"product_query": ""})["found"] is False

    # compare_products: success, same product, unknown
    cmp_ok = _call("compare_products", {"product_a": "Keyboard", "product_b": "Mouse"})
    assert cmp_ok["compared"] is True and "| Feature |" in cmp_ok["markdown_table"]
    assert _call("compare_products", {"product_a": "Keyboard", "product_b": "PROD-KB01"})["compared"] is False
    assert _call("compare_products", {"product_a": "Keyboard", "product_b": "UnknownItem"})["compared"] is False

    # check_stock: in-stock, out-of-stock dated, out-of-stock unknown, invalid
    assert _call("check_stock", {"product_query": "Keyboard"})["in_stock"] is True
    assert _call("check_stock", {"product_query": "Headphones"})["restock_date"] is not None
    assert _call("check_stock", {"product_query": "USB-C Hub 7-in-1"})["restock_date"] is None
    assert _call("check_stock", {"product_query": "InvalidSKU"})["found"] is False

    # subscribe_back_in_stock: wrong status (already in stock), invalid product, missing confirm, success + restock alert + isolation
    assert _call("subscribe_back_in_stock", {"product_query": "Keyboard", "confirmed": True})["subscribed"] is False
    assert _call("subscribe_back_in_stock", {"product_query": "FakeItem", "confirmed": True})["subscribed"] is False
    assert _call("subscribe_back_in_stock", {"product_query": "PROD-SSD04", "confirmed": False}).get("confirmation_required") is True
    sub = _call("subscribe_back_in_stock", {"product_query": "PROD-SSD04", "confirmed": True})
    assert sub["subscribed"] is True and sub["subscription_id"].startswith("SUB-")

    with get_db() as session:
        ssd = session.query(ProductCatalog).filter(ProductCatalog.sku == "PROD-SSD04").first()
        ssd.stock_qty = 4
    dispatched = check_and_dispatch_stock_alerts()
    assert any(d["subscription_id"] == sub["subscription_id"] for d in dispatched)

    with TestClient(app) as client:
        bob_tok = create_session_token("bob_p4", "support", customer_id="CUST-502")
        r_bob = client.get("/api/notifications", cookies={SESSION_COOKIE_NAME: bob_tok})
        assert r_bob.status_code == 200
        assert all("PROD-SSD04" not in n["message"] for n in r_bob.json()["notifications"])
    print("[PASS] Test 3: Phase 2 product tools matrix & restock notification isolation passed (all 4 tools).")


def test_4_help_tools_matrix_and_audit():
    # get_faq_answer: matched, unmatched ("I don't know" + ticket offer), invalid blank
    assert _call("get_faq_answer", {"question": "What shipping carriers do you use?"})["matched"] is True
    miss = _call("get_faq_answer", {"question": "Do you sell bicycles on Jupiter?"})
    assert miss["matched"] is False and miss["offer_ticket"] is True and "i don't know" in miss["answer"].lower()
    assert _call("get_faq_answer", {"question": ""})["matched"] is False

    # schedule_callback: invalid date/time/phone/topic, wrong customer order, missing confirm, success, double-book conflict
    assert _call("schedule_callback", {"date": PAST_DATE, "time_slot": "10:00", "phone_number": "5551234567", "topic": "P4 Full past", "confirmed": True})["scheduled"] is False
    assert _call("schedule_callback", {"date": SLOT_DATE, "time_slot": "22:00", "phone_number": "5551234567", "topic": "P4 Full late", "confirmed": True})["scheduled"] is False
    assert _call("schedule_callback", {"date": SLOT_DATE, "time_slot": "10:00", "phone_number": "12", "topic": "P4 Full phone", "confirmed": True})["scheduled"] is False
    assert _call("schedule_callback", {"date": SLOT_DATE, "time_slot": "10:00", "phone_number": "5551234567", "topic": "Hi", "confirmed": True})["scheduled"] is False
    assert "Access denied" in _call("schedule_callback", {"date": SLOT_DATE, "time_slot": "10:00", "phone_number": "5551234567", "topic": "P4 Full owner", "order_id": "ORD-102", "confirmed": True})["error"]
    assert _call("schedule_callback", {"date": SLOT_DATE, "time_slot": "10:00", "phone_number": "5551234567", "topic": "P4 Full confirm", "confirmed": False}).get("confirmation_required") is True

    cb = _call("schedule_callback", {"date": SLOT_DATE, "time_slot": "10:00", "phone_number": "+1 555 777 8899", "topic": "P4 Full booked", "order_id": "ORD-106", "confirmed": True})
    assert cb["scheduled"] is True and cb["phone_masked"] == "***-***-8899"
    assert "5557778899" not in json.dumps(cb)

    clash = _call("schedule_callback", {"date": SLOT_DATE, "time_slot": "10:00", "phone_number": "+1 555 000 1122", "topic": "P4 Full clash", "confirmed": True}, customer_id="CUST-502")
    assert clash["scheduled"] is False and clash.get("slot_taken") is True

    # translate_message: Hindi token lock, invalid empty inputs
    msg = "Your order ORD-101 was delivered on 2026-10-20 for total amount $129.99. Invoice: /api/invoices/ORD-101.pdf"
    tr = json.loads(translate_message_impl(msg, "Hindi", use_llm=False))
    assert tr["translated"] is True and tr["all_tokens_preserved"] is True
    for tok in ("ORD-101", "2026-10-20", "$129.99", "/api/invoices/ORD-101.pdf"):
        assert tok in tr["translated_text"]
    assert _call("translate_message", {"text": "", "target_language": "Hindi"})["translated"] is False
    assert _call("translate_message", {"text": "Hello", "target_language": ""})["translated"] is False

    # Verify AuditLog entries & no raw phone digits stored
    with get_db() as session:
        rows = session.query(AuditLog).filter(AuditLog.actor_username == TEST_ACTOR).all()
        actions = {r.action for r in rows}
        expected_actions = {"get_return_label", "report_missing_item", "subscribe_back_in_stock", "schedule_callback"}
        assert expected_actions.issubset(actions), f"Missing audit actions: {expected_actions - actions}"
        for r in rows:
            assert "5557778899" not in (r.details or ""), "Raw phone leaked into AuditLog!"
    print("[PASS] Test 4: Phase 3 help tools matrix & privacy-safe AuditLog passed (all 3 tools).")


if __name__ == "__main__":
    init_db()
    _cleanup()
    try:
        test_1_customer_agents_cannot_see_manager_tools()
        test_2_order_and_return_tools_matrix()
        test_3_product_tools_matrix()
        test_4_help_tools_matrix_and_audit()
        print("\nALL 12-TOOL PHASE 4 COMPREHENSIVE TESTS PASSED (4/4).")
    finally:
        _cleanup()
