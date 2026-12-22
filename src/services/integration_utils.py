"""
src/services/integration_utils.py
--------------------------------------------------------------------------------
Shared utilities for external service integrations (Calendar, SMS, Address,
Photo Analysis):
  - Safe .env configuration reading (defaulting to 'mock' mode)
  - Privacy masking for phone numbers, addresses, and error secrets
  - Thread-safe per-customer sliding-window rate limiter
  - Retry helper with timeout/error isolation so chat never crashes
--------------------------------------------------------------------------------
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Callable, TypeVar

from dotenv import dotenv_values

T = TypeVar("T")

ENV_PATH = Path(__file__).resolve().parent.parent.parent / ".env"

_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+")
_KEY_VAL_RE = re.compile(r"(?i)(api[_-]?key|token|secret|password|authorization)=([^&\s]+)")
_PHONE_RUN_RE = re.compile(r"\+?\d[\d\s\-()]{6,}\d")

_rate_lock = threading.Lock()
_rate_buckets: dict[tuple[str, str], deque[float]] = defaultdict(deque)


def read_integration_env(key: str, default: str = "") -> str:
    """Read a config value from .env (falling back to os.environ) without logging it."""
    env_file = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    val = env_file.get(key)
    if val is None:
        val = os.getenv(key)
    text = (val or "").strip()
    return text if text else default


def get_service_mode(env_var: str, default: str = "mock") -> str:
    """Return normalized integration mode ('mock' by default when unset)."""
    return read_integration_env(env_var, default).lower() or default


def read_int_env(key: str, default: int, *, minimum: int = 0, maximum: int = 10) -> int:
    raw = read_integration_env(key, str(default))
    try:
        parsed = int(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, parsed))


def read_float_env(key: str, default: float, *, minimum: float = 0.5, maximum: float = 30.0) -> float:
    raw = read_integration_env(key, str(default))
    try:
        parsed = float(raw)
    except ValueError:
        return default
    return max(minimum, min(maximum, parsed))


def extract_phone_digits(phone: str) -> str:
    """Strip formatting characters and return digits only."""
    return re.sub(r"\D", "", phone or "")


def mask_phone(phone: str) -> str:
    """Mask a phone number so logs/DB only ever retain the last 4 digits."""
    digits = extract_phone_digits(phone)
    if len(digits) < 4:
        return "***"
    return f"***-***-{digits[-4:]}"


def mask_address(address: str) -> str:
    """Redact the street line of a postal address before logging."""
    clean = (address or "").strip()
    if not clean:
        return ""
    parts = [p.strip() for p in clean.split(",") if p.strip()]
    if len(parts) >= 2:
        return f"***, {', '.join(parts[1:])}"
    return "***"


def redact_secrets(text: str) -> str:
    """Redact bearer tokens, credentials, and long phone numbers from error text."""
    sanitized = str(text or "")
    sanitized = _BEARER_RE.sub(r"\1[REDACTED]", sanitized)
    sanitized = _KEY_VAL_RE.sub(r"\1=[REDACTED]", sanitized)
    sanitized = _PHONE_RUN_RE.sub(lambda m: mask_phone(m.group(0)), sanitized)
    return sanitized


def check_rate_limit(
    customer_id: str,
    action: str,
    *,
    max_calls: int = 5,
    window_seconds: int = 3600,
) -> tuple[bool, int]:
    """
    Thread-safe per-(customer_id, action) sliding-window rate limiter.
    Returns (allowed, retry_after_seconds).
    """
    now = time.monotonic()
    bucket_key = ((customer_id or "anonymous").strip().upper(), action.strip().lower())
    with _rate_lock:
        dq = _rate_buckets[bucket_key]
        cutoff = now - window_seconds
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= max_calls:
            retry_after = max(1, int(window_seconds - (now - dq[0])))
            return False, retry_after
        dq.append(now)
        return True, 0


def reset_rate_limits() -> None:
    """Clear in-memory rate-limit counters (used by automated tests)."""
    with _rate_lock:
        _rate_buckets.clear()


def execute_with_retry(
    fn: Callable[[], T],
    *,
    max_retries: int = 2,
    backoff_seconds: float = 0.25,
    service_name: str = "service",
) -> tuple[bool, T | None, str | None]:
    """
    Execute an external service callable with bounded retries and safe error redaction.
    Never lets raw network/timeout exceptions crash the chat workflow.
    """
    attempts = max(1, int(max_retries) + 1)
    last_err: str | None = None
    for attempt in range(attempts):
        try:
            return True, fn(), None
        except Exception as exc:
            last_err = redact_secrets(f"{service_name} error: {type(exc).__name__}: {exc}")
            if attempt < attempts - 1 and backoff_seconds > 0:
                time.sleep(backoff_seconds * (attempt + 1))
    return False, None, last_err
