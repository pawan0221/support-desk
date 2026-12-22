"""
src/routers/manager.py
--------------------------------------------------------------------------------
Manager dashboard API endpoints (protected by signed Manager session cookie).
--------------------------------------------------------------------------------
"""

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from src.auth import SessionUser, require_manager
from src.agents.manager_copilot import run_manager_copilot
from src.database import RefundRecord, get_db
from src.services.agent_service import agent_service
from src.services.data_service import data_service
from src.services.report_service import (
    MAX_EXPORT_ROWS,
    PREVIEW_ROW_LIMIT,
    build_report_filename,
    generate_report_data,
    render_csv_bytes,
    render_pdf_bytes,
    validate_report_filters,
)

router = APIRouter(prefix="/api/manager", tags=["Manager"])


def _compute_manager_counts(
    paused_count: int,
    open_damaged_count: int,
    all_tickets: list,
) -> dict[str, int]:
    """Compute summary counts for pending, approved, and rejected requests."""
    approved_count = 0
    rejected_count = 0
    try:
        with get_db() as session:
            refunds = session.query(RefundRecord).all()
            for r in refunds:
                st = (r.status or "").strip().lower()
                if st in ("approved", "auto_approved"):
                    approved_count += 1
                elif st == "rejected":
                    rejected_count += 1
    except Exception:
        pass

    for t in all_tickets:
        st = (t.status or "").strip().lower()
        if st.startswith("resolved") and "rejected" in st:
            rejected_count += 1

    return {
        "pending": paused_count + open_damaged_count,
        "approved": approved_count,
        "rejected": rejected_count,
    }


@router.get("/pending")
def get_pending_requests(_manager: SessionUser = Depends(require_manager)):
    """
    Lists pending manager items plus summary counts:
      1. Chat refunds paused for approval (from LangGraph state)
      2. Open damaged-item support tickets
    """
    paused_refunds = agent_service.get_pending_refunds()
    all_tickets = data_service.get_tickets()
    orders_by_id = {o.order_id: o for o in data_service.get_orders()}

    damaged_tickets = []
    for ticket in all_tickets:
        status_lower = (ticket.status or "").strip().lower()
        if status_lower.startswith("resolved"):
            continue
        is_damaged_ticket = (
            "damaged" in (ticket.category or "").lower()
            or "damaged" in (ticket.summary or "").lower()
            or "missing item" in (ticket.category or "").lower()
            or bool(ticket.image_url)
        )
        if not is_damaged_ticket:
            continue

        order = orders_by_id.get(ticket.order_id) if ticket.order_id else None
        damaged_tickets.append({
            "ticket_id": ticket.ticket_id,
            "order_id": ticket.order_id,
            "amount": order.total_amount if order else None,
            "reason": ticket.summary,
            "category": ticket.category,
            "priority": ticket.priority,
            "status": ticket.status,
            "image_url": ticket.image_url,
            "created_at": ticket.created_at,
        })

    counts = _compute_manager_counts(len(paused_refunds), len(damaged_tickets), all_tickets)
    return {
        "paused_refunds": paused_refunds,
        "damaged_tickets": damaged_tickets,
        "counts": counts,
    }


@router.get("/history")
def get_manager_history(_manager: SessionUser = Depends(require_manager)):
    """
    Lists decided refund records and resolved support tickets for the Manager History view.
    """
    paused_refunds = agent_service.get_pending_refunds()
    all_tickets = data_service.get_tickets()
    orders_by_id = {o.order_id: o for o in data_service.get_orders()}

    open_damaged_count = sum(
        1
        for t in all_tickets
        if not (t.status or "").strip().lower().startswith("resolved")
        and (
            "damaged" in (t.category or "").lower()
            or "damaged" in (t.summary or "").lower()
            or "missing item" in (t.category or "").lower()
            or bool(t.image_url)
        )
    )

    refund_history = []
    try:
        with get_db() as session:
            records = session.query(RefundRecord).order_by(RefundRecord.id.desc()).all()
            for rec in records:
                refund_history.append({
                    "refund_id": rec.refund_id,
                    "order_id": rec.order_id,
                    "amount": rec.amount,
                    "reason": rec.reason,
                    "status": rec.status,
                    "manager_decision": rec.manager_decision,
                    "manager_feedback": rec.manager_feedback,
                    "created_at": rec.created_at.isoformat() if rec.created_at else None,
                })
    except Exception:
        pass

    resolved_tickets = []
    for ticket in reversed(all_tickets):
        if not (ticket.status or "").strip().lower().startswith("resolved"):
            continue
        order = orders_by_id.get(ticket.order_id) if ticket.order_id else None
        resolved_tickets.append({
            "ticket_id": ticket.ticket_id,
            "order_id": ticket.order_id,
            "amount": order.total_amount if order else None,
            "reason": ticket.summary,
            "category": ticket.category,
            "priority": ticket.priority,
            "status": ticket.status,
            "image_url": ticket.image_url,
            "created_at": ticket.created_at,
        })

    counts = _compute_manager_counts(len(paused_refunds), open_damaged_count, all_tickets)
    return {
        "counts": counts,
        "refunds": refund_history,
        "resolved_tickets": resolved_tickets,
    }


@router.get("/reports/{report_type}")
def get_manager_report(
    report_type: str,
    from_date: Optional[str] = Query(default=None, alias="from"),
    to_date: Optional[str] = Query(default=None, alias="to"),
    status_filter: Optional[str] = Query(default=None, alias="status"),
    priority: Optional[str] = Query(default=None),
    fmt: str = Query(default="json", alias="format"),
    _manager: SessionUser = Depends(require_manager),
):
    """
    Generate Refunds or Tickets report in JSON (first 20 rows preview),
    Excel-safe UTF-8 BOM CSV, or paginated ReportLab PDF. Manager-only.
    """
    try:
        filters = validate_report_filters(
            report_type=report_type,
            from_date=from_date,
            to_date=to_date,
            status=status_filter,
            priority=priority,
            fmt=fmt,
        )
    except ValueError as ve:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(ve),
        )

    report_data = generate_report_data(filters)

    if filters.fmt == "json":
        preview_rows = report_data["rows"][:PREVIEW_ROW_LIMIT]
        return {
            "report_type": filters.report_type,
            "title": report_data["title"],
            "columns": report_data["columns"],
            "rows": preview_rows,
            "preview_count": len(preview_rows),
            "total_count": report_data["total_count"],
            "truncated": report_data["truncated"],
            "max_rows": MAX_EXPORT_ROWS,
            "summary": report_data["summary"],
            "filters": {
                "from": filters.from_date,
                "to": filters.to_date,
                "status": filters.status,
                "priority": filters.priority,
            },
        }

    filename = build_report_filename(filters.report_type, filters.fmt)
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Report-Truncated": "true" if report_data["truncated"] else "false",
        "X-Report-Total-Count": str(report_data["total_count"]),
    }

    if filters.fmt == "csv":
        content = render_csv_bytes(report_data)
        return Response(
            content=content,
            media_type="text/csv; charset=utf-8",
            headers=headers,
        )

    pdf_bytes = render_pdf_bytes(report_data, filters)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers=headers,
    )


class CopilotHistoryItem(BaseModel):
    role: str
    content: str


class CopilotRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    history: list[CopilotHistoryItem] = Field(default_factory=list)


@router.post("/copilot")
def manager_copilot_chat(
    request: CopilotRequest,
    manager: SessionUser = Depends(require_manager),
):
    """Manager-only read-only Copilot powered by the dedicated Manager MCP server."""
    paused_refunds = agent_service.get_pending_refunds()
    try:
        return run_manager_copilot(
            message=request.message.strip(),
            actor_username=manager.username,
            actor_role=manager.role,
            paused_refunds=paused_refunds,
            history=[item.model_dump() for item in request.history],
        )
    except PermissionError as pe:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(pe))
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Manager Copilot error: {exc}",
        )
