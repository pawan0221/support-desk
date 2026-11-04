"""
src/schemas/order.py
--------------------------------------------------------------------------------
Pydantic schemas for order data representations.
--------------------------------------------------------------------------------
"""

from typing import Optional
from pydantic import BaseModel


class OrderResponse(BaseModel):
    order_id: str
    customer_id: str
    status: str
    items: list[str]
    total_amount: float
    delivery_date: str
    tracking_number: str
    carrier: str

