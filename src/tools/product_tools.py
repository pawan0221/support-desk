"""
src/tools/product_tools.py
--------------------------------------------------------------------------------
Phase 2 Product MCP Tool implementations:
  - product_info:             size, price, warranty, description, stock
  - compare_products:         side-by-side comparison returned as a Markdown table
  - check_stock:              availability count and restock date (if known)
  - subscribe_back_in_stock:  confirmation-gated stock alert with rate limit & audit log
--------------------------------------------------------------------------------
"""

from __future__ import annotations

import json
import random
from typing import Optional

from src.database import ProductCatalog, StockSubscription, get_db, write_audit_log
from src.services.integration_utils import check_rate_limit

STOCK_SUB_RATE_LIMIT_MAX = 10
STOCK_SUB_RATE_LIMIT_WINDOW_SECONDS = 3600


def _find_product(session, query: str) -> tuple[Optional[ProductCatalog], Optional[str]]:
    clean_q = (query or "").strip()
    if not clean_q:
        return None, "Product name or SKU is required."

    all_products = session.query(ProductCatalog).order_by(ProductCatalog.sku.asc()).all()
    q_lower = clean_q.lower()

    for p in all_products:
        if p.sku.lower() == q_lower or p.name.lower() == q_lower:
            return p, None

    matches = [p for p in all_products if q_lower in p.name.lower() or q_lower in p.sku.lower()]
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        names = ", ".join(f"{m.name} ({m.sku})" for m in matches)
        return None, f"Multiple products match '{clean_q}': {names}. Please be more specific."

    catalog_names = ", ".join(f"{p.name} ({p.sku})" for p in all_products)
    return None, f"Product '{clean_q}' was not found. Available products: {catalog_names}."


def product_info_impl(product_query: str) -> str:
    """Return full product details (size, price, warranty, description, and stock)."""
    with get_db() as session:
        product, err = _find_product(session, product_query)
        if err:
            return json.dumps({"found": False, "error": err})
        return json.dumps({"found": True, **product.to_dict()})


def compare_products_impl(product_a: str, product_b: str) -> str:
    """Compare two products side by side and return a Markdown table for chat display."""
    with get_db() as session:
        pa, err_a = _find_product(session, product_a)
        if err_a:
            return json.dumps({"compared": False, "error": err_a})
        pb, err_b = _find_product(session, product_b)
        if err_b:
            return json.dumps({"compared": False, "error": err_b})

        if pa.sku == pb.sku:
            return json.dumps({
                "compared": False,
                "error": f"Please pick two different products to compare (both matched {pa.name}).",
            })

        da, db = pa.to_dict(), pb.to_dict()
        avail_a = f"In Stock ({da['stock_qty']})" if da["in_stock"] else "Out of Stock"
        avail_b = f"In Stock ({db['stock_qty']})" if db["in_stock"] else "Out of Stock"
        restock_a = da["restock_date"] or ("N/A" if da["in_stock"] else "Unknown")
        restock_b = db["restock_date"] or ("N/A" if db["in_stock"] else "Unknown")

        table = "\n".join([
            f"| Feature | {da['name']} | {db['name']} |",
            "| --- | --- | --- |",
            f"| SKU | {da['sku']} | {db['sku']} |",
            f"| Category | {da['category']} | {db['category']} |",
            f"| Price | ${da['price']:.2f} | ${db['price']:.2f} |",
            f"| Size | {da['size']} | {db['size']} |",
            f"| Warranty | {da['warranty_months']} months | {db['warranty_months']} months |",
            f"| Availability | {avail_a} | {avail_b} |",
            f"| Restock Date | {restock_a} | {restock_b} |",
        ])

        return json.dumps({
            "compared": True,
            "product_a": da,
            "product_b": db,
            "markdown_table": table,
        })


def check_stock_impl(product_query: str) -> str:
    """Return whether a product is in stock and its expected restock date (if known)."""
    with get_db() as session:
        product, err = _find_product(session, product_query)
        if err:
            return json.dumps({"found": False, "error": err})

        data = product.to_dict()
        if data["in_stock"]:
            summary = f"{data['name']} ({data['sku']}) is in stock ({data['stock_qty']} available)."
        elif data["restock_date"]:
            summary = (
                f"{data['name']} ({data['sku']}) is currently out of stock. "
                f"Expected restock date: {data['restock_date']}."
            )
        else:
            summary = (
                f"{data['name']} ({data['sku']}) is currently out of stock. "
                "Restock date is currently unknown."
            )

        return json.dumps({
            "found": True,
            "sku": data["sku"],
            "name": data["name"],
            "in_stock": data["in_stock"],
            "stock_qty": data["stock_qty"],
            "restock_date": data["restock_date"],
            "summary": summary,
        })


def subscribe_back_in_stock_impl(
    product_query: str,
    confirmed: bool = False,
    *,
    customer_id: str,
    actor_username: str = "support",
    actor_role: str = "support",
) -> str:
    """
    Save a back-in-stock alert for an out-of-stock product after customer confirmation.
    Enforces duplicate check, per-customer rate limit, and audit logging.
    """
    with get_db() as session:
        product, err = _find_product(session, product_query)
        if err:
            return json.dumps({"subscribed": False, "error": err})

        if (product.stock_qty or 0) > 0:
            return json.dumps({
                "subscribed": False,
                "sku": product.sku,
                "name": product.name,
                "in_stock": True,
                "stock_qty": product.stock_qty,
                "error": (
                    f"{product.name} ({product.sku}) is already in stock ({product.stock_qty} available), "
                    "so no back-in-stock alert is needed."
                ),
            })

        existing = (
            session.query(StockSubscription)
            .filter(
                StockSubscription.customer_id == customer_id,
                StockSubscription.sku == product.sku,
                StockSubscription.status == "Active",
            )
            .first()
        )
        if existing:
            return json.dumps({
                "subscribed": False,
                "subscription_id": existing.subscription_id,
                "sku": product.sku,
                "name": product.name,
                "error": (
                    f"You already have an active back-in-stock alert ({existing.subscription_id}) "
                    f"for {product.name}."
                ),
            })

        if not confirmed:
            return json.dumps({
                "subscribed": False,
                "confirmation_required": True,
                "sku": product.sku,
                "name": product.name,
                "restock_date": product.restock_date,
                "message": (
                    f"Ready to subscribe you to back-in-stock alerts for {product.name} ({product.sku})"
                    + (f" (expected restock: {product.restock_date}). " if product.restock_date else ". ")
                    + "Ask the customer to confirm before saving the alert."
                ),
            })

        allowed, retry_after = check_rate_limit(
            customer_id,
            "subscribe_back_in_stock",
            max_calls=STOCK_SUB_RATE_LIMIT_MAX,
            window_seconds=STOCK_SUB_RATE_LIMIT_WINDOW_SECONDS,
        )
        if not allowed:
            return json.dumps({
                "subscribed": False,
                "rate_limited": True,
                "retry_after_seconds": retry_after,
                "error": f"Stock-alert rate limit reached. Please try again in {retry_after}s.",
            })

        sub_id = f"SUB-{random.randint(10000, 99999)}"
        sub = StockSubscription(
            subscription_id=sub_id,
            customer_id=customer_id,
            sku=product.sku,
            product_name=product.name,
            status="Active",
        )
        session.add(sub)
        write_audit_log(
            session,
            actor_username=actor_username,
            actor_role=actor_role,
            customer_id=customer_id,
            action="subscribe_back_in_stock",
            target_type="stock_subscription",
            target_id=sub_id,
            details=f"SKU={product.sku}, Product={product.name}",
        )
        return json.dumps({
            "subscribed": True,
            "subscription_id": sub_id,
            "sku": product.sku,
            "name": product.name,
            "restock_date": product.restock_date,
            "status": "Active",
            "message": (
                f"Alert {sub_id} saved! We will notify you by email (if configured) or right here in chat "
                f"as soon as {product.name} is back in stock."
            ),
        })
