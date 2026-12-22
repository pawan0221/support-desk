"""
Phase 1 (12-Tool Upgrade): Order & Return Tools Verification Suite.
Covers:
  1. MCP schemas for all 5 new tools hide customer_id.
  2. check_order_eligibility: Processing (ORD-104), recent Delivered (ORD-105),
     expired Delivered (ORD-107), existing return (ORD-109), wrong customer (ORD-102).
  3. check_warranty: active 24m (ORD-101 keyboard), consumable 0m (ORD-105 AA Batteries),
     expired (ORD-108 mouse), unshipped (ORD-104), unknown item, wrong customer (ORD-102).
  4. get_return_label + GET /api/returns/{code}/label.pdf: confirmation gate, ineligible
     orders (ORD-104, ORD-107, ORD-109 picked_up), success on ORD-105 (PDF 200 %PDF-),
     reuse on repeat call, wrong customer 403 on RET-20003, logged-out 401, AuditLog.
  5. track_return: RET-20001 (picked_up), ORD-110/RET-20002 (refunded), wrong customer
     RET-20003 (Access denied), unknown code.
  6. report_missing_item: wrong status (ORD-104), wrong item ('Toaster'), missing item
     name prompt, wrong customer (ORD-102), confirmation gate, success on ORD-112
     ('HDMI Cable 2m') creating High ticket visible in GET /api/manager/pending + AuditLog.
  7. Live /api/chat routes warranty / return-tracking query to order_agent.
"""

import json
import sys
import time
from pathlib import Path

from dotenv import dotenv_values
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.api import app
from src.database import AuditLog, ReturnRequest, SupportTicket, get_db, init_db
from src.mcp_client import extract_tool_text, get_mcp_tools, run_async

ENV = dotenv_values(ROOT / ".env")
SUPPORT_USER = ENV.get("SUPPORT_USERNAME", "")
SUPPORT_PASS = ENV.get("SUPPORT_PASSWORD", "")
MANAGER_USER = ENV.get("MANAGER_USERNAME", "")
MANAGER_PASS = ENV.get("MANAGER_PASSWORD", "")

NEW_TOOL_NAMES = [
    "check_order_eligibility",
    "check_warranty",
    "get_return_label",
    "track_return",
    "report_missing_item",
]


def _call_tool(tool_name: str, args: dict, customer_id: str = "CUST-501") -> dict:
    async def _invoke():
        tools = await get_mcp_tools(
            [tool_name],
            customer_id=customer_id,
            actor_username="phase1_12t_tester",
            actor_role="support",
            thread_id="p1-12t-thread",
        )
        raw = await tools[0].ainvoke(args)
        return json.loads(extract_tool_text(raw))

    return run_async(_invoke())


def _cleanup():
    with get_db() as session:
        session.query(ReturnRequest).filter(ReturnRequest.order_id == "ORD-105").delete(
            synchronize_session=False
        )
        session.query(SupportTicket).filter(
            SupportTicket.category == "Missing Item Claim",
            SupportTicket.order_id == "ORD-112",
        ).delete(synchronize_session=False)
        session.query(AuditLog).filter(AuditLog.actor_username == "phase1_12t_tester").delete(
            synchronize_session=False
        )


def test_1_schemas_hide_customer_id():
    tools = run_async(get_mcp_tools(NEW_TOOL_NAMES, customer_id="CUST-501", actor_username="phase1_12t_tester"))
    assert len(tools) == 5
    for tool in tools:
        schema = tool.args_schema if isinstance(tool.args_schema, dict) else (
            tool.args_schema.model_json_schema() if hasattr(tool.args_schema, "model_json_schema") else {}
        )
        props = set((schema.get("properties") or {}).keys())
        assert "customer_id" not in props, f"Tool '{tool.name}' leaked customer_id: {props}"
    print("[PASS] Test 1: All 5 new Phase 1 MCP tools hide customer_id.")


def test_2_check_order_eligibility():
    e104 = _call_tool("check_order_eligibility", {"order_id": "ORD-104"})
    assert e104["can_cancel"] is True and e104["can_change_address"] is True and e104["can_return"] is False

    e105 = _call_tool("check_order_eligibility", {"order_id": "ORD-105"})
    assert e105["can_return"] is True and e105["can_cancel"] is False and e105["can_change_address"] is False

    e107 = _call_tool("check_order_eligibility", {"order_id": "ORD-107"})
    assert e107["can_return"] is False and "expired" in e107["return_reason"].lower()

    e109 = _call_tool("check_order_eligibility", {"order_id": "ORD-109"})
    assert e109["can_return"] is False and e109["existing_return_code"] == "RET-20001"

    e102 = _call_tool("check_order_eligibility", {"order_id": "ORD-102"})
    assert "Access denied" in e102["error"]
    print("[PASS] Test 2: check_order_eligibility covers Processing, Delivered, expired, existing return, & wrong customer.")


def test_3_check_warranty():
    w101 = _call_tool("check_warranty", {"order_id": "ORD-101", "item_name": "keyboard"})
    assert w101["any_covered"] is True
    assert w101["items"][0]["warranty_months"] == 24
    assert w101["items"][0]["warranty_end"] == "2028-10-20"

    w105 = _call_tool("check_warranty", {"order_id": "ORD-105", "item_name": "AA Batteries"})
    assert w105["any_covered"] is False and w105["items"][0]["warranty_months"] == 0

    w108 = _call_tool("check_warranty", {"order_id": "ORD-108"})
    assert w108["any_covered"] is False and "expired" in w108["items"][0]["reason"].lower()

    w104 = _call_tool("check_warranty", {"order_id": "ORD-104"})
    assert w104["any_covered"] is False and "not started" in w104["items"][0]["reason"].lower()

    w_bad = _call_tool("check_warranty", {"order_id": "ORD-101", "item_name": "Microwave"})
    assert "not found" in w_bad["error"].lower()

    w_other = _call_tool("check_warranty", {"order_id": "ORD-102"})
    assert "Access denied" in w_other["error"]
    print("[PASS] Test 3: check_warranty covers active, consumable, expired, unshipped, invalid item, & wrong customer.")


def test_4_get_return_label_and_pdf():
    # Ineligible orders
    p104 = _call_tool("get_return_label", {"order_id": "ORD-104", "reason": "Changed mind", "confirmed": True})
    assert p104["created"] is False and "Delivered" in p104["error"]

    p107 = _call_tool("get_return_label", {"order_id": "ORD-107", "reason": "Too late", "confirmed": True})
    assert p107["created"] is False and "expired" in p107["error"].lower()

    p109 = _call_tool("get_return_label", {"order_id": "ORD-109", "reason": "Retry label", "confirmed": True})
    assert p109["created"] is False and "already at stage" in p109["error"].lower()

    # Confirmation gate on ORD-105
    conf = _call_tool("get_return_label", {"order_id": "ORD-105", "reason": "Wrong size", "confirmed": False})
    assert conf["created"] is False and conf.get("confirmation_required") is True

    with get_db() as session:
        assert session.query(ReturnRequest).filter(ReturnRequest.order_id == "ORD-105").count() == 0

    # Confirmed creation
    ok = _call_tool("get_return_label", {"order_id": "ORD-105", "reason": "Wrong size", "confirmed": True})
    assert ok["created"] is True and ok["return_code"].startswith("RET-") and ok["stage"] == "label_created"
    code = ok["return_code"]
    label_url = ok["label_download_url"]
    assert label_url == f"/api/returns/{code}/label.pdf"

    # Re-calling reuses existing label cleanly
    reused = _call_tool("get_return_label", {"order_id": "ORD-105", "reason": "Wrong size", "confirmed": True})
    assert reused["created"] is True and reused.get("reused") is True and reused["return_code"] == code

    with TestClient(app) as client:
        assert client.get(label_url).status_code == 401
        login = client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        assert login.status_code == 200

        r_own = client.get(label_url)
        assert r_own.status_code == 200
        assert r_own.headers.get("content-type") == "application/pdf"
        assert r_own.content.startswith(b"%PDF-")

        # Another customer's return label must be forbidden
        r_other = client.get("/api/returns/RET-20003/label.pdf")
        assert r_other.status_code == 403

        assert client.get("/api/returns/RET-99999/label.pdf").status_code == 404

    print(f"[PASS] Test 4: get_return_label ({code}) & owner-only label PDF verified.")


def test_5_track_return():
    t1 = _call_tool("track_return", {"return_code_or_order_id": "RET-20001"})
    assert t1["order_id"] == "ORD-109" and t1["stage"] == "picked_up"
    assert len(t1["timeline"]) == 5

    t2 = _call_tool("track_return", {"return_code_or_order_id": "ORD-110"})
    assert t2["return_code"] == "RET-20002" and t2["stage"] == "refunded"

    t_other = _call_tool("track_return", {"return_code_or_order_id": "RET-20003"})
    assert "Access denied" in t_other["error"]

    t_missing = _call_tool("track_return", {"return_code_or_order_id": "RET-00000"})
    assert "No return found" in t_missing["error"]
    print("[PASS] Test 5: track_return verified across stages, order lookup, wrong customer, & unknown ref.")


def test_6_report_missing_item():
    # Wrong status
    proc = _call_tool("report_missing_item", {"order_id": "ORD-104", "item_name": "Smart Desk Lamp", "confirmed": True})
    assert proc["created"] is False and "Delivered" in proc["error"]

    # Missing item name asks user which item
    blank = _call_tool("report_missing_item", {"order_id": "ORD-112", "item_name": "", "confirmed": False})
    assert blank["created"] is False and blank.get("needs_item_selection") is True

    # Item not in order
    wrong_item = _call_tool("report_missing_item", {"order_id": "ORD-112", "item_name": "Toaster", "confirmed": True})
    assert wrong_item["created"] is False and "not found in this order" in wrong_item["error"].lower()

    # Wrong customer
    wrong_cust = _call_tool("report_missing_item", {"order_id": "ORD-102", "item_name": "Headphones", "confirmed": True})
    assert wrong_cust["created"] is False and "Access denied" in wrong_cust["error"]

    # Confirmation gate
    conf = _call_tool("report_missing_item", {"order_id": "ORD-112", "item_name": "HDMI Cable", "confirmed": False})
    assert conf["created"] is False and conf.get("confirmation_required") is True
    assert conf["missing_item"] == "HDMI Cable 2m"

    # Success
    ok = _call_tool(
        "report_missing_item",
        {"order_id": "ORD-112", "item_name": "HDMI Cable", "notes": "Box only had hub and sleeve", "confirmed": True},
    )
    assert ok["created"] is True and ok["ticket_id"].startswith("TICK-") and ok["priority"] == "High"
    tid = ok["ticket_id"]

    # Verify AuditLog entries for both write tools
    with get_db() as session:
        actions = {
            row.action
            for row in session.query(AuditLog).filter(AuditLog.actor_username == "phase1_12t_tester").all()
        }
        assert {"get_return_label", "report_missing_item"}.issubset(actions), actions

    # Verify Manager sees the Missing Item Claim ticket in /api/manager/pending
    with TestClient(app) as client:
        r_mgr = client.post(
            "/api/auth/login",
            json={"role": "manager", "username": MANAGER_USER, "password": MANAGER_PASS},
        )
        assert r_mgr.status_code == 200
        pend = client.get("/api/manager/pending")
        assert pend.status_code == 200
        ids = [t["ticket_id"] for t in pend.json()["damaged_tickets"]]
        assert tid in ids, f"Expected missing-item ticket {tid} in manager pending queue: {ids}"
    print(f"[PASS] Test 6: report_missing_item ({tid}) verified & visible in manager pending queue.")


def test_7_live_chat_routing():
    with TestClient(app) as client:
        client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        r = client.post(
            "/api/chat",
            json={"message": "What stage is my return RET-20001 at?", "thread_id": "p1-12t-chat"},
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["routed_agent"] == "order_agent", data
        assert "picked" in data["response"].lower() or "ret-20001" in data["response"].lower(), data
    print("[PASS] Test 7: Live /api/chat routed return tracking to order_agent.")


if __name__ == "__main__":
    init_db()
    _cleanup()
    try:
        test_1_schemas_hide_customer_id()
        test_2_check_order_eligibility()
        test_3_check_warranty()
        test_4_get_return_label_and_pdf()
        test_5_track_return()
        test_6_report_missing_item()
        test_7_live_chat_routing()
        print("\nALL 12-TOOL PHASE 1 TESTS PASSED (7/7).")
    finally:
        _cleanup()
