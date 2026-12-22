"""
src/routers/auth.py
--------------------------------------------------------------------------------
Authentication endpoints for Support & Manager role login, logout, and session info.
--------------------------------------------------------------------------------
"""

from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field

from src.auth import (
    SessionUser,
    clear_session_cookie,
    require_authenticated,
    set_session_cookie,
    verify_role_credentials,
)

router = APIRouter(prefix="/api/auth", tags=["Auth"])


class LoginRequest(BaseModel):
    role: Literal["support", "manager"]
    username: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)


@router.post("/login")
def login(request: LoginRequest, response: Response):
    """Verify credentials for Support or Manager and issue a signed 8-hour session cookie."""
    ok, error_msg = verify_role_credentials(request.role, request.username, request.password)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=error_msg or "Invalid username or password.",
        )

    clean_user = request.username.strip()
    set_session_cookie(response, clean_user, request.role)
    return {
        "status": "ok",
        "username": clean_user,
        "role": request.role,
        "redirect": "/manager" if request.role == "manager" else "/support",
    }


@router.post("/logout")
def logout(response: Response):
    """Clear the signed session cookie."""
    clear_session_cookie(response)
    return {"status": "ok", "redirect": "/login"}


@router.get("/me")
def current_user(user: SessionUser = Depends(require_authenticated)):
    """Return the currently authenticated user's username, role, and session customer_id."""
    return {"username": user.username, "role": user.role, "customer_id": user.customer_id}
