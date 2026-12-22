"""
Part 2: SMS Order Updates Verification Suite.
Tests:
  1. send_order_sms_update MCP schema hides customer_id.
  2. Validation checks (bad phone, invalid update_type) and cross-customer denial (ORD-102).
  3. Confirmation gate writes zero DB rows / audit logs; confirmed mock SMS stores
     SMS-..., MOCK-SMS-..., and masked phone only (raw phone digits absent everywhere).
  4. Rate limit (5/hr per customer) and GET /api/sms-updates auth & customer isolation.
  5. Twilio missing-key and unreachable endpoint fallback (no credentials or raw phone leaked).
  6. Live /api/chat routes SMS order update request to order_agent.
"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.api import app
from src.auth import SESSION_COOKIE_NAME, create_session_token
from src.database import AuditLog, SmsNotification, get_db, init_db
from src.mcp_client import extract_tool_text, get_mcp_tools, run_async
from src.services.integration_utils import reset_rate_limits
from src.services.sms_service import send_sms_message
from src.tools.customer_tools import send_order_sms_update_impl

ENV = dotenv_values(ROOT / ".env")
SUPPORT_USER = ENV.get("SUPPORT_USERNAME", "")
SUPPORT_PASS = ENV.get("SUPPORT_PASSWORD", "")

RAW_DIGITS = "5553334455"
FORMATTED_PHONE = "+1 (555) 333-4455"


def _call_mcp_sms(args: dict, customer_id: str = "CUST-501") -> dict:
    async def _invoke():
        tools = await get_mcp_tools(
            ["send_order_sms_update"],
            customer_id=customer_id,
            actor_username="part2_sms_tester",
            actor_role="support",
            thread_id="sms-test-thread",
        )
        raw = await tools[0].ainvoke(args)
        return json.loads(extract_tool_text(raw))

    return run_async(_invoke())


def _cleanup():
    reset_rate_limits()
    with get_db() as session:
        session.query(SmsNotification).filter(SmsNotification.phone_masked == "***-***-4455").delete(
            synchronize_session=False
        )
        session.query(AuditLog).filter(AuditLog.actor_username == "part2_sms_tester").delete(
            synchronize_session=False
        )


def test_1_schema_hides_customer_id():
    tools = run_async(get_mcp_tools(["send_order_sms_update"], customer_id="CUST-501", actor_username="part2_sms_tester"))
    assert len(tools) == 1
    tool = tools[0]
    schema = tool.args_schema if isinstance(tool.args_schema, dict) else (
        tool.args_schema.model_json_schema() if hasattr(tool.args_schema, "model_json_schema") else {}
    )
    props = set((schema.get("properties") or {}).keys())
    assert "customer_id" not in props, f"send_order_sms_update leaked customer_id: {props}"
    assert {"order_id", "phone_number", "update_type", "confirmed"}.issubset(props)
    print("[PASS] Test 1: send_order_sms_update MCP schema hides customer_id.")


def test_2_validation_and_ownership():
    bad_type = _call_mcp_sms({
        "order_id": "ORD-106", "phone_number": FORMATTED_PHONE,
        "update_type": "spam_promo", "confirmed": True,
    })
    assert bad_type["sent"] is False and "Invalid update_type" in bad_type["error"]

    bad_phone = _call_mcp_sms({
        "order_id": "ORD-106", "phone_number": "1234",
        "update_type": "order_status", "confirmed": True,
    })
    assert bad_phone["sent"] is False and "7 to 15 digits" in bad_phone["error"]

    wrong_owner = _call_mcp_sms({
        "order_id": "ORD-102", "phone_number": FORMATTED_PHONE,
        "update_type": "order_status", "confirmed": True,
    })
    assert wrong_owner["sent"] is False and "Access denied" in wrong_owner["error"]
    print("[PASS] Test 2: SMS validation and cross-customer order denial enforced.")


def test_3_confirmation_gate_and_mock_sms_privacy():
    confirm = _call_mcp_sms({
        "order_id": "ORD-106", "phone_number": FORMATTED_PHONE,
        "update_type": "delivery_update", "confirmed": False,
    })
    assert confirm["sent"] is False and confirm.get("confirmation_required") is True
    assert confirm["phone_masked"] == "***-***-4455"
    assert RAW_DIGITS not in json.dumps(confirm)

    with get_db() as session:
        before = session.query(SmsNotification).filter(SmsNotification.phone_masked == "***-***-4455").count()
    assert before == 0

    sent = _call_mcp_sms({
        "order_id": "ORD-106", "phone_number": FORMATTED_PHONE,
        "update_type": "delivery_update", "confirmed": True,
    })
    assert sent["sent"] is True
    assert sent["sms_id"].startswith("SMS-")
    assert sent["provider_message_id"].startswith("MOCK-SMS-")
    assert sent["provider"] == "mock"
    assert sent["phone_masked"] == "***-***-4455"
    assert RAW_DIGITS not in json.dumps(sent)

    with get_db() as session:
        row = session.query(SmsNotification).filter(SmsNotification.sms_id == sent["sms_id"]).first()
        assert row is not None and row.phone_masked == "***-***-4455"
        audit = session.query(AuditLog).filter(
            AuditLog.action == "send_order_sms_update",
            AuditLog.target_id == sent["sms_id"],
        ).first()
        assert audit is not None and "***-***-4455" in (audit.details or "")
        assert RAW_DIGITS not in (audit.details or "")
    print(f"[PASS] Test 3: Confirmation gate, mock SMS ({sent['sms_id']}), & privacy masking verified.")


def test_4_rate_limit_and_api_scoping():
    reset_rate_limits()
    for _ in range(5):
        res = json.loads(send_order_sms_update_impl(
            order_id="ORD-106",
            phone_number=FORMATTED_PHONE,
            update_type="order_status",
            confirmed=True,
            customer_id="CUST-501",
            actor_username="part2_sms_tester",
            actor_role="support",
        ))
        assert res["sent"] is True, res

    limited = json.loads(send_order_sms_update_impl(
        order_id="ORD-106",
        phone_number=FORMATTED_PHONE,
        update_type="order_status",
        confirmed=True,
        customer_id="CUST-501",
        actor_username="part2_sms_tester",
        actor_role="support",
    ))
    assert limited["sent"] is False and limited.get("rate_limited") is True

    with TestClient(app) as client:
        assert client.get("/api/sms-updates").status_code == 401
        r_login = client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        assert r_login.status_code == 200
        r_list = client.get("/api/sms-updates")
        assert r_list.status_code == 200
        rows = r_list.json()["sms_updates"]
        assert len(rows) >= 5
        assert all(r["customer_id"] == "CUST-501" for r in rows)
        assert RAW_DIGITS not in json.dumps(rows)

        client.cookies.clear()
        other_token = create_session_token("bob_test", "support", customer_id="CUST-502")
        r_other = client.get("/api/sms-updates", cookies={SESSION_COOKIE_NAME: other_token})
        assert r_other.status_code == 200
        assert all(r["customer_id"] == "CUST-502" for r in r_other.json()["sms_updates"])
    print("[PASS] Test 4: Rate limit (5/hr) and GET /api/sms-updates customer isolation verified.")


def test_5_twilio_fallback():
    with patch("src.services.sms_service.read_integration_env", return_value=""):
        res_missing = send_sms_message(
            sms_id="SMS-MISS",
            to_phone=FORMATTED_PHONE,
            phone_masked="***-***-4455",
            body="Test body",
            provider_override="twilio",
        )
    assert res_missing["fallback"] is True and res_missing["status"] == "Fallback - Queued"

    def _fake_env(key: str, default: str = "") -> str:
        return {
            "TWILIO_ACCOUNT_SID": "AC_FAKE_SID",
            "TWILIO_AUTH_TOKEN": "tw_secret_token_never_leak",
            "TWILIO_FROM_NUMBER": "+15550001111",
        }.get(key, default)

    with patch("src.services.sms_service.read_integration_env", side_effect=_fake_env), \
         patch("src.services.sms_service.read_float_env", return_value=0.5), \
         patch("src.services.sms_service.read_int_env", return_value=1):
        res_down = send_sms_message(
            sms_id="SMS-DOWN",
            to_phone=FORMATTED_PHONE,
            phone_masked="***-***-4455",
            body="Test body",
            provider_override="twilio",
            api_base_url="http://127.0.0.1:9",
        )
    assert res_down["fallback"] is True and res_down["status"] == "Fallback - Queued"
    assert "tw_secret_token_never_leak" not in json.dumps(res_down)
    assert RAW_DIGITS not in json.dumps(res_down)
    print("[PASS] Test 5: Twilio missing-key & unreachable fallback verified (no leaks).")


def test_6_live_chat_routing():
    with TestClient(app) as client:
        client.post(
            "/api/auth/login",
            json={"role": "support", "username": SUPPORT_USER, "password": SUPPORT_PASS},
        )
        r = client.post(
            "/api/chat",
            json={
                "message": "Please text me an SMS delivery update for ORD-106 at +1 555 888 9900.",
                "thread_id": "p2-sms-chat",
            },
        )
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["routed_agent"] == "order_agent", f"Unexpected route: {data}"
        assert "5558889900" not in data["response"].replace(" ", "").replace("-", "")
    print("[PASS] Test 6: Live /api/chat routed SMS update request to order_agent.")


if __name__ == "__main__":
    init_db()
    _cleanup()
    try:
        test_1_schema_hides_customer_id()
        test_2_validation_and_ownership()
        test_3_confirmation_gate_and_mock_sms_privacy()
        test_4_rate_limit_and_api_scoping()
        test_5_twilio_fallback()
        test_6_live_chat_routing()
        print("\nALL PART 2 SMS TESTS PASSED (6/6).")
    finally:
        _cleanup()
