"""
src/schemas/ticket.py
--------------------------------------------------------------------------------
Pydantic schemas for support ticket data representations.
--------------------------------------------------------------------------------
"""

from typing import Optional
from pydantic import BaseModel


class TicketResponse(BaseModel):
    ticket_id: str
    customer_id: Optional[str] = None
    order_id: Optional[str] = None
    image_url: Optional[str] = None
    summary: str
    priority: str
    category: str
    status: str
    sla_hours: int
    created_at: Optional[str] = None

