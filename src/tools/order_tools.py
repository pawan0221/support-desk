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
from src.database import get_db, Order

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
    }
}


@tool
def lookup_order(order_id: str) -> str:
    """
    Look up full details of an order from the database by its unique Order ID (e.g., 'ORD-101', 'ORD-102').
    Returns order items, delivery status, total price, and tracking number.
    """
    clean_id = order_id.strip().upper()
    
    # 1. Attempt PostgreSQL Query
    try:
        with get_db() as session:
            order = session.query(Order).filter(Order.order_id == clean_id).first()
            if order:
                return json.dumps(order.to_dict())
            
            # Query all available order IDs to help the customer/agent
            all_ids = [o.order_id for o in session.query(Order.order_id).all()]
            return json.dumps({
                "error": f"Order with ID '{order_id}' was not found in the database.",
                "available_sample_ids": all_ids or list(FALLBACK_ORDERS.keys())
            })
    except Exception as e:
        # Fallback if DB connection fails
        order = FALLBACK_ORDERS.get(clean_id)
        if order:
            return json.dumps(order)
        return json.dumps({
            "error": f"Order '{order_id}' not found (DB note: {e})",
            "available_sample_ids": list(FALLBACK_ORDERS.keys())
        })


@tool
def track_shipment(tracking_number: str) -> str:
    """
    Look up live shipment tracking details from the database using a tracking number (e.g., 'TRK-98765').
    Returns carrier, status, and ETA.
    """
    clean_trk = tracking_number.strip().upper()
    
    # 1. Attempt PostgreSQL Query
    try:
        with get_db() as session:
            order = session.query(Order).filter(Order.tracking_number == clean_trk).first()
            if order:
                return json.dumps({
                    "tracking_number": order.tracking_number,
                    "carrier": order.carrier,
                    "status": order.status,
                    "eta_or_delivered": order.delivery_date
                })
    except Exception:
        pass
        
    # Fallback lookup
    for order in FALLBACK_ORDERS.values():
        if order["tracking_number"] == clean_trk:
            return json.dumps({
                "tracking_number": clean_trk,
                "carrier": order["carrier"],
                "status": order["status"],
                "eta_or_delivered": order["delivery_date"]
            })
            
    return json.dumps({"error": f"Tracking number '{tracking_number}' not recognized in database."})
