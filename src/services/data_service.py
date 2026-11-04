"""
src/services/data_service.py
--------------------------------------------------------------------------------
Data access service for querying PostgreSQL models with fallback mechanisms.
--------------------------------------------------------------------------------
"""

from src.database import get_db, Order, SupportTicket
from src.tools.order_tools import FALLBACK_ORDERS
from src.tools.ticket_tools import SUPPORT_TICKETS
from src.schemas.order import OrderResponse
from src.schemas.ticket import TicketResponse


class DataService:
    @staticmethod
    def get_orders() -> list[OrderResponse]:
        try:
            with get_db() as session:
                orders = session.query(Order).all()
                return [OrderResponse(**o.to_dict()) for o in orders]
        except Exception:
            return [OrderResponse(**v) for v in FALLBACK_ORDERS.values()]

    @staticmethod
    def get_tickets() -> list[TicketResponse]:
        try:
            with get_db() as session:
                tickets = session.query(SupportTicket).all()
                return [TicketResponse(**t.to_dict()) for t in tickets]
        except Exception:
            return [TicketResponse(**v) for v in SUPPORT_TICKETS.values()]


data_service = DataService()
