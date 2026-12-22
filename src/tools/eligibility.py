"""
src/tools/eligibility.py
--------------------------------------------------------------------------------
Single source of truth for order eligibility and warranty rules.

Every rule and date calculation lives here in Python (never in the AI):
  - can_return:          Delivered, within 30 days, no existing return, no active refund
  - can_cancel:          Status is 'Processing' (not shipped yet)
  - can_change_address:  Status is 'Processing' (not shipped yet)
  - warranty coverage:   delivery date + product warranty months

Used by check_order_eligibility, cancel_order, update_shipping_address,
start_return, and get_return_label so every tool applies identical rules.
--------------------------------------------------------------------------------
"""

from __future__ import annotations

import calendar
from datetime import date, datetime
from typing import Optional

from src.database import Order, RefundRecord, ReturnRequest

RETURN_WINDOW_DAYS = 30

# Warranty period in months per product (0 = consumable / no warranty).
PRODUCT_WARRANTY_MONTHS: dict[str, int] = {
    "Ergonomic Mechanical Keyboard": 24,
    "USB-C Braided Cable": 6,
    "Noise Cancelling Wireless Headphones": 12,
    "Microfiber Cleaning Cloth (3-pack)": 0,
    "Smart Desk Lamp": 12,
    "Surge Protector Strip": 24,
    "Wireless Presenter Remote": 12,
    "AA Batteries (4-pack)": 0,
    "4K USB-C Webcam": 12,
    "Aluminum Laptop Stand": 12,
    "Wireless Bluetooth Mouse": 12,
    "Portable SSD 1TB": 36,
    "Mechanical Keycap Set": 6,
    "Gaming Headset Stand": 12,
    "USB-C Hub 7-in-1": 12,
    "HDMI Cable 2m": 6,
    "Laptop Sleeve 14in": 6,
}
DEFAULT_WARRANTY_MONTHS = 12


def parse_order_date(value: Optional[str]) -> Optional[date]:
    """Parse the leading YYYY-MM-DD from an order date string, or None if not a real date."""
    try:
        return datetime.strptime((value or "").strip()[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def add_months(start: date, months: int) -> date:
    """Add calendar months to a date, clamping to the last valid day of the target month."""
    month_index = start.month - 1 + months
    year = start.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def order_items(order: Order) -> list[str]:
    return [str(i) for i in (order.to_dict().get("items") or [])]


def evaluate_order_eligibility(session, order: Order, today: Optional[date] = None) -> dict:
    """
    Evaluate whether an order can be returned, cancelled, or have its address changed.
    Returns booleans plus human-readable reasons. Pure Python rules, no AI involved.
    """
    today = today or datetime.utcnow().date()
    status = (order.status or "").strip()
    status_lower = status.lower()
    oid = order.order_id

    # --- Cancel & address change rules ---
    if status_lower == "cancelled":
        can_cancel = False
        cancel_reason = f"Order {oid} is already cancelled."
        can_change_address = False
        address_reason = f"Order {oid} is cancelled, so its shipping address cannot be changed."
    elif status_lower == "processing":
        can_cancel = True
        cancel_reason = f"Order {oid} has not shipped yet ('Processing'), so it can be cancelled."
        can_change_address = True
        address_reason = f"Order {oid} has not shipped yet ('Processing'), so its address can be changed."
    else:
        can_cancel = False
        cancel_reason = (
            f"Order {oid} cannot be cancelled because its status is '{status}' "
            "(only orders with status 'Processing' before shipment can be cancelled)."
        )
        can_change_address = False
        address_reason = (
            f"Shipping address for {oid} cannot be changed because its status is "
            f"'{status}' (only unshipped 'Processing' orders can be updated)."
        )

    # --- Return rules ---
    existing_return = session.query(ReturnRequest).filter(ReturnRequest.order_id == oid).first()
    existing_refund = (
        session.query(RefundRecord)
        .filter(RefundRecord.order_id == oid)
        .order_by(RefundRecord.id.desc())
        .first()
    )
    delivery_dt = parse_order_date(order.delivery_date) if status_lower == "delivered" else None
    days_since_delivery = (today - delivery_dt).days if delivery_dt else None

    can_return = False
    if status_lower != "delivered":
        return_reason = (
            f"Order {oid} cannot be returned because its status is '{status}' "
            "(only Delivered orders can be returned)."
        )
    elif existing_return:
        return_reason = (
            f"A return request ({existing_return.return_code}) already exists for order {oid}."
        )
    elif existing_refund and (existing_refund.status or "").lower() != "rejected":
        return_reason = (
            f"Order {oid} already has an active or completed refund "
            f"({existing_refund.refund_id}: {existing_refund.status}) and cannot be returned."
        )
    elif delivery_dt is None:
        return_reason = f"Unable to verify delivery date '{order.delivery_date}' for return eligibility."
    elif days_since_delivery > RETURN_WINDOW_DAYS:
        return_reason = (
            f"Return window expired: order {oid} was delivered on {order.delivery_date} "
            f"({days_since_delivery} days ago, limit is {RETURN_WINDOW_DAYS} days)."
        )
    else:
        can_return = True
        days_left = RETURN_WINDOW_DAYS - days_since_delivery
        return_reason = (
            f"Order {oid} was delivered {days_since_delivery} days ago and can be returned "
            f"for {days_left} more day(s)."
        )

    return {
        "order_id": oid,
        "status": status,
        "delivery_date": order.delivery_date,
        "days_since_delivery": days_since_delivery,
        "return_window_days": RETURN_WINDOW_DAYS,
        "can_return": can_return,
        "return_reason": return_reason,
        "can_cancel": can_cancel,
        "cancel_reason": cancel_reason,
        "can_change_address": can_change_address,
        "change_address_reason": address_reason,
        "existing_return_code": existing_return.return_code if existing_return else None,
        "existing_return_stage": (existing_return.stage if existing_return else None),
        "existing_refund_id": existing_refund.refund_id if existing_refund else None,
    }


def evaluate_item_warranty(order: Order, item_name: str, today: Optional[date] = None) -> dict:
    """Compute warranty coverage for a single item based on delivery date and warranty months."""
    today = today or datetime.utcnow().date()
    months = PRODUCT_WARRANTY_MONTHS.get(item_name, DEFAULT_WARRANTY_MONTHS)
    status_lower = (order.status or "").strip().lower()
    base = {"item": item_name, "warranty_months": months}

    if status_lower == "cancelled":
        return {**base, "covered": False, "warranty_end": None,
                "reason": "Order was cancelled, so no warranty applies."}
    if months == 0:
        return {**base, "covered": False, "warranty_end": None,
                "reason": f"'{item_name}' is a consumable item with no warranty."}

    start = parse_order_date(order.delivery_date) if status_lower == "delivered" else None
    if start is None:
        return {**base, "covered": False, "warranty_end": None, "warranty_start": None,
                "reason": "Warranty has not started yet; it begins on the delivery date."}

    end = add_months(start, months)
    covered = today <= end
    days_left = (end - today).days
    reason = (
        f"Covered until {end.isoformat()} ({days_left} day(s) remaining)."
        if covered
        else f"Warranty expired on {end.isoformat()} ({-days_left} day(s) ago)."
    )
    return {
        **base,
        "covered": covered,
        "warranty_start": start.isoformat(),
        "warranty_end": end.isoformat(),
        "days_remaining": max(days_left, 0),
        "reason": reason,
    }
