"""
src/tools/ticket_tools.py
--------------------------------------------------------------------------------
CORE CONCEPT: Enterprise Escalation Database Persistence

When customer requests are out of scope or require human investigation,
the Ticket Agent creates an official support ticket record in PostgreSQL.
--------------------------------------------------------------------------------
"""

import random
import json
from langchain_core.tools import tool
from src.database import get_db, SupportTicket

# In-memory storage cache for fallback / testing
SUPPORT_TICKETS = {}

@tool
def create_support_ticket(
    summary: str, 
    priority: str = "Medium", 
    category: str = "General", 
    order_id: str | None = None,
    image_url: str | None = None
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
    ticket_id = f"TICK-{random.randint(1000, 9999)}"
    sla_hours = 24 if priority in ["High", "Urgent"] else 48
    
    ticket_data = {
        "ticket_id": ticket_id,
        "summary": summary,
        "priority": priority,
        "category": category,
        "order_id": order_id,
        "image_url": image_url,
        "status": "Open - Queued for Human Review",
        "sla_hours": sla_hours
    }
    
    # 1. Attempt PostgreSQL persistence
    try:
        with get_db() as session:
            new_ticket = SupportTicket(
                ticket_id=ticket_id,
                summary=summary,
                priority=priority,
                category=category,
                order_id=order_id,
                image_url=image_url,
                status="Open - Queued for Human Review",
                sla_hours=sla_hours
            )
            session.add(new_ticket)
    except Exception as e:
        print(f"[DB Warning] Could not persist ticket to PostgreSQL: {e}")
        
    SUPPORT_TICKETS[ticket_id] = ticket_data
    return json.dumps(ticket_data)


@tool
def lookup_ticket(ticket_id: str) -> str:
    """
    Looks up status and details of an existing support ticket by its Ticket ID (e.g., 'TICK-1234').
    """
    clean_id = ticket_id.strip().upper()
    try:
        with get_db() as session:
            ticket = session.query(SupportTicket).filter(SupportTicket.ticket_id == clean_id).first()
            if ticket:
                return json.dumps(ticket.to_dict())
    except Exception:
        pass
        
    if clean_id in SUPPORT_TICKETS:
        return json.dumps(SUPPORT_TICKETS[clean_id])
        
    return json.dumps({"error": f"Ticket '{ticket_id}' not found in database."})
