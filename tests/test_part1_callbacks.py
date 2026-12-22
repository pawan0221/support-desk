"""
Part 1: Callback Booking (Google Calendar) Verification Suite.
Tests:
  1. schedule_callback MCP schema exposes NO customer_id parameter.
  2. Validation checks: past date, invalid time (03:00), bad phone ('123'), short topic.
  3. Cross-customer order denial (CUST-501 referencing ORD-102).
  4. Confirmation gate (confirmed=False -> confirmation_required=True, no DB/audit row).
  5. Confirmed mock booking: CB-... + MOCK-GCAL-..., masked phone stored in DB & AuditLog,
     raw phone digits NEVER stored anywhere in CallbackBooking or AuditLog.
  6. Duplicate slot blocked & per-customer rate limit enforced.
  7. Google Calendar fallback when credentials missing AND when endpoint is unreachable
     (timeout/retry -> graceful 'Fallback - Queued' status, no crash).
  8. GET /api/callbacks auth & customer ownership scoping.
  9. Live /api/chat routes callback request to ticket_agent.
"""

import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.api import app
from src.auth import create_session_token, SESSION_COOKIE_NAME
from src.database import AuditLog, CallbackBooking, get_db, init_db
from src.mcp_client import extract_tool_text, get_mcp_tools, run_async
from src.services.calendar_service import create_calendar_callback_event
from src.services.integration_utils import reset_rate_limits
from src.tools.customer_tools import schedule_callback_impl

ENV = dotenv_values(ROOT / ".env")
SUPPORT_USER = ENV.get("SUPPORT_USERNAME", "")
SUPPORT_PASS = ENV.get("SUPPORT_PASSWORD", "")

RAW_TEST_PHONE = "5559876543"
FORMATTED_TEST_PHONE = "+1 (555) 987-6543"
TOMORROW = (datetime.utcnow().date() + timedelta(days=1)).strftime("%Y-%m-%d")
YESTERDAY = (datetime.utcnow().date() - timedelta(days=1)).strftime("%Y-%m-%d")


def _call_mcp_callback(args: dict, customer_id: str = "CUST-501") -> dict:
    async def _invoke():
        tools = await get_mcp_tools(
            ["schedule_callback"],
            customer_id=customer_id,
            actor_username="part1_cb_tester",
            actor_role="support",
            thread_id="cb-test-thread",
        )
        raw = await tools[0].ainvoke(args)
        return json.loads(extract_tool_text(raw))

    return run_async(_invoke())


def _cleanup():
    reset_rate_limits()
    with get_db() as session:
        session.query(CallbackBooking).filter(CallbackBooking.topic.like("P1 Test%")).delete(
            synchronize_session=False
        )
        session.query(AuditLog).filter(AuditLog.actor_username == "part1_cb_tester").delete(
            synchronize_session=False
        )


def test_1_schema_hides_customer_id():
    async def _load():
        return await get_mcp_tools(["schedule_callback"], customer_id="CUST-501", actor_username="part1_cb_tester")

    tools = run_async(_load())
    assert len(tools) == 1
    tool = tools[0]
    schema = tool.args_schema if isinstance(tool.args_schema, dict) else (
        tool.args_schema.model_json_schema() if hasattr(tool.args_schema, "model_json_schema") else {}
    )
    props = set((schema.get("properties") or {}).keys())
    assert "customer_id" not in props, f"schedule_callback leaked customer_id: {props}"
    assert {"date", "time_slot", "phone_number", "topic", "confirmed"}.issubset(props)
    print("[PASS] Test 1: schedule_callback MCP schema hides customer_id.")


def test_2_validation_and_ownership():
    bad_date = _call_mcp_callback({
        "date": YESTERDAY, "time_slot": "14:00", "phone_number": FORMATTED_TEST_PHONE,
        "topic": "P1 Test past date", "confirmed": True,
    })
    assert bad_date["scheduled"] is False and "past" in bad_date["error"]

    bad_time = _call_mcp_callback({
        "date": TOMORROW, "time_slot": "03:00", "phone_number": FORMATTED_TEST_PHONE,
        "topic": "P1 Test bad time", "confirmed": True,
    })
    assert bad_time["scheduled"] is False and "09:00 and 18:00" in bad_time["error"]

    bad_phone = _call_mcp_callback({
        "date": TOMORROW, "time_slot": "14:00", "phone_number": "123",
        "topic": "P1 Test bad phone", "confirmed": True,
    })
    assert bad_phone["scheduled"] is False and "7 to 15 digits" in bad_phone["error"]

    bad_topic = _call_mcp_callback({
        "date": TOMORROW, "time_slot": "14:00", "phone_number": FORMATTED_TEST_PHONE,
        "topic": "Hi", "confirmed": True,
    })
    assert bad_topic["scheduled"] is False and "topic" in bad_topic["error"].lower()

    wrong_owner = _call_mcp_callback({
        "date": TOMORROW, "time_slot": "14:00", "phone_number": FORMATTED_TEST_PHONE,
        "topic": "P1 Test wrong owner", "order_id": "ORD-102", "confirmed": True,
    })
    assert wrong_owner["scheduled"] is False and "Access denied" in wrong_owner["error"]
    print("[PASS] Test 2: Validation rules and cross-customer order denial enforced.")


def test_3_confirmation_gate_and_mock_booking_privacy():
    confirm_req = _call_mcp_callback({
        "date": TOMORROW, "time_slot": "14:30", "phone_number": FORMATTED_TEST_PHONE,
        "topic": "P1 Test delayed delivery callback", "order_id": "ORD-106", "confirmed": False,
    })
    assert confirm_req["scheduled"] is False and confirm_req.get("confirmation_required") is True
    assert confirm_req["phone_masked"] == "***-***-6543"
    assert RAW_TEST_PHONE not in json.dumps(confirm_req)

    with get_db() as session:
        count_before = session.query(CallbackBooking).filter(
            CallbackBooking.topic == "P1 Test delayed delivery callback"
        ).count()
    assert count_before == 0, "Confirmation gate must not write to DB"

    booked = _call_mcp_callback({
        "date": TOMORROW, "time_slot": "14:30", "phone_number": FORMATTED_TEST_PHONE,
        "topic": "P1 Test delayed delivery callback", "order_id": "ORD-106", "confirmed": True,
    })
    assert booked["scheduled"] is True
    assert booked["booking_id"].startswith("CB-")
    assert booked["calendar_event_id"].startswith("MOCK-GCAL-")
    assert booked["provider"] == "mock"
    assert booked["phone_masked"] == "***-***-6543"
    assert RAW_TEST_PHONE not in json.dumps(booked)

    with get_db() as session:
        row = session.query(CallbackBooking).filter(
            CallbackBooking.booking_id == booked["booking_id"]
        ).first()
        assert row is not None and row.phone_masked == "***-***-6543"
        audit = session.query(AuditLog).filter(
            AuditLog.action == "schedule_callback",
            AuditLog.target_id == booked["booking_id"],
        ).first()
        assert audit is not None
        assert "***-***-6543" in (audit.details or "")
        assert RAW_TEST_PHONE not in (audit.details or "")

    # Duplicate slot blocked
    dup = _call_mcp_callback({
        "date": TOMORROW, "time_slot": "14:30", "phone_number": FORMATTED_TEST_PHONE,
        "topic": "P1 Test duplicate slot", "confirmed": True,
    })
    assert dup["scheduled"] is False and "already have a callback" in dup["error"]
    print(f"[PASS] Test 3: Confirmation gate, mock booking ({booked['booking_id']}), privacy masking, & duplicate check verified.")


def test_4_rate_limit_and_api_scoping():
    reset_rate_limits()
    # Test rate limit in-process (max 5 calls/hour per customer)
    for idx in range(5):
        res = json.loads(schedule_callback_impl(
            date=TOMORROW,
            time_slot=f"{10 + idx:02d}:00",
            phone_number=FORMATTED_TEST_PHONE,
            topic=f"P1 Test rate {idx}",
            confirmed=True,
            customer_id="CUST-501",
            actor_username="part1_cb_tester",
            actor_role="support",
        ))
        assert res["scheduled"] is True, res

    limited = json.loads(schedule_callback_impl(
        date=TOMORROW,
        time_slot="17:00",
        phone_number=FORMATTED_TEST_PHONE,
        topic="P1 Test rate overflow",
        confirmed=True,
        customer_id="CUST-501",
        actor_username="part1_cb_tester",
        actor_role="support",
    ))
    assert limited["scheduled"] is False and limited.get("rate_limited") is True

    # GET /api/callbacks auth & ownership scoping
    with TestClient(app) as client:
        assert client.get("/api/callbacks").status_code == 401

        r_login = client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        assert r_login.status_code == 200
        r_list = client.get("/api/callbacks")
        assert r_list.status_code == 200
        rows = r_list.json()["callbacks"]
        assert len(rows) >= 5
        assert all(r["customer_id"] == "CUST-501" for r in rows)
        assert RAW_TEST_PHONE not in json.dumps(rows)

        # Signed cookie for CUST-502 must NOT see CUST-501 callbacks
        client.cookies.clear()
        other_token = create_session_token("bob_test", "support", customer_id="CUST-502")
        r_other = client.get("/api/callbacks", cookies={SESSION_COOKIE_NAME: other_token})
        assert r_other.status_code == 200
        assert all(r["customer_id"] == "CUST-502" for r in r_other.json()["callbacks"])
    print("[PASS] Test 4: Rate limit (5/hr) and GET /api/callbacks customer scoping verified.")


def test_5_google_fallback_missing_creds_and_unreachable():
    # Missing Google credentials -> graceful fallback
    with patch("src.services.calendar_service.read_integration_env", return_value=""):
        res_missing = create_calendar_callback_event(
            booking_id="CB-TEST1",
            customer_id="CUST-501",
            scheduled_date=TOMORROW,
            time_slot="11:30",
            timezone="UTC",
            topic="P1 Test missing creds",
            order_id="ORD-106",
            phone_masked="***-***-6543",
            provider_override="google",
        )
    assert res_missing["fallback"] is True
    assert res_missing["status"] == "Fallback - Queued"
    assert "not configured" in res_missing["friendly_message"].lower()

    # Unreachable Google endpoint -> bounded retries + friendly fallback
    def _fake_env(key: str, default: str = "") -> str:
        mapping = {
            "GOOGLE_CALENDAR_ID": "primary",
            "GOOGLE_CALENDAR_ACCESS_TOKEN": "tok_secret_value_should_never_leak",
        }
        return mapping.get(key, default)

    with patch("src.services.calendar_service.read_integration_env", side_effect=_fake_env), \
         patch("src.services.calendar_service.read_float_env", return_value=0.5), \
         patch("src.services.calendar_service.read_int_env", return_value=1):
        res_down = create_calendar_callback_event(
            booking_id="CB-TEST2",
            customer_id="CUST-501",
            scheduled_date=TOMORROW,
            time_slot="12:30",
            timezone="UTC",
            topic="P1 Test unreachable",
            order_id="ORD-106",
            phone_masked="***-***-6543",
            provider_override="google",
            api_base_url="http://127.0.0.1:9",
        )
    assert res_down["fallback"] is True
    assert res_down["status"] == "Fallback - Queued"
    assert "temporarily unavailable" in res_down["friendly_message"].lower()
    assert "tok_secret_value_should_never_leak" not in json.dumps(res_down)
    print("[PASS] Test 5: Google Calendar missing-key & unreachable fallback verified (no token leak).")


def test_6_live_chat_routing():
    with TestClient(app) as client:
        client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        r = client.post(
            "/api/chat",
            json={
                "message": f"Please schedule a callback on {TOMORROW} at 15:00 to +1 555 222 3344 about my delayed order ORD-106.",
                "thread_id": "p1-cb-chat",
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["routed_agent"] == "ticket_agent", f"Unexpected route: {data}"
        assert "5552223344" not in data["response"].replace(" ", "").replace("-", "")
    print("[PASS] Test 6: Live /api/chat routed callback booking to ticket_agent.")


if __name__ == "__main__":
    init_db()
    _cleanup()
    try:
        test_1_schema_hides_customer_id()
        test_2_validation_and_ownership()
        test_3_confirmation_gate_and_mock_booking_privacy()
        test_4_rate_limit_and_api_scoping()
        test_5_google_fallback_missing_creds_and_unreachable()
        test_6_live_chat_routing()
        print("\nALL PART 1 CALLBACK TESTS PASSED (6/6).")
    finally:
        _cleanup()
