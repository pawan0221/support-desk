"""
src/routers/orders.py
--------------------------------------------------------------------------------
Orders data router.
--------------------------------------------------------------------------------
"""

from fastapi import APIRouter
from src.schemas.order import OrderResponse
from src.services.data_service import data_service

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.get("", response_model=list[OrderResponse])
def get_orders():
    """Lists orders from PostgreSQL database."""
    return data_service.get_orders()

