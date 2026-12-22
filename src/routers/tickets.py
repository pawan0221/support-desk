"""
src/routers/tickets.py
--------------------------------------------------------------------------------
Support tickets data and manager resolution router.
--------------------------------------------------------------------------------
"""

import uuid
from typing import Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from src.auth import require_manager

from src.database import get_db, SupportTicket, RefundRecord, Order
from src.schemas.ticket import TicketResponse
from src.services.data_service import data_service
from src.tools.ticket_tools import SUPPORT_TICKETS

router = APIRouter(prefix="/api/tickets", tags=["Tickets"])


class ResolveTicketRequest(BaseModel):
    action: Literal["approve", "reject"]
    feedback: Optional[str] = Field(default="", description="Manager notes or resolution details")


@router.get("", response_model=list[TicketResponse])
def get_tickets(_manager: str = Depends(require_manager)):
    """Lists all support tickets from database (manager-only)."""
    return data_service.get_tickets()


@router.post("/{ticket_id}/resolve", response_model=TicketResponse)
def resolve_ticket(ticket_id: str, request: ResolveTicketRequest, _manager: str = Depends(require_manager)):
    """
    Manager endpoint to review and resolve an inspection/escalation ticket.
    If approved, records refund authorization and marks ticket resolved.
    """
    clean_id = ticket_id.strip().upper()
    feedback_text = request.feedback or ("Approved per manager inspection" if request.action == "approve" else "Rejected per policy")
    resolved_status = "Resolved - Refund Approved" if request.action == "approve" else f"Resolved - Claim Rejected: {feedback_text}"

    # 1. Update PostgreSQL
    try:
        with get_db() as session:
            ticket = session.query(SupportTicket).filter(SupportTicket.ticket_id == clean_id).first()
            if not ticket:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Ticket '{clean_id}' not found in database."
                )

            if (ticket.status or "").strip().lower().startswith("resolved"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Ticket '{clean_id}' has already been decided ({ticket.status})."
                )

            ticket.status = resolved_status
            
            # Record refund if approved
            if request.action == "approve" and ticket.order_id:
                order = session.query(Order).filter(Order.order_id == ticket.order_id).first()
                refund_amt = order.total_amount if order else 0.0
                rec = RefundRecord(
                    refund_id=f"REF-{uuid.uuid4().hex[:6].upper()}",
                    order_id=ticket.order_id,
                    amount=refund_amt,
                    reason=f"Approved ticket {clean_id}: {ticket.summary}",
                    status="approved",
                    manager_decision="approved",
                    manager_feedback=feedback_text
                )
                session.add(rec)

            return TicketResponse(**ticket.to_dict())
    except HTTPException:
        raise
    except Exception as e:
        # Fallback in-memory update
        if clean_id in SUPPORT_TICKETS:
            existing_status = str(SUPPORT_TICKETS[clean_id].get("status", "")).strip().lower()
            if existing_status.startswith("resolved"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Ticket '{clean_id}' has already been decided ({SUPPORT_TICKETS[clean_id].get('status')})."
                )
            SUPPORT_TICKETS[clean_id]["status"] = resolved_status
            return TicketResponse(**SUPPORT_TICKETS[clean_id])
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Database error resolving ticket: {str(e)}"
        )
