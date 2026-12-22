"""
src/routers/handoff.py
--------------------------------------------------------------------------------
Human Handoff queue endpoints for the Support workspace.
--------------------------------------------------------------------------------
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status

from src.auth import SessionUser, require_authenticated
from src.database import (
    CallbackBooking,
    CustomerNotification,
    HandoffRequest,
    SmsNotification,
    get_db,
    write_audit_log,
)

router = APIRouter(prefix="/api/handoffs", tags=["Handoffs"])
callbacks_router = APIRouter(prefix="/api/callbacks", tags=["Callbacks"])
sms_router = APIRouter(prefix="/api/sms-updates", tags=["SMS Updates"])
notifications_router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


def _serialize_handoff(row: HandoffRequest) -> dict:
    return {
        "handoff_id": row.handoff_id,
        "thread_id": row.thread_id,
        "customer_id": row.customer_id,
        "summary": row.summary,
        "status": row.status,
        "assigned_to": row.assigned_to,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


@router.get("")
def list_handoffs(_user: SessionUser = Depends(require_authenticated)):
    """List human handoff requests, newest first."""
    with get_db() as session:
        rows = session.query(HandoffRequest).order_by(HandoffRequest.id.desc()).limit(50).all()
        return {
            "count": len(rows),
            "handoffs": [_serialize_handoff(r) for r in rows],
        }


@router.post("/{handoff_id}/join")
def join_handoff(handoff_id: str, user: SessionUser = Depends(require_authenticated)):
    """Mark a human handoff request as joined by the active support specialist."""
    clean_id = (handoff_id or "").strip().upper()
    with get_db() as session:
        row = session.query(HandoffRequest).filter(HandoffRequest.handoff_id == clean_id).first()
        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Handoff request '{clean_id}' was not found.",
            )
        row.status = "Joined"
        row.assigned_to = user.username
        row.updated_at = datetime.utcnow()
        write_audit_log(
            session,
            actor_username=user.username,
            actor_role=user.role,
            customer_id=row.customer_id,
            action="join_handoff",
            target_type="handoff",
            target_id=clean_id,
            details=f"Support user '{user.username}' joined handoff {clean_id}",
        )
        return {"status": "ok", "handoff": _serialize_handoff(row)}


@router.post("/{handoff_id}/resolve")
def resolve_handoff(handoff_id: str, user: SessionUser = Depends(require_authenticated)):
    """Mark a human handoff request as resolved."""
    clean_id = (handoff_id or "").strip().upper()
    with get_db() as session:
        row = session.query(HandoffRequest).filter(HandoffRequest.handoff_id == clean_id).first()
        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Handoff request '{clean_id}' was not found.",
            )
        row.status = "Resolved"
        if not row.assigned_to:
            row.assigned_to = user.username
        row.updated_at = datetime.utcnow()
        write_audit_log(
            session,
            actor_username=user.username,
            actor_role=user.role,
            customer_id=row.customer_id,
            action="resolve_handoff",
            target_type="handoff",
            target_id=clean_id,
            details=f"Handoff {clean_id} resolved by '{user.username}'",
        )
        return {"status": "ok", "handoff": _serialize_handoff(row)}


@callbacks_router.get("")
def list_callbacks(user: SessionUser = Depends(require_authenticated)):
    """List scheduled callbacks (masked phone only), scoped to the session customer unless manager."""
    with get_db() as session:
        query = session.query(CallbackBooking)
        if user.role != "manager":
            query = query.filter(CallbackBooking.customer_id == user.customer_id)
        rows = query.order_by(CallbackBooking.id.desc()).limit(50).all()
        return {
            "count": len(rows),
            "callbacks": [r.to_dict() for r in rows],
        }


@sms_router.get("")
def list_sms_updates(user: SessionUser = Depends(require_authenticated)):
    """List SMS order updates (masked phone only), scoped to session customer unless manager."""
    with get_db() as session:
        query = session.query(SmsNotification)
        if user.role != "manager":
            query = query.filter(SmsNotification.customer_id == user.customer_id)
        rows = query.order_by(SmsNotification.id.desc()).limit(50).all()
        return {
            "count": len(rows),
            "sms_updates": [r.to_dict() for r in rows],
        }


@notifications_router.get("")
def list_notifications(user: SessionUser = Depends(require_authenticated)):
    """List back-in-stock and customer notifications scoped strictly to the session customer."""
    with get_db() as session:
        rows = (
            session.query(CustomerNotification)
            .filter(CustomerNotification.customer_id == user.customer_id)
            .order_by(CustomerNotification.id.desc())
            .limit(30)
            .all()
        )
        return {
            "unread_count": sum(1 for r in rows if not r.is_read),
            "notifications": [r.to_dict() for r in rows],
        }


@notifications_router.post("/{notification_id}/read")
def mark_notification_read(
    notification_id: str,
    user: SessionUser = Depends(require_authenticated),
):
    """Mark one of the logged-in customer's notifications as read."""
    clean_id = (notification_id or "").strip().upper()
    with get_db() as session:
        row = (
            session.query(CustomerNotification)
            .filter(CustomerNotification.notification_id == clean_id)
            .first()
        )
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found.")
        if row.customer_id != user.customer_id:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied.")
        row.is_read = 1
        return {"status": "ok", "notification": row.to_dict()}
