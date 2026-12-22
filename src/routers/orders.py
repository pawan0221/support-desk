"""
src/routers/orders.py
--------------------------------------------------------------------------------
Orders data router.
--------------------------------------------------------------------------------
"""

from fastapi import APIRouter, Depends
from src.auth import SessionUser, require_authenticated
from src.schemas.order import OrderResponse
from src.services.data_service import data_service

router = APIRouter(prefix="/api/orders", tags=["Orders"])


@router.get("", response_model=list[OrderResponse])
def get_orders(_user: SessionUser = Depends(require_authenticated)):
    """Lists orders from database (authenticated users only)."""
    return data_service.get_orders()

