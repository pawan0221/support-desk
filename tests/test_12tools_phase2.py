"""
Phase 2 (12-Tool Upgrade): Product Tools Verification Suite.
Covers:
  1. MCP schemas for all 4 new tools hide customer_id.
  2. product_info: lookup by SKU and name, invalid product error.
  3. compare_products: side-by-side Markdown table, same-product rejection, unknown product.
  4. check_stock: in-stock, out-of-stock with restock date, out-of-stock unknown date, unknown product.
  5. subscribe_back_in_stock: rejects in-stock item, confirmation gate (zero DB/audit rows),
     confirmed subscription creates SUB-... + AuditLog, duplicate blocked.
  6. Background restock check: restocking PROD-SSD04 (0 -> 5) dispatches CustomerNotification
     (since SMTP isn't configured), marks StockSubscription Notified, enforces GET /api/notifications
     customer isolation (CUST-501 vs CUST-502), and supports marking notification read.
  7. Live /api/chat routes product comparison to policy_agent and returns a Markdown table.
"""

import json
import sys
from pathlib import Path

from dotenv import dotenv_values
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.api import app
from src.auth import SESSION_COOKIE_NAME, create_session_token
from src.database import (
    AuditLog,
    CustomerNotification,
    ProductCatalog,
    StockSubscription,
    get_db,
    init_db,
)
from src.mcp_client import extract_tool_text, get_mcp_tools, run_async
from src.services.integration_utils import reset_rate_limits
from src.services.stock_alert_service import check_and_dispatch_stock_alerts

ENV = dotenv_values(ROOT / ".env")
SUPPORT_USER = ENV.get("SUPPORT_USERNAME", "")
SUPPORT_PASS = ENV.get("SUPPORT_PASSWORD", "")

PRODUCT_TOOL_NAMES = [
    "product_info",
    "compare_products",
    "check_stock",
    "subscribe_back_in_stock",
]


def _call_tool(tool_name: str, args: dict, customer_id: str = "CUST-501") -> dict:
    async def _invoke():
        tools = await get_mcp_tools(
            [tool_name],
            customer_id=customer_id,
            actor_username="phase2_prod_tester",
            actor_role="support",
            thread_id="p2-prod-thread",
        )
        raw = await tools[0].ainvoke(args)
        return json.loads(extract_tool_text(raw))

    return run_async(_invoke())


def _cleanup():
    reset_rate_limits()
    with get_db() as session:
        session.query(StockSubscription).filter(StockSubscription.sku == "PROD-SSD04").delete(
            synchronize_session=False
        )
        session.query(CustomerNotification).filter(
            CustomerNotification.message.like("%PROD-SSD04%")
        ).delete(synchronize_session=False)
        session.query(AuditLog).filter(
            AuditLog.actor_username.in_(["phase2_prod_tester", "stock_alert_worker"])
        ).delete(synchronize_session=False)
        ssd = session.query(ProductCatalog).filter(ProductCatalog.sku == "PROD-SSD04").first()
        if ssd:
            ssd.stock_qty = 0


def test_1_schemas_hide_customer_id():
    tools = run_async(get_mcp_tools(PRODUCT_TOOL_NAMES, customer_id="CUST-501", actor_username="phase2_prod_tester"))
    assert len(tools) == 4
    for tool in tools:
        schema = tool.args_schema if isinstance(tool.args_schema, dict) else (
            tool.args_schema.model_json_schema() if hasattr(tool.args_schema, "model_json_schema") else {}
        )
        props = set((schema.get("properties") or {}).keys())
        assert "customer_id" not in props, f"Tool '{tool.name}' leaked customer_id: {props}"
    print("[PASS] Test 1: All 4 Phase 2 product MCP schemas hide customer_id.")


def test_2_product_info():
    by_sku = _call_tool("product_info", {"product_query": "PROD-KB01"})
    assert by_sku["found"] is True and by_sku["name"] == "Ergonomic Mechanical Keyboard"
    assert by_sku["price"] == 119.99 and "cm" in by_sku["size"]

    by_name = _call_tool("product_info", {"product_query": "4K USB-C Webcam"})
    assert by_name["found"] is True and by_name["sku"] == "PROD-WC03"

    missing = _call_tool("product_info", {"product_query": "Holographic Projector"})
    assert missing["found"] is False and "not found" in missing["error"].lower()
    print("[PASS] Test 2: product_info verified by SKU, name, and invalid query.")


def test_3_compare_products():
    cmp_ok = _call_tool("compare_products", {"product_a": "Keyboard", "product_b": "Wireless Bluetooth Mouse"})
    assert cmp_ok["compared"] is True
    assert "| Feature |" in cmp_ok["markdown_table"]
    assert "| Price |" in cmp_ok["markdown_table"]
    assert "Ergonomic Mechanical Keyboard" in cmp_ok["markdown_table"]
    assert "Wireless Bluetooth Mouse" in cmp_ok["markdown_table"]

    same = _call_tool("compare_products", {"product_a": "PROD-KB01", "product_b": "Keyboard"})
    assert same["compared"] is False and "two different" in same["error"].lower()

    bad = _call_tool("compare_products", {"product_a": "Keyboard", "product_b": "Nonexistent"})
    assert bad["compared"] is False and "not found" in bad["error"].lower()
    print("[PASS] Test 3: compare_products returns Markdown table & handles invalid/same inputs.")


def test_4_check_stock():
    in_stock = _call_tool("check_stock", {"product_query": "Keyboard"})
    assert in_stock["found"] is True and in_stock["in_stock"] is True and in_stock["stock_qty"] > 0

    oos_dated = _call_tool("check_stock", {"product_query": "Headphones"})
    assert oos_dated["found"] is True and oos_dated["in_stock"] is False and oos_dated["restock_date"]

    oos_unknown = _call_tool("check_stock", {"product_query": "USB-C Hub 7-in-1"})
    assert oos_unknown["found"] is True and oos_unknown["in_stock"] is False and oos_unknown["restock_date"] is None
    assert "unknown" in oos_unknown["summary"].lower()

    bad = _call_tool("check_stock", {"product_query": "Quantum Toaster"})
    assert bad["found"] is False
    print("[PASS] Test 4: check_stock covers in-stock, dated restock, unknown restock, & invalid product.")


def test_5_subscribe_and_background_alert():
    # Reject already-in-stock product
    in_stock = _call_tool("subscribe_back_in_stock", {"product_query": "Keyboard", "confirmed": True})
    assert in_stock["subscribed"] is False and "already in stock" in in_stock["error"].lower()

    # Confirmation gate on out-of-stock PROD-SSD04
    conf = _call_tool("subscribe_back_in_stock", {"product_query": "PROD-SSD04", "confirmed": False})
    assert conf["subscribed"] is False and conf.get("confirmation_required") is True
    with get_db() as session:
        assert session.query(StockSubscription).filter(StockSubscription.sku == "PROD-SSD04").count() == 0

    # Confirm subscription
    sub = _call_tool("subscribe_back_in_stock", {"product_query": "PROD-SSD04", "confirmed": True})
    assert sub["subscribed"] is True and sub["subscription_id"].startswith("SUB-") and sub["status"] == "Active"
    sub_id = sub["subscription_id"]

    # Duplicate blocked
    dup = _call_tool("subscribe_back_in_stock", {"product_query": "PROD-SSD04", "confirmed": True})
    assert dup["subscribed"] is False and "already have an active" in dup["error"].lower()

    # Restock PROD-SSD04 and trigger background check
    with get_db() as session:
        ssd = session.query(ProductCatalog).filter(ProductCatalog.sku == "PROD-SSD04").first()
        ssd.stock_qty = 5

    dispatched = check_and_dispatch_stock_alerts()
    assert any(d["subscription_id"] == sub_id and d["notified_via"] in ("chat", "email") for d in dispatched)

    with get_db() as session:
        sub_row = session.query(StockSubscription).filter(StockSubscription.subscription_id == sub_id).first()
        assert sub_row is not None and sub_row.status == "Notified"
        audit_actions = {
            r.action
            for r in session.query(AuditLog).filter(AuditLog.target_id == sub_id).all()
        }
        assert {"subscribe_back_in_stock", "stock_alert_notified"}.issubset(audit_actions), audit_actions

    # Verify /api/notifications customer scoping & read endpoint
    with TestClient(app) as client:
        assert client.get("/api/notifications").status_code == 401
        client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        r_own = client.get("/api/notifications")
        assert r_own.status_code == 200
        ntfs = r_own.json()["notifications"]
        ssd_ntf = next((n for n in ntfs if "PROD-SSD04" in n["message"]), None)
        assert ssd_ntf is not None and ssd_ntf["is_read"] is False

        # Different customer must NOT see CUST-501 notification
        client.cookies.clear()
        other_token = create_session_token("bob_test", "support", customer_id="CUST-502")
        r_other = client.get("/api/notifications", cookies={SESSION_COOKIE_NAME: other_token})
        assert r_other.status_code == 200
        assert all("PROD-SSD04" not in n["message"] for n in r_other.json()["notifications"])

        # Mark read as CUST-501
        r_read_denied = client.post(
            f"/api/notifications/{ssd_ntf['notification_id']}/read",
            cookies={SESSION_COOKIE_NAME: other_token},
        )
        assert r_read_denied.status_code == 403

        client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        r_read = client.post(f"/api/notifications/{ssd_ntf['notification_id']}/read")
        assert r_read.status_code == 200 and r_read.json()["notification"]["is_read"] is True
    print(f"[PASS] Test 5: subscribe_back_in_stock ({sub_id}), background restock alert, & notification scoping verified.")


def test_6_live_chat_compare():
    with TestClient(app) as client:
        client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        r = client.post(
            "/api/chat",
            json={
                "message": "Compare the Ergonomic Mechanical Keyboard and the Wireless Bluetooth Mouse side by side.",
                "thread_id": "p2-prod-chat",
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["routed_agent"] == "policy_agent", data
        assert "|" in data["response"] and "119.99" in data["response"] and "29.99" in data["response"], data
    print("[PASS] Test 6: Live /api/chat routed product comparison to policy_agent with Markdown table.")


if __name__ == "__main__":
    init_db()
    _cleanup()
    try:
        test_1_schemas_hide_customer_id()
        test_2_product_info()
        test_3_compare_products()
        test_4_check_stock()
        test_5_subscribe_and_background_alert()
        test_6_live_chat_compare()
        print("\nALL 12-TOOL PHASE 2 PRODUCT TESTS PASSED (6/6).")
    finally:
        _cleanup()
