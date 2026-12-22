"""
src/tools/customer_tools.py
--------------------------------------------------------------------------------
Phase 1 Customer MCP Tool implementations with:
  - Server-side customer_id ownership enforcement (never an AI parameter)
  - Field and business-rule validation in Python (not by the AI)
  - Explicit confirmation gates for every data-changing action
  - Database audit logging (who, what, when)
  - Owner-only PDF invoice generation via ReportLab
--------------------------------------------------------------------------------
"""

from __future__ import annotations

import io
import json
import random
import re
from datetime import datetime, timedelta
from typing import Optional

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from src.database import (
    CallbackBooking,
    CouponRecord,
    Customer,
    HandoffRequest,
    Order,
    RefundRecord,
    ReturnRequest,
    SmsNotification,
    SupportTicket,
    get_db,
    write_audit_log,
)
from src.services.calendar_service import create_calendar_callback_event
from src.services.sms_service import send_sms_message
from src.services.integration_utils import (
    check_rate_limit,
    extract_phone_digits,
    mask_phone,
)
from src.tools.eligibility import (
    evaluate_item_warranty,
    evaluate_order_eligibility,
    order_items,
)

MAX_AUTO_GOODWILL_COUPON = 20.00
MAX_REQUESTABLE_GOODWILL_COUPON = 150.00
RETURN_WINDOW_DAYS = 30

_POSTAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 \-]{1,10}[A-Za-z0-9]$")
_COMPLAINT_OR_DELAY_KEYWORDS = (
    "delay",
    "late",
    "slow",
    "overdue",
    "damaged",
    "damage",
    "broken",
    "defect",
    "defective",
    "missing",
    "wrong",
    "issue",
    "problem",
    "complaint",
    "unhappy",
    "inconvenience",
    "lost",
    "stuck",
    "wait",
)


def _get_owned_order(session, order_id: str, customer_id: str) -> tuple[Optional[Order], Optional[dict]]:
    clean_id = (order_id or "").strip().upper()
    if not clean_id:
        return None, {"error": "Order ID is required."}

    order = session.query(Order).filter(Order.order_id == clean_id).first()
    if not order:
        return None, {"error": f"Order '{clean_id}' was not found."}

    if not customer_id or order.customer_id != customer_id:
        return None, {
            "error": f"Access denied: order '{clean_id}' does not belong to your account."
        }
    return order, None


def _generate_unique_order_id(session) -> str:
    for _ in range(30):
        candidate = f"ORD-{random.randint(200, 9999)}"
        exists = session.query(Order.id).filter(Order.order_id == candidate).first()
        if not exists:
            return candidate
    return f"ORD-{int(datetime.utcnow().timestamp()) % 100000}"


def update_shipping_address_impl(
    order_id: str,
    street: str,
    city: str,
    state: str,
    postal_code: str,
    country: str = "USA",
    confirmed: bool = False,
    *,
    customer_id: str,
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """Update the shipping address of an unshipped ('Processing') order after confirmation."""
    clean_street = (street or "").strip()
    clean_city = (city or "").strip()
    clean_state = (state or "").strip()
    clean_postal = (postal_code or "").strip()
    clean_country = (country or "USA").strip()

    errors: list[str] = []
    if len(clean_street) < 4 or not any(ch.isalpha() for ch in clean_street):
        errors.append("street must be a valid street address (at least 4 characters)")
    if len(clean_city) < 2:
        errors.append("city is required (at least 2 characters)")
    if len(clean_state) < 2:
        errors.append("state/region is required (at least 2 characters)")
    if not _POSTAL_RE.match(clean_postal):
        errors.append("postal_code must be 3-12 alphanumeric characters")
    if len(clean_country) < 2:
        errors.append("country is required")

    if errors:
        return json.dumps({
            "updated": False,
            "error": "Invalid shipping address fields: " + "; ".join(errors),
        })

    formatted_address = f"{clean_street}, {clean_city}, {clean_state} {clean_postal}, {clean_country}"

    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps({"updated": False, **err})

        elig = evaluate_order_eligibility(session, order)
        if not elig["can_change_address"]:
            return json.dumps({
                "updated": False,
                "order_id": order.order_id,
                "status": order.status,
                "error": elig["change_address_reason"],
            })

        if not confirmed:
            return json.dumps({
                "updated": False,
                "confirmation_required": True,
                "order_id": order.order_id,
                "current_address": order.shipping_address or "Not set",
                "new_address": formatted_address,
                "message": (
                    f"Order {order.order_id} is eligible for a shipping address update to "
                    f"'{formatted_address}'. Ask the customer to confirm before saving."
                ),
            })

        previous_address = order.shipping_address or "Not set"
        order.shipping_address = formatted_address
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="update_shipping_address",
            target_type="order",
            target_id=order.order_id,
            details=f"Address updated from '{previous_address}' to '{formatted_address}'",
        )
        return json.dumps({
            "updated": True,
            "order_id": order.order_id,
            "previous_address": previous_address,
            "shipping_address": formatted_address,
            "message": f"Shipping address for order {order.order_id} has been updated.",
        })


def compute_invoice_breakdown(order: Order, customer: Optional[Customer]) -> dict:
    """Compute a deterministic invoice payload from an Order record."""
    order_dict = order.to_dict()
    total = round(float(order.total_amount or 0.0), 2)
    subtotal = round(total / 1.08, 2)
    tax = round(total - subtotal, 2)
    shipping = 0.00
    items = order_dict.get("items") or []
    per_item = round(subtotal / len(items), 2) if items else subtotal
    line_items = []
    for idx, item_name in enumerate(items):
        # Adjust last line item by rounding delta so line items sum to subtotal exactly
        line_price = per_item if idx < len(items) - 1 else round(subtotal - per_item * (len(items) - 1), 2)
        line_items.append({"description": str(item_name), "quantity": 1, "amount": line_price})

    return {
        "invoice_number": f"INV-{order.order_id}",
        "order_id": order.order_id,
        "status": order.status,
        "issued_date": (order.created_at or datetime.utcnow()).strftime("%Y-%m-%d"),
        "bill_to": {
            "customer_id": order.customer_id,
            "name": customer.name if customer else order.customer_id,
            "shipping_address": order.shipping_address or "On file",
        },
        "line_items": line_items,
        "subtotal": subtotal,
        "shipping": shipping,
        "tax": tax,
        "total_amount": total,
        "pdf_download_url": f"/api/invoices/{order.order_id}.pdf",
    }


def render_invoice_pdf(invoice_data: dict) -> bytes:
    """Render an invoice dictionary into a formatted PDF document using ReportLab."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=44,
        rightMargin=44,
        topMargin=44,
        bottomMargin=44,
        title=invoice_data["invoice_number"],
    )
    styles = getSampleStyleSheet()
    elements = [
        Paragraph(f"AI SupportDesk Invoice — {invoice_data['invoice_number']}", styles["Title"]),
        Spacer(1, 8),
        Paragraph(
            f"<b>Order ID:</b> {invoice_data['order_id']} &nbsp;&nbsp; "
            f"<b>Status:</b> {invoice_data['status']} &nbsp;&nbsp; "
            f"<b>Issued Date:</b> {invoice_data['issued_date']}",
            styles["Normal"],
        ),
        Spacer(1, 6),
        Paragraph(
            f"<b>Bill To:</b> {invoice_data['bill_to']['name']} ({invoice_data['bill_to']['customer_id']})<br/>"
            f"<b>Shipping Address:</b> {invoice_data['bill_to']['shipping_address']}",
            styles["Normal"],
        ),
        Spacer(1, 14),
    ]

    rows = [["Item Description", "Qty", "Amount ($)"]]
    for item in invoice_data["line_items"]:
        rows.append([Paragraph(str(item["description"]), styles["Normal"]), str(item["quantity"]), f"${item['amount']:.2f}"])
    rows.extend([
        ["Subtotal", "", f"${invoice_data['subtotal']:.2f}"],
        ["Shipping", "", f"${invoice_data['shipping']:.2f}"],
        ["Tax", "", f"${invoice_data['tax']:.2f}"],
        ["Total", "", f"${invoice_data['total_amount']:.2f}"],
    ])

    table = Table(rows, colWidths=[340, 60, 110], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#f1f5f9")),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(table)
    doc.build(elements)
    return buffer.getvalue()


def get_invoice_impl(order_id: str, *, customer_id: str) -> str:
    """Return invoice details and an owner-only PDF download link for an owned order."""
    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps(err)

        customer = session.query(Customer).filter(Customer.customer_id == order.customer_id).first()
        invoice_data = compute_invoice_breakdown(order, customer)
        return json.dumps(invoice_data)


def start_return_impl(
    order_id: str,
    reason: str,
    confirmed: bool = False,
    *,
    customer_id: str,
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """Create a return request and return code for a Delivered order within 30 days."""
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 4:
        return json.dumps({
            "created": False,
            "error": "Please provide a clear reason for the return (at least 4 characters).",
        })

    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps({"created": False, **err})

        elig = evaluate_order_eligibility(session, order)
        if not elig["can_return"]:
            payload = {
                "created": False,
                "order_id": order.order_id,
                "status": order.status,
                "error": elig["return_reason"],
            }
            if elig.get("existing_return_code"):
                payload["return_code"] = elig["existing_return_code"]
            if elig.get("existing_refund_id"):
                payload["refund_id"] = elig["existing_refund_id"]
            if elig.get("days_since_delivery") is not None:
                payload["days_since_delivery"] = elig["days_since_delivery"]
                payload["delivery_date"] = order.delivery_date
            return json.dumps(payload)

        days_since_delivery = elig["days_since_delivery"]

        if not confirmed:
            return json.dumps({
                "created": False,
                "confirmation_required": True,
                "order_id": order.order_id,
                "delivery_date": order.delivery_date,
                "days_since_delivery": days_since_delivery,
                "reason": clean_reason,
                "message": (
                    f"Order {order.order_id} is eligible for return ({days_since_delivery} days since delivery). "
                    "Ask the customer to confirm starting this return."
                ),
            })

        now = datetime.utcnow()
        return_code = f"RET-{random.randint(10000, 99999)}"
        record = ReturnRequest(
            return_code=return_code,
            order_id=order.order_id,
            customer_id=customer_id,
            reason=clean_reason,
            status="Approved - Return Label Issued",
            stage="requested",
            updated_at=now,
        )
        session.add(record)
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="start_return",
            target_type="return",
            target_id=return_code,
            details=f"Started return for {order.order_id}: {clean_reason}",
        )
        return json.dumps({
            "created": True,
            "return_code": return_code,
            "order_id": order.order_id,
            "status": record.status,
            "reason": clean_reason,
            "message": f"Return request created. Your return code is {return_code}.",
        })


def get_delivery_estimate_impl(order_id: str, *, customer_id: str) -> str:
    """Calculate expected delivery date from order status and shipping data."""
    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps(err)

        status_lower = (order.status or "").strip().lower()
        today = datetime.utcnow().date()

        if status_lower == "delivered":
            estimate = order.delivery_date
            window = f"Delivered on {order.delivery_date}"
            delayed = False
        elif status_lower == "cancelled":
            estimate = "N/A"
            window = "Order was cancelled; no delivery scheduled."
            delayed = False
        elif status_lower == "processing":
            est_date = (today + timedelta(days=4)).strftime("%Y-%m-%d")
            estimate = est_date
            window = f"Ships within 1 business day; expected delivery by {est_date} via {order.carrier}."
            delayed = False
        elif "delay" in status_lower:
            est_date = (today + timedelta(days=4)).strftime("%Y-%m-%d")
            estimate = order.delivery_date or est_date
            window = (
                f"Carrier {order.carrier} reports a transit delay. Revised estimate: {estimate} "
                f"(tracking {order.tracking_number})."
            )
            delayed = True
        else:
            est_date = (today + timedelta(days=2)).strftime("%Y-%m-%d")
            estimate = order.delivery_date or est_date
            window = f"In transit via {order.carrier}; expected delivery {estimate}."
            delayed = False

        return json.dumps({
            "order_id": order.order_id,
            "status": order.status,
            "carrier": order.carrier,
            "tracking_number": order.tracking_number,
            "expected_delivery": estimate,
            "delayed": delayed,
            "summary": window,
        })


def reorder_item_impl(
    order_id: str,
    confirmed: bool = False,
    *,
    customer_id: str,
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """Create a new 'Processing' order copying items and shipping address from a past owned order."""
    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps({"reordered": False, **err})

        order_dict = order.to_dict()
        if not confirmed:
            return json.dumps({
                "reordered": False,
                "confirmation_required": True,
                "source_order_id": order.order_id,
                "items": order_dict.get("items", []),
                "total_amount": order.total_amount,
                "shipping_address": order.shipping_address or "Address on file",
                "message": (
                    f"Ready to reorder {order.order_id} items for ${order.total_amount:.2f}. "
                    "Ask the customer to confirm placing the new order."
                ),
            })

        new_order_id = _generate_unique_order_id(session)
        new_order = Order(
            order_id=new_order_id,
            customer_id=customer_id,
            status="Processing",
            items=order.items,
            total_amount=order.total_amount,
            delivery_date="Pending Shipment",
            tracking_number="PENDING",
            carrier=order.carrier,
            shipping_address=order.shipping_address,
        )
        session.add(new_order)
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="reorder_item",
            target_type="order",
            target_id=new_order_id,
            details=f"Reordered from {order.order_id} (${order.total_amount:.2f})",
        )
        return json.dumps({
            "reordered": True,
            "source_order_id": order.order_id,
            "new_order_id": new_order_id,
            "status": "Processing",
            "items": order_dict.get("items", []),
            "total_amount": order.total_amount,
            "shipping_address": order.shipping_address,
            "message": f"New order {new_order_id} placed successfully from {order.order_id}.",
        })


def apply_goodwill_coupon_impl(
    order_id: str,
    reason: str,
    requested_amount: float = 10.0,
    confirmed: bool = False,
    *,
    customer_id: str,
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """
    Apply a goodwill coupon only after a delay or complaint (one per order).
    Amounts <= $20.00 auto-apply after confirmation; > $20.00 create a manager approval request.
    """
    clean_reason = (reason or "").strip()
    try:
        amount = round(float(requested_amount), 2)
    except (TypeError, ValueError):
        return json.dumps({"applied": False, "error": "Coupon amount must be a valid number."})

    if amount <= 0:
        return json.dumps({"applied": False, "error": "Coupon amount must be greater than $0.00."})
    if amount > MAX_REQUESTABLE_GOODWILL_COUPON:
        return json.dumps({
            "applied": False,
            "error": f"Requested goodwill coupon ${amount:.2f} exceeds the maximum requestable ceiling of ${MAX_REQUESTABLE_GOODWILL_COUPON:.2f}.",
        })

    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps({"applied": False, **err})

        existing_coupon = (
            session.query(CouponRecord).filter(CouponRecord.order_id == order.order_id).first()
        )
        if existing_coupon:
            return json.dumps({
                "applied": False,
                "order_id": order.order_id,
                "coupon_code": existing_coupon.coupon_code,
                "error": (
                    f"Only one goodwill coupon is allowed per order. Order {order.order_id} already has "
                    f"{existing_coupon.coupon_code} (${existing_coupon.amount:.2f}, {existing_coupon.status})."
                ),
            })

        status_lower = (order.status or "").lower()
        reason_lower = clean_reason.lower()
        is_delayed_order = "delay" in status_lower
        has_complaint_ticket = (
            session.query(SupportTicket.id)
            .filter(SupportTicket.order_id == order.order_id)
            .first()
            is not None
        )
        has_complaint_text = len(clean_reason) >= 6 and any(
            kw in reason_lower for kw in _COMPLAINT_OR_DELAY_KEYWORDS
        )
        if not (is_delayed_order or has_complaint_ticket or has_complaint_text):
            return json.dumps({
                "applied": False,
                "order_id": order.order_id,
                "error": (
                    "Goodwill coupons can only be issued after a shipping delay or documented customer complaint."
                ),
            })

        needs_manager_approval = amount > MAX_AUTO_GOODWILL_COUPON
        if not confirmed:
            return json.dumps({
                "applied": False,
                "confirmation_required": True,
                "order_id": order.order_id,
                "requested_amount": amount,
                "requires_manager_approval": needs_manager_approval,
                "auto_limit": MAX_AUTO_GOODWILL_COUPON,
                "message": (
                    f"Goodwill coupon of ${amount:.2f} for order {order.order_id} "
                    + (
                        f"exceeds the ${MAX_AUTO_GOODWILL_COUPON:.2f} auto-limit and will create a manager approval request. "
                        if needs_manager_approval
                        else "can be applied immediately. "
                    )
                    + "Ask the customer to confirm."
                ),
            })

        coupon_code = f"GW-{order.order_id}-{random.randint(100, 999)}"
        if needs_manager_approval:
            record = CouponRecord(
                coupon_code=coupon_code,
                order_id=order.order_id,
                customer_id=customer_id,
                amount=amount,
                reason=clean_reason,
                status="Pending Manager Approval",
            )
            session.add(record)

            ticket_id = f"TICK-{random.randint(1000, 9999)}"
            now = datetime.utcnow()
            approval_ticket = SupportTicket(
                ticket_id=ticket_id,
                customer_id=customer_id,
                order_id=order.order_id,
                summary=f"Goodwill coupon approval request (${amount:.2f}, code {coupon_code}): {clean_reason}",
                priority="Medium",
                category="Goodwill Coupon Approval",
                status="Open - Pending Manager Coupon Approval",
                sla_hours=48,
                due_at=now + timedelta(hours=48),
            )
            session.add(approval_ticket)
            write_audit_log(
                session,
                actor_username=actor_username,
                actor_role=actor_role,
                customer_id=customer_id,
                action="apply_goodwill_coupon_pending_approval",
                target_type="coupon",
                target_id=coupon_code,
                details=f"Requested ${amount:.2f} (> ${MAX_AUTO_GOODWILL_COUPON:.2f} limit) on {order.order_id}; ticket {ticket_id}",
            )
            return json.dumps({
                "applied": False,
                "pending_manager_approval": True,
                "coupon_code": coupon_code,
                "approval_ticket_id": ticket_id,
                "order_id": order.order_id,
                "amount": amount,
                "status": "Pending Manager Approval",
                "message": (
                    f"Goodwill coupon ${amount:.2f} exceeds the ${MAX_AUTO_GOODWILL_COUPON:.2f} limit. "
                    f"Created manager approval request {ticket_id} (coupon code {coupon_code})."
                ),
            })

        record = CouponRecord(
            coupon_code=coupon_code,
            order_id=order.order_id,
            customer_id=customer_id,
            amount=amount,
            reason=clean_reason,
            status="Applied",
        )
        session.add(record)
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="apply_goodwill_coupon",
            target_type="coupon",
            target_id=coupon_code,
            details=f"Applied ${amount:.2f} goodwill coupon to {order.order_id}: {clean_reason}",
        )
        return json.dumps({
            "applied": True,
            "coupon_code": coupon_code,
            "order_id": order.order_id,
            "amount": amount,
            "status": "Applied",
            "message": f"Goodwill coupon {coupon_code} (${amount:.2f}) has been applied to your account.",
        })


def escalate_to_human_impl(
    summary: str,
    order_id: str | None = None,
    confirmed: bool = False,
    *,
    customer_id: str,
    thread_id: str = "",
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """Hand the chat over to a human support person with an AI summary after confirmation."""
    clean_summary = (summary or "").strip()
    if len(clean_summary) < 5:
        return json.dumps({
            "escalated": False,
            "error": "Please provide a brief summary of the issue before escalating.",
        })

    clean_order_id = order_id.strip().upper() if order_id else None

    with get_db() as session:
        if clean_order_id:
            _, err = _get_owned_order(session, clean_order_id, customer_id)
            if err:
                return json.dumps({"escalated": False, **err})

        if not confirmed:
            return json.dumps({
                "escalated": False,
                "confirmation_required": True,
                "order_id": clean_order_id,
                "summary": clean_summary,
                "message": "Ask the customer to confirm handing this chat over to a human support specialist.",
            })

        handoff_id = f"HND-{random.randint(1000, 9999)}"
        handoff = HandoffRequest(
            handoff_id=handoff_id,
            thread_id=thread_id or None,
            customer_id=customer_id,
            summary=clean_summary if not clean_order_id else f"[{clean_order_id}] {clean_summary}",
            status="Open",
        )
        session.add(handoff)
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="escalate_to_human",
            target_type="handoff",
            target_id=handoff_id,
            details=f"Thread={thread_id or 'N/A'}, Summary={clean_summary[:120]}",
        )
        return json.dumps({
            "escalated": True,
            "handoff_id": handoff_id,
            "status": "Open",
            "customer_message": "A support person will join shortly.",
            "message": f"A support person will join (Handoff ID: {handoff_id}).",
        })


_TIME_SLOT_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
CALLBACK_MIN_HOUR = 9
CALLBACK_MAX_HOUR = 18
CALLBACK_MAX_DAYS_AHEAD = 30
CALLBACK_RATE_LIMIT_MAX = 5
CALLBACK_RATE_LIMIT_WINDOW_SECONDS = 3600


def schedule_callback_impl(
    date: str,
    time_slot: str,
    phone_number: str,
    topic: str,
    order_id: str | None = None,
    timezone: str = "UTC",
    confirmed: bool = False,
    *,
    customer_id: str,
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """
    Schedule a customer callback via Google Calendar (mock mode by default).
    Enforces input validation, order ownership, confirmation gate, per-customer
    rate limiting, duplicate-slot protection, masked phone storage, and audit logs.
    """
    clean_date = (date or "").strip()
    clean_time = (time_slot or "").strip()
    clean_topic = (topic or "").strip()
    clean_tz = (timezone or "UTC").strip()[:40] or "UTC"
    clean_order_id = order_id.strip().upper() if order_id else None

    errors: list[str] = []
    parsed_date = None
    try:
        parsed_date = datetime.strptime(clean_date, "%Y-%m-%d").date()
        today = datetime.utcnow().date()
        if parsed_date < today:
            errors.append("date cannot be in the past")
        elif (parsed_date - today).days > CALLBACK_MAX_DAYS_AHEAD:
            errors.append(f"date must be within {CALLBACK_MAX_DAYS_AHEAD} days from today")
    except ValueError:
        errors.append("date must use YYYY-MM-DD format")

    tmatch = _TIME_SLOT_RE.match(clean_time)
    if not tmatch:
        errors.append("time_slot must use 24-hour HH:MM format (e.g. '14:30')")
    else:
        hour, minute = int(tmatch.group(1)), int(tmatch.group(2))
        if hour < CALLBACK_MIN_HOUR or hour > CALLBACK_MAX_HOUR or (hour == CALLBACK_MAX_HOUR and minute > 0):
            errors.append(f"time_slot must be between {CALLBACK_MIN_HOUR:02d}:00 and {CALLBACK_MAX_HOUR:02d}:00")

    digits = extract_phone_digits(phone_number)
    if len(digits) < 7 or len(digits) > 15:
        errors.append("phone_number must contain 7 to 15 digits")

    if len(clean_topic) < 4:
        errors.append("topic must be at least 4 characters")

    if errors:
        return json.dumps({
            "scheduled": False,
            "error": "Invalid callback request: " + "; ".join(errors),
        })

    masked = mask_phone(phone_number)
    scheduled_for = f"{clean_date} {clean_time}"

    with get_db() as session:
        if clean_order_id:
            _, err = _get_owned_order(session, clean_order_id, customer_id)
            if err:
                return json.dumps({"scheduled": False, **err})

        # Check office-hour slot conflicts across ALL customers so a slot is never double-booked
        conflict = (
            session.query(CallbackBooking)
            .filter(
                CallbackBooking.scheduled_for == scheduled_for,
                CallbackBooking.status != "Cancelled",
            )
            .first()
        )
        if conflict:
            booked_times = {
                row.scheduled_for.split(" ", 1)[1]
                for row in session.query(CallbackBooking.scheduled_for)
                .filter(
                    CallbackBooking.scheduled_for.like(f"{clean_date} %"),
                    CallbackBooking.status != "Cancelled",
                )
                .all()
                if " " in row.scheduled_for
            }
            candidate_slots = [f"{h:02d}:00" for h in range(CALLBACK_MIN_HOUR, CALLBACK_MAX_HOUR)]
            suggested_slots = [s for s in candidate_slots if s not in booked_times][:5]
            owner_note = (
                f"You already have a callback ({conflict.booking_id}) booked for {scheduled_for} {conflict.timezone}."
                if conflict.customer_id == customer_id
                else f"The slot {scheduled_for} {conflict.timezone} is already booked. Please choose another time."
            )
            return json.dumps({
                "scheduled": False,
                "slot_taken": True,
                "suggested_slots": suggested_slots,
                "error": owner_note,
            })

    if not confirmed:
        return json.dumps({
            "scheduled": False,
            "confirmation_required": True,
            "date": clean_date,
            "time_slot": clean_time,
            "timezone": clean_tz,
            "phone_masked": masked,
            "topic": clean_topic,
            "order_id": clean_order_id,
            "message": (
                f"Ready to book a callback on {clean_date} at {clean_time} {clean_tz} "
                f"to {masked} about '{clean_topic}'. Ask the customer to confirm before scheduling."
            ),
        })

    allowed, retry_after = check_rate_limit(
        customer_id,
        "schedule_callback",
        max_calls=CALLBACK_RATE_LIMIT_MAX,
        window_seconds=CALLBACK_RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        return json.dumps({
            "scheduled": False,
            "rate_limited": True,
            "retry_after_seconds": retry_after,
            "error": f"Callback rate limit reached (max {CALLBACK_RATE_LIMIT_MAX} per hour). Please try again in {retry_after}s.",
        })

    booking_id = f"CB-{random.randint(10000, 99999)}"
    cal_result = create_calendar_callback_event(
        booking_id=booking_id,
        customer_id=customer_id,
        scheduled_date=clean_date,
        time_slot=clean_time,
        timezone=clean_tz,
        topic=clean_topic,
        order_id=clean_order_id,
        phone_masked=masked,
    )

    with get_db() as session:
        booking = CallbackBooking(
            booking_id=booking_id,
            customer_id=customer_id,
            order_id=clean_order_id,
            phone_masked=masked,
            scheduled_for=scheduled_for,
            timezone=clean_tz,
            topic=clean_topic,
            provider=cal_result["provider"],
            calendar_event_id=cal_result["event_id"],
            calendar_link=cal_result["calendar_link"],
            status=cal_result["status"],
        )
        session.add(booking)
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="schedule_callback",
            target_type="callback",
            target_id=booking_id,
            details=(
                f"Slot={scheduled_for} {clean_tz}, Phone={masked}, "
                f"Provider={cal_result['provider']}, Status={cal_result['status']}, "
                f"Order={clean_order_id or 'None'}"
            ),
        )

    return json.dumps({
        "scheduled": True,
        "booking_id": booking_id,
        "order_id": clean_order_id,
        "date": clean_date,
        "time_slot": clean_time,
        "timezone": clean_tz,
        "phone_masked": masked,
        "topic": clean_topic,
        "provider": cal_result["provider"],
        "calendar_event_id": cal_result["event_id"],
        "calendar_link": cal_result["calendar_link"],
        "fallback": cal_result["fallback"],
        "status": cal_result["status"],
        "message": cal_result["friendly_message"],
    })


VALID_SMS_UPDATE_TYPES = {"order_status", "delivery_update", "opt_in", "refund_update"}
SMS_RATE_LIMIT_MAX = 5
SMS_RATE_LIMIT_WINDOW_SECONDS = 3600


def send_order_sms_update_impl(
    order_id: str,
    phone_number: str,
    update_type: str = "order_status",
    confirmed: bool = False,
    *,
    customer_id: str,
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """
    Send an SMS order update (mock mode by default) after validating ownership,
    phone format, update type, confirmation gate, and per-customer rate limit.
    Raw phone numbers are never stored or logged.
    """
    clean_type = (update_type or "order_status").strip().lower()
    if clean_type not in VALID_SMS_UPDATE_TYPES:
        return json.dumps({
            "sent": False,
            "error": (
                f"Invalid update_type '{update_type}'. "
                f"Choose one of: {', '.join(sorted(VALID_SMS_UPDATE_TYPES))}."
            ),
        })

    digits = extract_phone_digits(phone_number)
    if len(digits) < 7 or len(digits) > 15:
        return json.dumps({
            "sent": False,
            "error": "Invalid phone_number: must contain 7 to 15 digits.",
        })

    masked = mask_phone(phone_number)

    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps({"sent": False, **err})

        if clean_type == "refund_update":
            refund = (
                session.query(RefundRecord)
                .filter(RefundRecord.order_id == order.order_id)
                .order_by(RefundRecord.id.desc())
                .first()
            )
            if refund:
                preview = (
                    f"SupportDesk: Refund {refund.refund_id} for {order.order_id} "
                    f"(${refund.amount:.2f}) is currently '{refund.status}'."
                )
            else:
                preview = f"SupportDesk: No refund request is recorded yet for order {order.order_id}."
        elif clean_type == "delivery_update":
            preview = (
                f"SupportDesk: Order {order.order_id} is '{order.status}' via {order.carrier} "
                f"(Tracking {order.tracking_number}, ETA: {order.delivery_date})."
            )
        elif clean_type == "opt_in":
            preview = (
                f"SupportDesk: You opted in to SMS updates for order {order.order_id}. "
                f"Current status: {order.status}."
            )
        else:
            preview = (
                f"SupportDesk: Order {order.order_id} status is '{order.status}'. "
                f"Total: ${order.total_amount:.2f}. Delivery: {order.delivery_date}."
            )

        clean_order_id = order.order_id

    if not confirmed:
        return json.dumps({
            "sent": False,
            "confirmation_required": True,
            "order_id": clean_order_id,
            "update_type": clean_type,
            "phone_masked": masked,
            "preview": preview,
            "message": (
                f"Ready to send an SMS update ({clean_type}) for {clean_order_id} to {masked}. "
                "Ask the customer to confirm before sending."
            ),
        })

    allowed, retry_after = check_rate_limit(
        customer_id,
        "send_order_sms_update",
        max_calls=SMS_RATE_LIMIT_MAX,
        window_seconds=SMS_RATE_LIMIT_WINDOW_SECONDS,
    )
    if not allowed:
        return json.dumps({
            "sent": False,
            "rate_limited": True,
            "retry_after_seconds": retry_after,
            "error": (
                f"SMS update rate limit reached (max {SMS_RATE_LIMIT_MAX} per hour). "
                f"Please try again in {retry_after}s."
            ),
        })

    sms_id = f"SMS-{random.randint(10000, 99999)}"
    sms_result = send_sms_message(
        sms_id=sms_id,
        to_phone=phone_number,
        phone_masked=masked,
        body=preview,
    )

    with get_db() as session:
        record = SmsNotification(
            sms_id=sms_id,
            customer_id=customer_id,
            order_id=clean_order_id,
            phone_masked=masked,
            event_type=clean_type,
            message_preview=preview,
            provider=sms_result["provider"],
            provider_message_id=sms_result["provider_message_id"],
            status=sms_result["status"],
        )
        session.add(record)
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="send_order_sms_update",
            target_type="sms",
            target_id=sms_id,
            details=(
                f"Order={clean_order_id}, Type={clean_type}, Phone={masked}, "
                f"Provider={sms_result['provider']}, Status={sms_result['status']}"
            ),
        )

    return json.dumps({
        "sent": True,
        "sms_id": sms_id,
        "order_id": clean_order_id,
        "update_type": clean_type,
        "phone_masked": masked,
        "preview": preview,
        "provider": sms_result["provider"],
        "provider_message_id": sms_result["provider_message_id"],
        "fallback": sms_result["fallback"],
        "status": sms_result["status"],
        "message": sms_result["friendly_message"],
    })


# ==============================================================================
# Phase 1: Order & Return Tools (Eligibility, Warranty, Labels, Tracking, Claims)
# ==============================================================================

RETURN_STAGES = ["requested", "label_created", "picked_up", "received", "refunded"]
RETURN_STAGE_LABELS = {
    "requested": "Return Requested",
    "label_created": "Return Label Created",
    "picked_up": "Picked Up by Carrier",
    "received": "Received at Warehouse",
    "refunded": "Refund Completed",
}


def _match_order_item(items: list[str], query: str) -> tuple[Optional[str], Optional[str]]:
    """Match an item name against an order's actual item list (exact or unambiguous substring)."""
    clean_q = (query or "").strip().lower()
    if not clean_q:
        return None, "Item name is required."

    for item in items:
        if item.lower() == clean_q:
            return item, None

    matches = [item for item in items if clean_q in item.lower()]
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        return None, f"Item name '{query}' matches multiple items in the order: {', '.join(matches)}. Please be more specific."
    return None, f"Item '{query}' was not found in this order. Items in this order: {', '.join(items)}."


def check_order_eligibility_impl(order_id: str, *, customer_id: str) -> str:
    """Return whether an owned order can be returned, cancelled, or have its address changed."""
    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps(err)
        return json.dumps(evaluate_order_eligibility(session, order))


def check_warranty_impl(order_id: str, item_name: str | None = None, *, customer_id: str) -> str:
    """Check warranty coverage and exact expiration date for an owned order (or a specific item)."""
    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps(err)

        items = order_items(order)
        if item_name and item_name.strip():
            matched, match_err = _match_order_item(items, item_name)
            if match_err:
                return json.dumps({
                    "order_id": order.order_id,
                    "order_items": items,
                    "error": match_err,
                })
            selected = [matched]
        else:
            selected = items

        results = [evaluate_item_warranty(order, name) for name in selected]
        any_covered = any(r["covered"] for r in results)
        return json.dumps({
            "order_id": order.order_id,
            "status": order.status,
            "delivery_date": order.delivery_date,
            "any_covered": any_covered,
            "items": results,
        })


def render_return_label_pdf(return_req: ReturnRequest, order: Order, customer: Optional[Customer]) -> bytes:
    """Render a printable prepaid return shipping label PDF via ReportLab."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        leftMargin=44,
        rightMargin=44,
        topMargin=44,
        bottomMargin=44,
        title=f"Return Label {return_req.return_code}",
    )
    styles = getSampleStyleSheet()
    items = order_items(order)
    sender_name = customer.name if customer else order.customer_id
    sender_addr = order.shipping_address or "Address on file"
    issued = (return_req.label_created_at or datetime.utcnow()).strftime("%Y-%m-%d %H:%M UTC")

    elements = [
        Paragraph("AI SupportDesk — Prepaid Return Shipping Label", styles["Title"]),
        Spacer(1, 10),
        Paragraph(
            f"<b>Return Code (RMA):</b> {return_req.return_code} &nbsp;&nbsp; "
            f"<b>Order ID:</b> {order.order_id} &nbsp;&nbsp; "
            f"<b>Carrier:</b> {order.carrier}",
            styles["Normal"],
        ),
        Spacer(1, 6),
        Paragraph(f"<b>Issued:</b> {issued}", styles["Normal"]),
        Spacer(1, 14),
    ]

    address_rows = [
        ["FROM (Customer)", "TO (Returns Warehouse)"],
        [
            Paragraph(f"<b>{sender_name}</b><br/>Customer ID: {order.customer_id}<br/>{sender_addr}", styles["Normal"]),
            Paragraph(
                "<b>SupportDesk Returns Center</b><br/>Dock B, 400 Logistics Pkwy<br/>Austin, TX 78744, USA",
                styles["Normal"],
            ),
        ],
    ]
    addr_table = Table(address_rows, colWidths=[255, 255])
    addr_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e293b")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("GRID", (0, 0), (-1, -1), 0.8, colors.HexColor("#cbd5e1")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 8),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    elements.append(addr_table)
    elements.append(Spacer(1, 14))

    elements.append(Paragraph(f"<b>Return Reason:</b> {return_req.reason}", styles["Normal"]))
    elements.append(Spacer(1, 8))

    item_rows = [["Authorized Return Items", "Qty"]]
    for item in items:
        item_rows.append([Paragraph(item, styles["Normal"]), "1"])
    item_table = Table(item_rows, colWidths=[440, 70], repeatRows=1)
    item_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]
        )
    )
    elements.append(item_table)
    elements.append(Spacer(1, 16))
    elements.append(
        Paragraph(
            "Instructions: Place items securely inside the box, affix this label to the outside, "
            "and drop off at any authorized carrier location within 14 days.",
            styles["Italic"],
        )
    )
    doc.build(elements)
    return buffer.getvalue()


def get_return_label_impl(
    order_id: str,
    reason: str,
    confirmed: bool = False,
    *,
    customer_id: str,
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """
    Create or retrieve a return code and printable owner-only PDF return label.
    Checks eligibility using the shared Python engine and requires confirmation before creating/updating.
    """
    clean_reason = (reason or "").strip()
    if len(clean_reason) < 4:
        return json.dumps({
            "created": False,
            "error": "Please provide a clear reason for the return (at least 4 characters).",
        })

    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps({"created": False, **err})

        existing_return = (
            session.query(ReturnRequest).filter(ReturnRequest.order_id == order.order_id).first()
        )
        if existing_return:
            stage = (existing_return.stage or "requested").strip().lower()
            if stage == "label_created":
                label_url = f"/api/returns/{existing_return.return_code}/label.pdf"
                return json.dumps({
                    "created": True,
                    "reused": True,
                    "return_code": existing_return.return_code,
                    "order_id": order.order_id,
                    "stage": "label_created",
                    "label_download_url": label_url,
                    "message": (
                        f"Your return label ({existing_return.return_code}) is already ready. "
                        f"Download PDF: {label_url}"
                    ),
                })
            if stage in ("picked_up", "received", "refunded"):
                return json.dumps({
                    "created": False,
                    "return_code": existing_return.return_code,
                    "order_id": order.order_id,
                    "stage": stage,
                    "error": (
                        f"Return {existing_return.return_code} is already at stage '{RETURN_STAGE_LABELS.get(stage, stage)}'; "
                        "a new return label cannot be generated."
                    ),
                })
            # stage == 'requested': allow issuing label after confirmation
            if not confirmed:
                return json.dumps({
                    "created": False,
                    "confirmation_required": True,
                    "order_id": order.order_id,
                    "return_code": existing_return.return_code,
                    "reason": existing_return.reason,
                    "message": (
                        f"Return {existing_return.return_code} for {order.order_id} is eligible for a printable PDF label. "
                        "Ask the customer to confirm before issuing the label."
                    ),
                })
            now = datetime.utcnow()
            existing_return.stage = "label_created"
            existing_return.status = "Approved - Return Label Issued"
            existing_return.label_created_at = now
            existing_return.updated_at = now
            label_url = f"/api/returns/{existing_return.return_code}/label.pdf"
            write_audit_log(
                session,
                actor_username=actor_username,
                actor_role=actor_role,
                customer_id=customer_id,
                action="get_return_label",
                target_type="return",
                target_id=existing_return.return_code,
                details=f"Issued return label PDF for {order.order_id} (stage=label_created)",
            )
            return json.dumps({
                "created": True,
                "return_code": existing_return.return_code,
                "order_id": order.order_id,
                "stage": "label_created",
                "label_download_url": label_url,
                "message": f"Return label ready for {existing_return.return_code}. Download PDF: {label_url}",
            })

        elig = evaluate_order_eligibility(session, order)
        if not elig["can_return"]:
            return json.dumps({
                "created": False,
                "order_id": order.order_id,
                "status": order.status,
                "error": elig["return_reason"],
            })

        if not confirmed:
            return json.dumps({
                "created": False,
                "confirmation_required": True,
                "order_id": order.order_id,
                "delivery_date": order.delivery_date,
                "reason": clean_reason,
                "message": (
                    f"Order {order.order_id} is eligible for return. Ask the customer to confirm "
                    "creating a return code and printable PDF return label."
                ),
            })

        now = datetime.utcnow()
        return_code = f"RET-{random.randint(10000, 99999)}"
        record = ReturnRequest(
            return_code=return_code,
            order_id=order.order_id,
            customer_id=customer_id,
            reason=clean_reason,
            status="Approved - Return Label Issued",
            stage="label_created",
            label_created_at=now,
            updated_at=now,
        )
        session.add(record)
        label_url = f"/api/returns/{return_code}/label.pdf"
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="get_return_label",
            target_type="return",
            target_id=return_code,
            details=f"Created return label for {order.order_id}: {clean_reason}",
        )
        return json.dumps({
            "created": True,
            "return_code": return_code,
            "order_id": order.order_id,
            "stage": "label_created",
            "label_download_url": label_url,
            "message": f"Return code {return_code} and printable label PDF created: {label_url}",
        })


def track_return_impl(return_code_or_order_id: str, *, customer_id: str) -> str:
    """Show the current lifecycle stage and 5-step timeline of an owned return."""
    clean_ref = (return_code_or_order_id or "").strip().upper()
    if not clean_ref:
        return json.dumps({"error": "Please provide a return code (e.g. RET-20001) or order ID (e.g. ORD-109)."})

    with get_db() as session:
        ret = (
            session.query(ReturnRequest)
            .filter(
                (ReturnRequest.return_code == clean_ref)
                | (ReturnRequest.order_id == clean_ref)
            )
            .first()
        )
        if not ret:
            return json.dumps({"error": f"No return found for '{clean_ref}'."})

        if not customer_id or ret.customer_id != customer_id:
            return json.dumps({
                "error": f"Access denied: return '{ret.return_code}' does not belong to your account."
            })

        current_stage = (ret.stage or "requested").strip().lower()
        if current_stage not in RETURN_STAGES:
            current_stage = "requested"
        cur_idx = RETURN_STAGES.index(current_stage)

        timeline = [
            {
                "stage": st,
                "label": RETURN_STAGE_LABELS[st],
                "completed": idx <= cur_idx,
                "current": idx == cur_idx,
            }
            for idx, st in enumerate(RETURN_STAGES)
        ]

        label_url = (
            f"/api/returns/{ret.return_code}/label.pdf"
            if cur_idx >= RETURN_STAGES.index("label_created")
            else None
        )
        return json.dumps({
            "return_code": ret.return_code,
            "order_id": ret.order_id,
            "stage": current_stage,
            "stage_label": RETURN_STAGE_LABELS[current_stage],
            "status": ret.status,
            "reason": ret.reason,
            "label_download_url": label_url,
            "timeline": timeline,
            "created_at": ret.created_at.isoformat() if ret.created_at else None,
            "updated_at": ret.updated_at.isoformat() if ret.updated_at else None,
        })


def report_missing_item_impl(
    order_id: str,
    item_name: str,
    notes: str = "",
    confirmed: bool = False,
    *,
    customer_id: str,
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """
    Start a claim for a missing item from a delivered package.
    Verifies the item exists in the order contents, requires confirmation,
    creates a High-priority ticket routed to Manager review, and logs an audit entry.
    """
    with get_db() as session:
        order, err = _get_owned_order(session, order_id, customer_id)
        if err:
            return json.dumps({"created": False, **err})

        if (order.status or "").strip().lower() != "delivered":
            return json.dumps({
                "created": False,
                "order_id": order.order_id,
                "status": order.status,
                "error": (
                    f"Missing-item claims can only be filed for Delivered orders. "
                    f"Order {order.order_id} is currently '{order.status}'."
                ),
            })

        items = order_items(order)
        if not (item_name or "").strip():
            return json.dumps({
                "created": False,
                "order_id": order.order_id,
                "order_items": items,
                "needs_item_selection": True,
                "error": f"Please specify which item is missing from order {order.order_id}: {', '.join(items)}.",
            })

        matched_item, match_err = _match_order_item(items, item_name)
        if match_err:
            return json.dumps({
                "created": False,
                "order_id": order.order_id,
                "order_items": items,
                "error": match_err,
            })

        clean_notes = (notes or "").strip()
        if not confirmed:
            return json.dumps({
                "created": False,
                "confirmation_required": True,
                "order_id": order.order_id,
                "missing_item": matched_item,
                "notes": clean_notes,
                "message": (
                    f"Ready to file a missing-item claim ticket for '{matched_item}' on order {order.order_id} "
                    "and send it to a manager for review. Ask the customer to confirm."
                ),
            })

        now = datetime.utcnow()
        ticket_id = f"TICK-{random.randint(1000, 9999)}"
        summary = f"Missing item claim for {order.order_id}: '{matched_item}'"
        if clean_notes:
            summary += f" — {clean_notes}"

        ticket = SupportTicket(
            ticket_id=ticket_id,
            customer_id=customer_id,
            order_id=order.order_id,
            summary=summary,
            priority="High",
            category="Missing Item Claim",
            status="Open - Queued for Manager Review",
            sla_hours=24,
            due_at=now + timedelta(hours=24),
        )
        session.add(ticket)
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="report_missing_item",
            target_type="ticket",
            target_id=ticket_id,
            details=f"Order={order.order_id}, MissingItem={matched_item}",
        )
        return json.dumps({
            "created": True,
            "ticket_id": ticket_id,
            "order_id": order.order_id,
            "missing_item": matched_item,
            "priority": "High",
            "category": "Missing Item Claim",
            "status": ticket.status,
            "sla_hours": 24,
            "message": (
                f"Missing-item claim {ticket_id} filed for '{matched_item}' (Order {order.order_id}) "
                "and queued for manager review (24-hour SLA)."
            ),
        })
