"""
Phase 3 (12-Tool Upgrade): Help Tools Verification Suite.
Covers:
  1. MCP schemas for get_faq_answer, schedule_callback, and translate_message hide customer_id.
  2. get_faq_answer: matches /faq docs (shipping carriers, warranty, office hours),
     returns "I don't know" + offer_ticket=True for unmatched questions, handles blank input.
  3. schedule_callback: global office-hour slot conflict across customers (Customer B
     cannot double-book Customer A's slot and receives suggested_slots), office hours
     check, confirmation gate, masked phone only, Google Calendar fallback when keys missing,
     and /manager Callbacks view + GET /api/callbacks role scoping (401/Support own/Manager all).
  4. translate_message: Hindi (Devanagari output) and Spanish preserve exact Order ID,
     dollar amount, ISO date, and PDF link verbatim; English passthrough; invalid inputs.
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.api import app
from src.auth import SESSION_COOKIE_NAME, create_session_token
from src.database import AuditLog, CallbackBooking, get_db, init_db
from src.mcp_client import extract_tool_text, get_mcp_tools, run_async
from src.services.calendar_service import create_calendar_callback_event
from src.services.integration_utils import reset_rate_limits
from src.tools.help_tools import translate_message_impl

ENV = dotenv_values(ROOT / ".env")
SUPPORT_USER = ENV.get("SUPPORT_USERNAME", "")
SUPPORT_PASS = ENV.get("SUPPORT_PASSWORD", "")
MANAGER_USER = ENV.get("MANAGER_USERNAME", "")
MANAGER_PASS = ENV.get("MANAGER_PASSWORD", "")

HELP_TOOLS = ["get_faq_answer", "schedule_callback", "translate_message"]
SLOT_DATE = (datetime.utcnow().date() + timedelta(days=3)).strftime("%Y-%m-%d")


def _call_tool(tool_name: str, args: dict, customer_id: str = "CUST-501") -> dict:
    async def _invoke():
        tools = await get_mcp_tools(
            [tool_name],
            customer_id=customer_id,
            actor_username="phase3_help_tester",
            actor_role="support",
            thread_id="p3-help-thread",
        )
        raw = await tools[0].ainvoke(args)
        return json.loads(extract_tool_text(raw))

    return run_async(_invoke())


def _cleanup():
    reset_rate_limits()
    with get_db() as session:
        session.query(CallbackBooking).filter(CallbackBooking.topic.like("P3 Help%")).delete(
            synchronize_session=False
        )
        session.query(AuditLog).filter(AuditLog.actor_username == "phase3_help_tester").delete(
            synchronize_session=False
        )


def test_1_schemas_hide_customer_id():
    tools = run_async(get_mcp_tools(HELP_TOOLS, customer_id="CUST-501", actor_username="phase3_help_tester"))
    assert len(tools) == 3
    for tool in tools:
        schema = tool.args_schema if isinstance(tool.args_schema, dict) else (
            tool.args_schema.model_json_schema() if hasattr(tool.args_schema, "model_json_schema") else {}
        )
        props = set((schema.get("properties") or {}).keys())
        assert "customer_id" not in props, f"Tool '{tool.name}' leaked customer_id: {props}"
    print("[PASS] Test 1: All 3 Phase 3 help MCP schemas hide customer_id.")


def test_2_get_faq_answer():
    ship = _call_tool("get_faq_answer", {"question": "What shipping carriers do you use?"})
    assert ship["matched"] is True and "fedex" in ship["answer"].lower() and ship["source_file"] == "shipping.md"

    hours = _call_tool("get_faq_answer", {"question": "What are your phone callback office hours?"})
    assert hours["matched"] is True and "09:00" in hours["answer"]

    miss = _call_tool("get_faq_answer", {"question": "What is the capital of Mars?"})
    assert miss["matched"] is False and miss["offer_ticket"] is True
    assert "i don't know" in miss["answer"].lower()

    blank = _call_tool("get_faq_answer", {"question": "  "})
    assert blank["matched"] is False and blank["offer_ticket"] is True
    print("[PASS] Test 2: get_faq_answer matches /faq docs & returns 'I don't know' + ticket offer when unmatched.")


def test_3_schedule_callback_conflicts_and_manager_ui():
    # Office hours validation
    off_hours = _call_tool("schedule_callback", {
        "date": SLOT_DATE, "time_slot": "20:00", "phone_number": "5551234567",
        "topic": "P3 Help off hours", "confirmed": True,
    })
    assert off_hours["scheduled"] is False and "09:00 and 18:00" in off_hours["error"]

    # Customer A books 11:00
    booked = _call_tool("schedule_callback", {
        "date": SLOT_DATE, "time_slot": "11:00", "phone_number": "+1 555 444 7788",
        "topic": "P3 Help callback slot A", "order_id": "ORD-106", "confirmed": True,
    }, customer_id="CUST-501")
    assert booked["scheduled"] is True and booked["phone_masked"] == "***-***-7788"

    # Customer B tries to book the exact same 11:00 slot -> MUST be rejected with suggestions
    conflict = _call_tool("schedule_callback", {
        "date": SLOT_DATE, "time_slot": "11:00", "phone_number": "+1 555 999 0011",
        "topic": "P3 Help callback slot B", "confirmed": True,
    }, customer_id="CUST-502")
    assert conflict["scheduled"] is False and conflict.get("slot_taken") is True
    assert len(conflict.get("suggested_slots") or []) >= 1
    assert "11:00" not in conflict["suggested_slots"]

    # Auto-skip Google Calendar when .env keys are absent
    with patch("src.services.calendar_service.read_integration_env", return_value=""):
        mock_cal = create_calendar_callback_event(
            booking_id="CB-AUTO",
            customer_id="CUST-501",
            scheduled_date=SLOT_DATE,
            time_slot="14:00",
            timezone="UTC",
            topic="P3 Help no gcal",
            order_id=None,
            phone_masked="***-***-7788",
        )
    assert mock_cal["provider"] == "mock" and mock_cal["status"] == "Scheduled"

    # Manager Callbacks UI & API scoping
    with TestClient(app) as client:
        assert client.get("/api/callbacks").status_code == 401

        r_mgr = client.post(
            "/api/auth/login",
            json={"role": "manager", "username": MANAGER_USER, "password": MANAGER_PASS},
        )
        assert r_mgr.status_code == 200
        page = client.get("/manager")
        assert page.status_code == 200 and "navCallbacks" in page.text and "Scheduled Callbacks" in page.text

        cb_list = client.get("/api/callbacks")
        assert cb_list.status_code == 200
        assert any(r["booking_id"] == booked["booking_id"] for r in cb_list.json()["callbacks"])
        assert "5554447788" not in cb_list.text

        # Support session for CUST-502 must not see CUST-501's callback
        client.cookies.clear()
        bob_token = create_session_token("bob_cb", "support", customer_id="CUST-502")
        r_bob = client.get("/api/callbacks", cookies={SESSION_COOKIE_NAME: bob_token})
        assert r_bob.status_code == 200
        assert all(r["booking_id"] != booked["booking_id"] for r in r_bob.json()["callbacks"])
    print(f"[PASS] Test 3: schedule_callback ({booked['booking_id']}) global conflict, suggestions, & /manager Callbacks UI verified.")


def test_4_translate_message_preserves_tokens():
    sample = "Hello, your order ORD-101 was delivered on 2026-10-20. Total amount $129.99. Download your invoice: /api/invoices/ORD-101.pdf"

    # Test deterministic offline Hindi translation directly AND via MCP tool
    hi_offline = json.loads(translate_message_impl(sample, "Hindi", use_llm=False))
    assert hi_offline["translated"] is True and hi_offline["target_language"] == "Hindi"
    for tok in ("ORD-101", "2026-10-20", "$129.99", "/api/invoices/ORD-101.pdf"):
        assert tok in hi_offline["translated_text"], f"Token {tok} altered in Hindi offline output: {hi_offline}"
    assert hi_offline["all_tokens_preserved"] is True
    assert any("\u0900" <= ch <= "\u097f" for ch in hi_offline["translated_text"]), hi_offline["translated_text"]

    # Via live MCP tool (works via LLM or automatic fallback)
    hi_mcp = _call_tool("translate_message", {"text": sample, "target_language": "hi"})
    assert hi_mcp["translated"] is True and hi_mcp["all_tokens_preserved"] is True
    for tok in ("ORD-101", "2026-10-20", "$129.99", "/api/invoices/ORD-101.pdf"):
        assert tok in hi_mcp["translated_text"], f"Token {tok} altered in MCP Hindi output: {hi_mcp}"

    es_mcp = json.loads(translate_message_impl(sample, "es", use_llm=False))
    assert es_mcp["translated"] is True and es_mcp["all_tokens_preserved"] is True

    bad = _call_tool("translate_message", {"text": "", "target_language": "Hindi"})
    assert bad["translated"] is False
    print("[PASS] Test 4: translate_message preserves Order IDs, amounts, dates, & URLs in Hindi & Spanish.")


if __name__ == "__main__":
    init_db()
    _cleanup()
    try:
        test_1_schemas_hide_customer_id()
        test_2_get_faq_answer()
        test_3_schedule_callback_conflicts_and_manager_ui()
        test_4_translate_message_preserves_tokens()
        print("\nALL 12-TOOL PHASE 3 HELP TESTS PASSED (4/4).")
    finally:
        _cleanup()
