"""
src/auth.py
--------------------------------------------------------------------------------
Role-based authentication ("support" and "manager") using HMAC-SHA256 signed
session cookies (HttpOnly, SameSite=Strict, 8-hour expiration) and
constant-time credential/signature checks via secrets.compare_digest.
--------------------------------------------------------------------------------
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from fastapi import Depends, HTTPException, Request, Response, status

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"

SESSION_COOKIE_NAME = "supportdesk_session"
SESSION_MAX_AGE_SECONDS = 8 * 60 * 60  # 8 hours

RoleType = Literal["support", "manager"]


@dataclass(frozen=True)
class SessionUser:
    username: str
    role: RoleType
    customer_id: str = "CUST-501"


def _read_env(key: str) -> str:
    """Read a setting from .env (with os.environ fallback)."""
    env_file = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    val = env_file.get(key)
    if val is None:
        val = os.getenv(key)
    return (val or "").strip()


def _get_session_secret() -> str:
    return _read_env("SESSION_SECRET")


def get_internal_mcp_secret() -> str:
    """Derive a server-only secret for internal API <-> MCP server trust."""
    secret = _get_session_secret()
    if not secret:
        return ""
    return hashlib.sha256(f"supportdesk-internal-mcp:{secret}".encode("utf-8")).hexdigest()


def get_customer_id_for_session(role: RoleType, username: str) -> str:
    """Resolve server-side customer_id bound to a login session."""
    configured = _read_env("SUPPORT_CUSTOMER_ID")
    if configured:
        return configured
    # Default Support session is bound to primary test customer CUST-501 (Alice Johnson).
    return "CUST-501"


def _get_role_credentials(role: RoleType) -> tuple[str, str]:
    if role == "manager":
        return _read_env("MANAGER_USERNAME"), _read_env("MANAGER_PASSWORD")
    return _read_env("SUPPORT_USERNAME"), _read_env("SUPPORT_PASSWORD")


def verify_role_credentials(role: RoleType, username: str, password: str) -> tuple[bool, str]:
    """
    Validate username and password for the chosen role against .env values.
    Denies login if any required env variable is missing.
    """
    if not _get_session_secret():
        return False, "Session secret is not configured on the server."

    expected_user, expected_pass = _get_role_credentials(role)
    if not expected_user or not expected_pass:
        return False, f"{role.capitalize()} login is not configured on the server."

    user_ok = secrets.compare_digest(
        (username or "").encode("utf-8"),
        expected_user.encode("utf-8"),
    )
    pass_ok = secrets.compare_digest(
        (password or "").encode("utf-8"),
        expected_pass.encode("utf-8"),
    )
    if not (user_ok and pass_ok):
        return False, f"Invalid {role} username or password."

    return True, ""


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_session_token(
    username: str,
    role: RoleType,
    customer_id: str | None = None,
) -> str:
    secret = _get_session_secret()
    if not secret:
        raise RuntimeError("SESSION_SECRET is not configured.")

    resolved_cid = (customer_id or get_customer_id_for_session(role, username)).strip() or "CUST-501"
    payload = {
        "u": username,
        "r": role,
        "cid": resolved_cid,
        "exp": int(time.time()) + SESSION_MAX_AGE_SECONDS,
    }
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}"


def verify_session_token(token: str | None) -> SessionUser | None:
    if not token or "." not in token:
        return None
    secret = _get_session_secret()
    if not secret:
        return None

    try:
        payload_b64, sig_b64 = token.split(".", 1)
        expected_sig = hmac.new(
            secret.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        expected_b64 = _b64url_encode(expected_sig)
        if not secrets.compare_digest(sig_b64, expected_b64):
            return None

        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        username = payload.get("u")
        role = payload.get("r")
        cid = str(payload.get("cid") or get_customer_id_for_session(role, str(username))).strip() or "CUST-501"
        exp = int(payload.get("exp", 0))
        if role not in ("support", "manager") or not username:
            return None
        if exp <= int(time.time()):
            return None
        return SessionUser(username=str(username), role=role, customer_id=cid)
    except Exception:
        return None


def set_session_cookie(
    response: Response,
    username: str,
    role: RoleType,
    customer_id: str | None = None,
) -> None:
    token = create_session_token(username, role, customer_id=customer_id)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="strict",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="strict",
    )


def get_optional_session(request: Request) -> SessionUser | None:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    return verify_session_token(token)


def require_authenticated(request: Request) -> SessionUser:
    """Require any valid logged-in session (Support or Manager)."""
    session = get_optional_session(request)
    if session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Access denied: authentication required. Please sign in at /login.",
        )
    return session


def require_manager(session: SessionUser = Depends(require_authenticated)) -> SessionUser:
    """Require a valid Manager session; deny Support users with 403 Access denied."""
    if session.role != "manager":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied: manager role required.",
        )
    return session
