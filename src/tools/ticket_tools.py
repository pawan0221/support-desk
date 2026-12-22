"""
src/tools/ticket_tools.py
--------------------------------------------------------------------------------
CORE CONCEPT: Enterprise Escalation Database Persistence

When customer requests are out of scope or require human investigation,
the Ticket Agent creates an official support ticket record in PostgreSQL.
--------------------------------------------------------------------------------
"""

import sys
import random
import json
from datetime import datetime, timedelta
from langchain_core.tools import tool
from src.database import get_db, Order, SupportTicket, write_audit_log

SLA_HOURS_BY_PRIORITY = {
    "Urgent": 4,
    "High": 24,
    "Medium": 48,
    "Low": 72,
}

# In-memory storage cache for fallback / testing
SUPPORT_TICKETS = {}

def create_support_ticket_impl(
    summary: str,
    priority: str = "Medium",
    category: str = "General",
    order_id: str | None = None,
    image_url: str | None = None,
    customer_id: str | None = None,
    actor_username: str = "system",
    actor_role: str = "support",
) -> str:
    """Internal implementation of create_support_ticket with due date, ownership check, and audit log."""
    clean_order_id = order_id.strip().upper() if order_id else None
    norm_priority = priority if priority in SLA_HOURS_BY_PRIORITY else "Medium"
    sla_hours = SLA_HOURS_BY_PRIORITY.get(norm_priority, 48)
    now = datetime.utcnow()
    due_at = now + timedelta(hours=sla_hours)

    if clean_order_id and customer_id:
        with get_db() as session:
            order = session.query(Order).filter(Order.order_id == clean_order_id).first()
            if not order:
                return json.dumps({"error": f"Order '{clean_order_id}' was not found."})
            if order.customer_id != customer_id:
                return json.dumps({
                    "error": f"Access denied: order '{clean_order_id}' does not belong to your account."
                })

    ticket_id = f"TICK-{random.randint(1000, 9999)}"
    ticket_data = {
        "ticket_id": ticket_id,
        "summary": summary,
        "priority": norm_priority,
        "category": category,
        "order_id": clean_order_id,
        "image_url": image_url,
        "status": "Open - Queued for Human Review",
        "sla_hours": sla_hours,
        "due_at": due_at.isoformat(),
    }

    try:
        with get_db() as session:
            new_ticket = SupportTicket(
                ticket_id=ticket_id,
                customer_id=customer_id,
                summary=summary,
                priority=norm_priority,
                category=category,
                order_id=clean_order_id,
                image_url=image_url,
                status="Open - Queued for Human Review",
                sla_hours=sla_hours,
                due_at=due_at,
            )
            session.add(new_ticket)
            write_audit_log(
                session,
                actor_username=actor_username,
                actor_role=actor_role,
                customer_id=customer_id,
                action="create_support_ticket",
                target_type="ticket",
                target_id=ticket_id,
                details=f"Priority={norm_priority}, Category={category}, Order={clean_order_id or 'None'}",
            )
    except Exception as e:
        print(f"[DB Warning] Could not persist ticket to PostgreSQL: {e}", file=sys.stderr)

    SUPPORT_TICKETS[ticket_id] = ticket_data
    return json.dumps(ticket_data)


@tool
def create_support_ticket(
    summary: str,
    priority: str = "Medium",
    category: str = "General",
    order_id: str | None = None,
    image_url: str | None = None,
) -> str:
    """
    Creates an official customer support ticket in the internal ticketing database.
    Args:
        summary: A clear summary of the customer's problem or escalation reason.
        priority: 'Low', 'Medium', 'High', or 'Urgent'.
        category: Category of the ticket (e.g., 'Billing', 'Damaged Goods Photo Review', 'General Support').
        order_id: Optional order ID associated with the claim (e.g. 'ORD-101').
        image_url: Optional URL to uploaded photo evidence of the damaged product.
    Returns:
        JSON string with ticket_id, status, and SLA resolution window.
    """
    return create_support_ticket_impl(
        summary=summary,
        priority=priority,
        category=category,
        order_id=order_id,
        image_url=image_url,
    )


def lookup_ticket_impl(ticket_id: str, customer_id: str | None = None) -> str:
    """Internal implementation of lookup_ticket with server-enforced customer ownership."""
    clean_id = ticket_id.strip().upper()
    try:
        with get_db() as session:
            ticket = session.query(SupportTicket).filter(SupportTicket.ticket_id == clean_id).first()
            if ticket:
                if customer_id and ticket.customer_id and ticket.customer_id != customer_id:
                    return json.dumps({
                        "error": f"Access denied: ticket '{clean_id}' does not belong to your account."
                    })
                return json.dumps(ticket.to_dict())
    except Exception:
        pass

    if clean_id in SUPPORT_TICKETS:
        return json.dumps(SUPPORT_TICKETS[clean_id])

    return json.dumps({"error": f"Ticket '{ticket_id}' not found in database."})


@tool
def lookup_ticket(ticket_id: str) -> str:
    """
    Looks up status and details of an existing support ticket by its Ticket ID (e.g., 'TICK-1234').
    """
    return lookup_ticket_impl(ticket_id)
