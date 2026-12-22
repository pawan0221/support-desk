"""
src/tools/order_tools.py
--------------------------------------------------------------------------------
CORE CONCEPT: Real Database Tool Calling in Multi-Agent Systems

This module connects to the PostgreSQL database via SQLAlchemy to query live
orders and shipment tracking records.
--------------------------------------------------------------------------------
"""

import json
from langchain_core.tools import tool
from src.database import get_db, Order, RefundRecord, write_audit_log
from src.tools.eligibility import evaluate_order_eligibility

# Fallback cache for offline unit tests
FALLBACK_ORDERS = {
    "ORD-101": {
        "order_id": "ORD-101",
        "customer_id": "CUST-501",
        "status": "Delivered",
        "items": ["Ergonomic Mechanical Keyboard", "USB-C Braided Cable"],
        "total_amount": 129.99,
        "delivery_date": "2026-10-20",
        "tracking_number": "TRK-98765",
        "carrier": "FedEx",
    },
    "ORD-102": {
        "order_id": "ORD-102",
        "customer_id": "CUST-502",
        "status": "In Transit",
        "items": ["Noise Cancelling Wireless Headphones"],
        "total_amount": 249.50,
        "delivery_date": "2026-10-30 (Estimated)",
        "tracking_number": "TRK-54321",
        "carrier": "UPS",
    },
    "ORD-103": {
        "order_id": "ORD-103",
        "customer_id": "CUST-503",
        "status": "Delivered",
        "items": ["Microfiber Cleaning Cloth (3-pack)"],
        "total_amount": 15.00,
        "delivery_date": "2026-10-25",
        "tracking_number": "TRK-11223",
        "carrier": "USPS",
    },
    "ORD-104": {
        "order_id": "ORD-104",
        "customer_id": "CUST-501",
        "status": "Processing",
        "items": ["Smart Desk Lamp", "Surge Protector Strip"],
        "total_amount": 64.99,
        "delivery_date": "Pending Shipment",
        "tracking_number": "PENDING",
        "carrier": "FedEx",
    },
}


def _ownership_error(order_id: str) -> str:
    return json.dumps({
        "error": f"Access denied: order '{order_id}' does not belong to your account."
    })


def lookup_order_impl(order_id: str, customer_id: str | None = None) -> str:
    """Internal implementation of lookup_order with server-enforced customer ownership."""
    clean_id = order_id.strip().upper()

    try:
        with get_db() as session:
            order = session.query(Order).filter(Order.order_id == clean_id).first()
            if order:
                if customer_id and order.customer_id != customer_id:
                    return _ownership_error(clean_id)
                return json.dumps(order.to_dict())

            if customer_id:
                own_ids = [
                    o.order_id
                    for o in session.query(Order.order_id)
                    .filter(Order.customer_id == customer_id)
                    .all()
                ]
                return json.dumps({
                    "error": f"Order with ID '{order_id}' was not found for your account.",
                    "available_order_ids": own_ids,
                })

            all_ids = [o.order_id for o in session.query(Order.order_id).all()]
            return json.dumps({
                "error": f"Order with ID '{order_id}' was not found in the database.",
                "available_sample_ids": all_ids or list(FALLBACK_ORDERS.keys()),
            })
    except Exception as e:
        order = FALLBACK_ORDERS.get(clean_id)
        if order:
            if customer_id and order.get("customer_id") != customer_id:
                return _ownership_error(clean_id)
            return json.dumps(order)
        return json.dumps({
            "error": f"Order '{order_id}' not found (DB note: {e})",
            "available_sample_ids": list(FALLBACK_ORDERS.keys()),
        })


@tool
def lookup_order(order_id: str) -> str:
    """
    Look up full details of an order from the database by its unique Order ID (e.g., 'ORD-101', 'ORD-104').
    Returns order items, delivery status, total price, shipping address, and tracking number.
    """
    return lookup_order_impl(order_id)


def track_shipment_impl(tracking_number: str, customer_id: str | None = None) -> str:
    """Internal implementation of track_shipment with server-enforced customer ownership."""
    clean_trk = tracking_number.strip().upper()

    try:
        with get_db() as session:
            order = session.query(Order).filter(Order.tracking_number == clean_trk).first()
            if order:
                if customer_id and order.customer_id != customer_id:
                    return json.dumps({
                        "error": f"Access denied: tracking number '{clean_trk}' does not belong to your account."
                    })
                return json.dumps({
                    "order_id": order.order_id,
                    "tracking_number": order.tracking_number,
                    "carrier": order.carrier,
                    "status": order.status,
                    "eta_or_delivered": order.delivery_date,
                })
    except Exception:
        pass

    for order in FALLBACK_ORDERS.values():
        if order["tracking_number"] == clean_trk:
            if customer_id and order.get("customer_id") != customer_id:
                return json.dumps({
                    "error": f"Access denied: tracking number '{clean_trk}' does not belong to your account."
                })
            return json.dumps({
                "order_id": order["order_id"],
                "tracking_number": clean_trk,
                "carrier": order["carrier"],
                "status": order["status"],
                "eta_or_delivered": order["delivery_date"],
            })

    return json.dumps({"error": f"Tracking number '{tracking_number}' not recognized in database."})


@tool
def track_shipment(tracking_number: str) -> str:
    """
    Look up live shipment tracking details from the database using a tracking number (e.g., 'TRK-98765').
    Returns carrier, status, and ETA.
    """
    return track_shipment_impl(tracking_number)


def check_refund_status_impl(order_id: str, customer_id: str | None = None) -> str:
    """Internal implementation of check_refund_status with server-enforced customer ownership."""
    clean_id = order_id.strip().upper()
    try:
        with get_db() as session:
            order = session.query(Order).filter(Order.order_id == clean_id).first()
            if order and customer_id and order.customer_id != customer_id:
                return json.dumps({
                    "order_id": clean_id,
                    "refund_found": False,
                    "error": f"Access denied: order '{clean_id}' does not belong to your account.",
                })

            refund = (
                session.query(RefundRecord)
                .filter(RefundRecord.order_id == clean_id)
                .order_by(RefundRecord.id.desc())
                .first()
            )
            if refund:
                return json.dumps({
                    "order_id": clean_id,
                    "refund_found": True,
                    "refund_id": refund.refund_id,
                    "amount": refund.amount,
                    "reason": refund.reason,
                    "status": refund.status,
                    "manager_decision": refund.manager_decision,
                    "manager_feedback": refund.manager_feedback,
                    "created_at": refund.created_at.isoformat() if refund.created_at else None,
                })

            if not order:
                return json.dumps({
                    "order_id": clean_id,
                    "refund_found": False,
                    "error": f"Order '{order_id}' was not found in the database.",
                })
            return json.dumps({
                "order_id": clean_id,
                "refund_found": False,
                "order_status": order.status,
                "message": f"No refund request has been recorded for Order {clean_id}.",
            })
    except Exception as e:
        return json.dumps({
            "order_id": clean_id,
            "refund_found": False,
            "error": f"Could not check refund status: {e}",
        })


@tool
def check_refund_status(order_id: str) -> str:
    """
    Check the refund status for an Order ID (e.g., 'ORD-101', 'ORD-105').
    Returns refund details if a refund record exists, or whether the order has no refund yet.
    """
    return check_refund_status_impl(order_id)


def cancel_order_impl(
    order_id: str,
    confirmed: bool = False,
    customer_id: str | None = None,
    actor_username: str = "system",
    actor_role: str = "support",
) -> str:
    """Internal implementation of cancel_order with ownership check and audit logging."""
    clean_id = order_id.strip().upper()

    try:
        with get_db() as session:
            order = session.query(Order).filter(Order.order_id == clean_id).first()
            if not order:
                return json.dumps({
                    "cancelled": False,
                    "order_id": clean_id,
                    "error": f"Order '{order_id}' was not found in the database.",
                })

            if customer_id and order.customer_id != customer_id:
                return json.dumps({
                    "cancelled": False,
                    "order_id": clean_id,
                    "error": f"Access denied: order '{clean_id}' does not belong to your account.",
                })

            order_dict = order.to_dict()
            current_status = (order.status or "").strip()

            elig = evaluate_order_eligibility(session, order)
            if current_status.lower() == "cancelled":
                return json.dumps({
                    "cancelled": False,
                    "order_id": clean_id,
                    "status": "Cancelled",
                    "message": elig["cancel_reason"],
                })

            if not elig["can_cancel"]:
                return json.dumps({
                    "cancelled": False,
                    "order_id": clean_id,
                    "status": current_status,
                    "error": elig["cancel_reason"],
                })

            if not confirmed:
                return json.dumps({
                    "cancelled": False,
                    "confirmation_required": True,
                    "order_id": clean_id,
                    "status": current_status,
                    "items": order_dict.get("items", []),
                    "total_amount": order_dict.get("total_amount"),
                    "message": (
                        f"Order {clean_id} (${order_dict.get('total_amount', 0):.2f}) is in 'Processing' status "
                        "and eligible for cancellation. Ask the customer to explicitly confirm before cancelling."
                    ),
                })

            order.status = "Cancelled"
            if clean_id in FALLBACK_ORDERS:
                FALLBACK_ORDERS[clean_id]["status"] = "Cancelled"

            write_audit_log(
                session,
                actor_username=actor_username,
                actor_role=actor_role,
                customer_id=order.customer_id,
                action="cancel_order",
                target_type="order",
                target_id=clean_id,
                details=f"Cancelled order {clean_id} (${order_dict.get('total_amount', 0):.2f})",
            )

            return json.dumps({
                "cancelled": True,
                "order_id": clean_id,
                "status": "Cancelled",
                "items": order_dict.get("items", []),
                "total_amount": order_dict.get("total_amount"),
                "message": f"Order {clean_id} has been cancelled successfully.",
            })
    except Exception:
        fallback = FALLBACK_ORDERS.get(clean_id)
        if not fallback:
            return json.dumps({
                "cancelled": False,
                "order_id": clean_id,
                "error": f"Order '{order_id}' was not found.",
            })
        if customer_id and fallback.get("customer_id") != customer_id:
            return json.dumps({
                "cancelled": False,
                "order_id": clean_id,
                "error": f"Access denied: order '{clean_id}' does not belong to your account.",
            })

        current_status = fallback.get("status", "")
        if current_status.lower() == "cancelled":
            return json.dumps({
                "cancelled": False,
                "order_id": clean_id,
                "status": "Cancelled",
                "message": f"Order {clean_id} is already cancelled.",
            })
        if current_status.lower() != "processing":
            return json.dumps({
                "cancelled": False,
                "order_id": clean_id,
                "status": current_status,
                "error": (
                    f"Order {clean_id} cannot be cancelled because its status is '{current_status}'."
                ),
            })
        if not confirmed:
            return json.dumps({
                "cancelled": False,
                "confirmation_required": True,
                "order_id": clean_id,
                "status": current_status,
                "items": fallback.get("items", []),
                "total_amount": fallback.get("total_amount"),
                "message": f"Ask the customer to confirm cancelling Order {clean_id}.",
            })
        fallback["status"] = "Cancelled"
        return json.dumps({
            "cancelled": True,
            "order_id": clean_id,
            "status": "Cancelled",
            "items": fallback.get("items", []),
            "total_amount": fallback.get("total_amount"),
            "message": f"Order {clean_id} has been cancelled successfully.",
        })


@tool
def cancel_order(order_id: str, confirmed: bool = False) -> str:
    """
    Cancel an order ONLY if its status is 'Processing' (not shipped yet) AND the customer
    has explicitly confirmed cancellation (confirmed=True).
    Call with confirmed=False first to verify eligibility and prompt for confirmation.
    """
    return cancel_order_impl(order_id, confirmed=confirmed)
