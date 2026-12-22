"""
src/services/sms_service.py
--------------------------------------------------------------------------------
SMS Order Updates adapter with:
  - Default 'mock' mode (works with zero API keys or external calls)
  - Optional 'twilio' mode controlled by SMS_PROVIDER, TWILIO_ACCOUNT_SID,
    TWILIO_AUTH_TOKEN, and TWILIO_FROM_NUMBER in .env
  - Bounded timeout & retries via integration_utils.execute_with_retry
  - Graceful fallback when settings are missing or Twilio is unreachable
  - Privacy-safe logging (only masked phone numbers; credentials never logged)
--------------------------------------------------------------------------------
"""

from __future__ import annotations

import logging
import sys

import httpx

from src.services.integration_utils import (
    execute_with_retry,
    get_service_mode,
    read_float_env,
    read_int_env,
    read_integration_env,
)

logger = logging.getLogger("supportdesk-sms")
if not logger.handlers:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s [SMS] %(levelname)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

TWILIO_API_BASE_URL = "https://api.twilio.com"


def send_sms_message(
    *,
    sms_id: str,
    to_phone: str,
    phone_masked: str,
    body: str,
    provider_override: str | None = None,
    api_base_url: str | None = None,
) -> dict:
    """
    Send an SMS notification via Twilio (or mock mode by default).
    Never raises unhandled exceptions so chat keeps working gracefully.
    """
    provider = (provider_override or get_service_mode("SMS_PROVIDER", "mock")).strip().lower()
    if provider == "mock":
        msg_id = f"MOCK-SMS-{sms_id}"
        logger.info("Mock SMS sent: sms_id=%s msg_id=%s to=%s", sms_id, msg_id, phone_masked)
        return {
            "ok": True,
            "fallback": False,
            "provider": "mock",
            "status": "Sent",
            "provider_message_id": msg_id,
            "friendly_message": f"SMS update ({sms_id}) sent to {phone_masked} (mock SMS mode).",
        }

    account_sid = read_integration_env("TWILIO_ACCOUNT_SID")
    auth_token = read_integration_env("TWILIO_AUTH_TOKEN")
    from_number = read_integration_env("TWILIO_FROM_NUMBER")
    if not account_sid or not auth_token or not from_number:
        logger.warning(
            "Twilio SMS mode selected but credentials are missing; queueing sms_id=%s internally",
            sms_id,
        )
        return {
            "ok": False,
            "fallback": True,
            "provider": "fallback",
            "status": "Fallback - Queued",
            "provider_message_id": f"QUEUE-{sms_id}",
            "friendly_message": (
                f"SMS delivery is not configured yet, so your order update ({sms_id}) "
                f"for {phone_masked} was queued internally."
            ),
        }

    timeout_seconds = read_float_env("SMS_TIMEOUT_SECONDS", 5.0, minimum=0.5, maximum=20.0)
    max_retries = read_int_env("SMS_MAX_RETRIES", 2, minimum=0, maximum=4)
    base = (api_base_url or TWILIO_API_BASE_URL).rstrip("/")
    url = f"{base}/2010-04-01/Accounts/{account_sid}/Messages.json"
    form_data = {"From": from_number, "To": to_phone, "Body": body}

    def _send() -> dict:
        with httpx.Client(timeout=timeout_seconds) as client:
            resp = client.post(url, data=form_data, auth=(account_sid, auth_token))
            resp.raise_for_status()
            return resp.json()

    ok, data, err_msg = execute_with_retry(
        _send,
        max_retries=max_retries,
        backoff_seconds=0.2,
        service_name="Twilio SMS",
    )
    if not ok or not isinstance(data, dict):
        logger.warning(
            "Twilio SMS unavailable for sms_id=%s (%s); falling back to internal queue",
            sms_id,
            err_msg,
        )
        return {
            "ok": False,
            "fallback": True,
            "provider": "fallback",
            "status": "Fallback - Queued",
            "provider_message_id": f"QUEUE-{sms_id}",
            "friendly_message": (
                f"SMS delivery is temporarily unavailable, so your order update ({sms_id}) "
                f"for {phone_masked} was queued internally."
            ),
        }

    sid = str(data.get("sid") or f"TWL-{sms_id}")
    logger.info("Twilio SMS sent: sms_id=%s sid=%s to=%s", sms_id, sid, phone_masked)
    return {
        "ok": True,
        "fallback": False,
        "provider": "twilio",
        "status": "Sent",
        "provider_message_id": sid,
        "friendly_message": f"SMS update ({sms_id}) sent to {phone_masked}.",
    }
