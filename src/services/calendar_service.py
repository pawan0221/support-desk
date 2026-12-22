"""
src/services/calendar_service.py
--------------------------------------------------------------------------------
Google Calendar callback booking adapter with:
  - Default 'mock' mode (works with zero API keys or external calls)
  - Optional 'google' mode controlled by CALENDAR_PROVIDER, GOOGLE_CALENDAR_ID,
    and GOOGLE_CALENDAR_ACCESS_TOKEN in .env
  - Bounded timeout and retries via integration_utils.execute_with_retry
  - Graceful internal-queue fallback when settings are missing or service is down
  - Privacy-safe payloads (only masked phone numbers; tokens never logged)
--------------------------------------------------------------------------------
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta
from urllib.parse import quote

import httpx

from src.services.integration_utils import (
    get_service_mode,
    read_float_env,
    read_int_env,
    read_integration_env,
    execute_with_retry,
)

logger = logging.getLogger("supportdesk-calendar")
if not logger.handlers:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s [CALENDAR] %(levelname)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

GOOGLE_CALENDAR_BASE_URL = "https://www.googleapis.com/calendar/v3"


def _build_iso_window(scheduled_date: str, time_slot: str, duration_minutes: int = 30) -> tuple[str, str]:
    start_dt = datetime.strptime(f"{scheduled_date} {time_slot}", "%Y-%m-%d %H:%M")
    end_dt = start_dt + timedelta(minutes=duration_minutes)
    return start_dt.strftime("%Y-%m-%dT%H:%M:00"), end_dt.strftime("%Y-%m-%dT%H:%M:00")


def create_calendar_callback_event(
    *,
    booking_id: str,
    customer_id: str,
    scheduled_date: str,
    time_slot: str,
    timezone: str,
    topic: str,
    order_id: str | None,
    phone_masked: str,
    provider_override: str | None = None,
    api_base_url: str | None = None,
) -> dict:
    """
    Create a callback event on Google Calendar (or in mock mode by default).
    Never raises unhandled errors so customer chat stays resilient.
    """
    configured_mode = read_integration_env("CALENDAR_PROVIDER", "").lower()
    if provider_override:
        provider = provider_override.strip().lower()
    elif configured_mode:
        provider = configured_mode
    elif read_integration_env("GOOGLE_CALENDAR_ID") and read_integration_env("GOOGLE_CALENDAR_ACCESS_TOKEN"):
        provider = "google"
    else:
        provider = "mock"
    if provider == "mock":
        event_id = f"MOCK-GCAL-{booking_id}"
        logger.info(
            "Mock calendar event created: booking=%s event=%s slot=%s %s %s phone=%s",
            booking_id,
            event_id,
            scheduled_date,
            time_slot,
            timezone,
            phone_masked,
        )
        return {
            "ok": True,
            "fallback": False,
            "provider": "mock",
            "status": "Scheduled",
            "event_id": event_id,
            "calendar_link": None,
            "friendly_message": (
                f"Your callback ({booking_id}) is scheduled for {scheduled_date} at {time_slot} {timezone} "
                f"to {phone_masked} (mock calendar mode)."
            ),
        }

    calendar_id = read_integration_env("GOOGLE_CALENDAR_ID")
    access_token = read_integration_env("GOOGLE_CALENDAR_ACCESS_TOKEN")
    if not calendar_id or not access_token:
        logger.warning(
            "Google Calendar mode selected but credentials are missing; queueing booking=%s internally",
            booking_id,
        )
        return {
            "ok": False,
            "fallback": True,
            "provider": "fallback",
            "status": "Fallback - Queued",
            "event_id": f"QUEUE-{booking_id}",
            "calendar_link": None,
            "friendly_message": (
                "Google Calendar is not configured yet, so we queued your callback internally "
                f"({booking_id}) for {scheduled_date} at {time_slot} {timezone} and a specialist will call {phone_masked}."
            ),
        }

    timeout_seconds = read_float_env("CALENDAR_TIMEOUT_SECONDS", 5.0, minimum=0.5, maximum=20.0)
    max_retries = read_int_env("CALENDAR_MAX_RETRIES", 2, minimum=0, maximum=4)
    start_iso, end_iso = _build_iso_window(scheduled_date, time_slot)
    order_ref = order_id or "General"

    event_payload = {
        "summary": f"SupportDesk Callback [{booking_id}] - {order_ref}",
        "description": (
            f"Customer ID: {customer_id}\n"
            f"Order ID: {order_ref}\n"
            f"Phone (masked): {phone_masked}\n"
            f"Topic: {topic}"
        ),
        "start": {"dateTime": start_iso, "timeZone": timezone or "UTC"},
        "end": {"dateTime": end_iso, "timeZone": timezone or "UTC"},
    }
    base = (api_base_url or GOOGLE_CALENDAR_BASE_URL).rstrip("/")
    url = f"{base}/calendars/{quote(calendar_id, safe='')}/events"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }

    def _send() -> dict:
        with httpx.Client(timeout=timeout_seconds) as client:
            resp = client.post(url, json=event_payload, headers=headers)
            resp.raise_for_status()
            return resp.json()

    ok, data, err_msg = execute_with_retry(
        _send,
        max_retries=max_retries,
        backoff_seconds=0.2,
        service_name="Google Calendar",
    )
    if not ok or not isinstance(data, dict):
        logger.warning(
            "Google Calendar unavailable for booking=%s (%s); falling back to internal queue",
            booking_id,
            err_msg,
        )
        return {
            "ok": False,
            "fallback": True,
            "provider": "fallback",
            "status": "Fallback - Queued",
            "event_id": f"QUEUE-{booking_id}",
            "calendar_link": None,
            "friendly_message": (
                "Google Calendar is temporarily unavailable, so we saved your callback in our internal queue "
                f"({booking_id}) for {scheduled_date} at {time_slot} {timezone} and a specialist will call {phone_masked}."
            ),
        }

    event_id = str(data.get("id") or f"GCAL-{booking_id}")
    html_link = data.get("htmlLink")
    logger.info(
        "Google Calendar event created: booking=%s event=%s slot=%s %s %s phone=%s",
        booking_id,
        event_id,
        scheduled_date,
        time_slot,
        timezone,
        phone_masked,
    )
    return {
        "ok": True,
        "fallback": False,
        "provider": "google_calendar",
        "status": "Scheduled",
        "event_id": event_id,
        "calendar_link": html_link,
        "friendly_message": (
            f"Your callback ({booking_id}) is booked on Google Calendar for {scheduled_date} at {time_slot} {timezone} "
            f"to {phone_masked}."
        ),
    }
