"""
mcp_server.py
--------------------------------------------------------------------------------
Local customer MCP (Model Context Protocol) server exposing SupportDesk customer
tools over streamable HTTP on 127.0.0.1:8001 (private network only, separate
from the FastAPI app on 8000).
All logs are directed to stderr so stdout stays clean.

Security:
  - customer_id is NEVER accepted as an LLM tool parameter.
  - Every tool validates X-Internal-Secret using secrets.compare_digest and
    reads customer_id, actor_username, actor_role, and thread_id strictly from
    the server-injected HTTP headers on Context.
--------------------------------------------------------------------------------
"""

import logging
import os
import secrets
import sys
from dataclasses import dataclass

from dotenv import load_dotenv
from mcp.server.fastmcp import Context, FastMCP

from src.auth import get_internal_mcp_secret
from src.tools.customer_tools import (
    apply_goodwill_coupon_impl,
    check_order_eligibility_impl,
    check_warranty_impl,
    escalate_to_human_impl,
    get_delivery_estimate_impl,
    get_invoice_impl,
    get_return_label_impl,
    reorder_item_impl,
    report_missing_item_impl,
    schedule_callback_impl,
    send_order_sms_update_impl,
    start_return_impl,
    track_return_impl,
    update_shipping_address_impl,
)
from src.services.integration_utils import mask_phone
from src.tools.order_tools import (
    cancel_order_impl,
    check_refund_status_impl,
    lookup_order_impl,
    track_shipment_impl,
)
from src.tools.help_tools import (
    get_faq_answer_impl,
    translate_message_impl,
)
from src.tools.policy_tools import search_policy as _search_policy_tool
from src.tools.product_tools import (
    check_stock_impl,
    compare_products_impl,
    product_info_impl,
    subscribe_back_in_stock_impl,
)
from src.tools.ticket_tools import (
    create_support_ticket_impl,
    lookup_ticket_impl,
)

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [MCP] %(levelname)s: %(message)s",
    stream=sys.stderr,
    force=True,
)
logger = logging.getLogger("supportdesk-mcp")

MCP_HOST = os.getenv("MCP_HOST", "127.0.0.1")
MCP_PORT = int(os.getenv("MCP_PORT", "8001"))

mcp = FastMCP("supportdesk-tools", host=MCP_HOST, port=MCP_PORT)


@dataclass(frozen=True)
class SessionContext:
    customer_id: str
    actor_username: str
    actor_role: str
    thread_id: str


def _extract_session_context(ctx: Context) -> SessionContext:
    """Validate internal API header secret and extract server-injected session identity."""
    request = getattr(getattr(ctx, "request_context", None), "request", None)
    headers = getattr(request, "headers", None)
    if headers is None:
        raise PermissionError("Access denied: missing MCP HTTP request context.")

    expected_secret = get_internal_mcp_secret()
    provided_secret = (headers.get("x-internal-secret") or "").strip()
    if not expected_secret or not provided_secret or not secrets.compare_digest(
        provided_secret.encode("utf-8"),
        expected_secret.encode("utf-8"),
    ):
        raise PermissionError("Access denied: invalid internal MCP authentication header.")

    customer_id = (headers.get("x-customer-id") or "").strip()
    if not customer_id:
        raise PermissionError("Access denied: missing session customer identity.")

    actor_username = (headers.get("x-actor-username") or "support").strip() or "support"
    actor_role = (headers.get("x-actor-role") or "support").strip() or "support"
    thread_id = (headers.get("x-thread-id") or "").strip()
    return SessionContext(
        customer_id=customer_id,
        actor_username=actor_username,
        actor_role=actor_role,
        thread_id=thread_id,
    )


@mcp.tool()
def lookup_order(order_id: str, ctx: Context) -> str:
    """
    Look up details of the authenticated customer's order by Order ID (e.g. 'ORD-101', 'ORD-104').
    Returns items, delivery status, total price, shipping address, and tracking number.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info("MCP tool called: lookup_order(order_id=%s, customer=%s)", order_id, session_ctx.customer_id)
    return lookup_order_impl(order_id=order_id, customer_id=session_ctx.customer_id)


@mcp.tool()
def track_shipment(tracking_number: str, ctx: Context) -> str:
    """
    Look up live shipment tracking details by tracking number (e.g. 'TRK-98765') for your own order.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info("MCP tool called: track_shipment(tracking_number=%s, customer=%s)", tracking_number, session_ctx.customer_id)
    return track_shipment_impl(tracking_number=tracking_number, customer_id=session_ctx.customer_id)


@mcp.tool()
def create_support_ticket(
    summary: str,
    priority: str = "Medium",
    category: str = "General",
    order_id: str | None = None,
    image_url: str | None = None,
    ctx: Context = None,
) -> str:
    """
    Create an official customer support ticket in the ticketing database.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: create_support_ticket(priority=%s, category=%s, order_id=%s, customer=%s)",
        priority,
        category,
        order_id,
        session_ctx.customer_id,
    )
    return create_support_ticket_impl(
        summary=summary,
        priority=priority,
        category=category,
        order_id=order_id,
        image_url=image_url,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def lookup_ticket(ticket_id: str, ctx: Context) -> str:
    """
    Look up status and details of an existing support ticket by Ticket ID (e.g. 'TICK-1234').
    """
    session_ctx = _extract_session_context(ctx)
    logger.info("MCP tool called: lookup_ticket(ticket_id=%s, customer=%s)", ticket_id, session_ctx.customer_id)
    return lookup_ticket_impl(ticket_id=ticket_id, customer_id=session_ctx.customer_id)


@mcp.tool()
def check_refund_status(order_id: str, ctx: Context) -> str:
    """
    Check the refund status for one of your orders by Order ID (e.g. 'ORD-101').
    """
    session_ctx = _extract_session_context(ctx)
    logger.info("MCP tool called: check_refund_status(order_id=%s, customer=%s)", order_id, session_ctx.customer_id)
    return check_refund_status_impl(order_id=order_id, customer_id=session_ctx.customer_id)


@mcp.tool()
def cancel_order(order_id: str, confirmed: bool = False, ctx: Context = None) -> str:
    """
    Cancel an unshipped ('Processing') order after the customer explicitly confirms.
    Call with confirmed=False first to verify eligibility and prompt for confirmation.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: cancel_order(order_id=%s, confirmed=%s, customer=%s)",
        order_id,
        confirmed,
        session_ctx.customer_id,
    )
    return cancel_order_impl(
        order_id=order_id,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def search_policy(query: str, ctx: Context) -> str:
    """
    Search store policies using natural language questions (returns, refunds, shipping, warranties).
    """
    _extract_session_context(ctx)
    logger.info("MCP tool called: search_policy(query=%s)", query)
    return _search_policy_tool.func(query=query)


@mcp.tool()
def update_shipping_address(
    order_id: str,
    street: str,
    city: str,
    state: str,
    postal_code: str,
    country: str = "USA",
    confirmed: bool = False,
    ctx: Context = None,
) -> str:
    """
    Update the shipping address of an unshipped ('Processing') order.
    Call with confirmed=False first to validate fields and request customer confirmation.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: update_shipping_address(order_id=%s, confirmed=%s, customer=%s)",
        order_id,
        confirmed,
        session_ctx.customer_id,
    )
    return update_shipping_address_impl(
        order_id=order_id,
        street=street,
        city=city,
        state=state,
        postal_code=postal_code,
        country=country,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def get_invoice(order_id: str, ctx: Context) -> str:
    """
    Get itemized invoice details and an owner-only PDF download link for one of your orders.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info("MCP tool called: get_invoice(order_id=%s, customer=%s)", order_id, session_ctx.customer_id)
    return get_invoice_impl(order_id=order_id, customer_id=session_ctx.customer_id)


@mcp.tool()
def start_return(order_id: str, reason: str, confirmed: bool = False, ctx: Context = None) -> str:
    """
    Start a return request and generate a return code for a Delivered order within 30 days.
    Call with confirmed=False first to verify eligibility and request confirmation.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: start_return(order_id=%s, confirmed=%s, customer=%s)",
        order_id,
        confirmed,
        session_ctx.customer_id,
    )
    return start_return_impl(
        order_id=order_id,
        reason=reason,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def get_delivery_estimate(order_id: str, ctx: Context) -> str:
    """
    Calculate the expected delivery date from order status and shipping carrier details.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info("MCP tool called: get_delivery_estimate(order_id=%s, customer=%s)", order_id, session_ctx.customer_id)
    return get_delivery_estimate_impl(order_id=order_id, customer_id=session_ctx.customer_id)


@mcp.tool()
def reorder_item(order_id: str, confirmed: bool = False, ctx: Context = None) -> str:
    """
    Place a new order repeating items from a past order after customer confirmation.
    Call with confirmed=False first to show order details and request confirmation.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: reorder_item(order_id=%s, confirmed=%s, customer=%s)",
        order_id,
        confirmed,
        session_ctx.customer_id,
    )
    return reorder_item_impl(
        order_id=order_id,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def apply_goodwill_coupon(
    order_id: str,
    reason: str,
    requested_amount: float = 10.0,
    confirmed: bool = False,
    ctx: Context = None,
) -> str:
    """
    Apply a goodwill coupon for a delayed or complaint order (max 1 per order; up to $20 auto-applied,
    higher amounts create a manager approval request). Ask the customer to confirm first.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: apply_goodwill_coupon(order_id=%s, amount=%s, confirmed=%s, customer=%s)",
        order_id,
        requested_amount,
        confirmed,
        session_ctx.customer_id,
    )
    return apply_goodwill_coupon_impl(
        order_id=order_id,
        reason=reason,
        requested_amount=requested_amount,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def escalate_to_human(
    summary: str,
    order_id: str | None = None,
    confirmed: bool = False,
    ctx: Context = None,
) -> str:
    """
    Escalate the chat to a human support specialist with a short AI summary after confirmation.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: escalate_to_human(order_id=%s, confirmed=%s, customer=%s)",
        order_id,
        confirmed,
        session_ctx.customer_id,
    )
    return escalate_to_human_impl(
        summary=summary,
        order_id=order_id,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        thread_id=session_ctx.thread_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def schedule_callback(
    date: str,
    time_slot: str,
    phone_number: str,
    topic: str,
    order_id: str | None = None,
    timezone: str = "UTC",
    confirmed: bool = False,
    ctx: Context = None,
) -> str:
    """
    Schedule a customer support callback via Google Calendar (mock mode by default).
    Date format: YYYY-MM-DD (today to +30 days). Time format: 24h HH:MM (09:00-18:00).
    Call with confirmed=False first to validate and ask the customer to confirm.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: schedule_callback(date=%s, time=%s, phone=%s, order_id=%s, confirmed=%s, customer=%s)",
        date,
        time_slot,
        mask_phone(phone_number),
        order_id,
        confirmed,
        session_ctx.customer_id,
    )
    return schedule_callback_impl(
        date=date,
        time_slot=time_slot,
        phone_number=phone_number,
        topic=topic,
        order_id=order_id,
        timezone=timezone,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def send_order_sms_update(
    order_id: str,
    phone_number: str,
    update_type: str = "order_status",
    confirmed: bool = False,
    ctx: Context = None,
) -> str:
    """
    Send an SMS order update notification (mock mode by default).
    update_type: 'order_status', 'delivery_update', 'opt_in', or 'refund_update'.
    Call with confirmed=False first to preview and ask the customer to confirm.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: send_order_sms_update(order_id=%s, type=%s, phone=%s, confirmed=%s, customer=%s)",
        order_id,
        update_type,
        mask_phone(phone_number),
        confirmed,
        session_ctx.customer_id,
    )
    return send_order_sms_update_impl(
        order_id=order_id,
        phone_number=phone_number,
        update_type=update_type,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def check_order_eligibility(order_id: str, ctx: Context = None) -> str:
    """
    Check whether an owned order can be returned, cancelled, or have its shipping address changed,
    along with clear reasons computed by server-side Python rules.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info("MCP tool called: check_order_eligibility(order_id=%s, customer=%s)", order_id, session_ctx.customer_id)
    return check_order_eligibility_impl(order_id=order_id, customer_id=session_ctx.customer_id)


@mcp.tool()
def check_warranty(order_id: str, item_name: str | None = None, ctx: Context = None) -> str:
    """
    Check warranty coverage and exact expiration date for an owned order (or a specific item inside it).
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: check_warranty(order_id=%s, item=%s, customer=%s)",
        order_id,
        item_name,
        session_ctx.customer_id,
    )
    return check_warranty_impl(order_id=order_id, item_name=item_name, customer_id=session_ctx.customer_id)


@mcp.tool()
def get_return_label(
    order_id: str,
    reason: str,
    confirmed: bool = False,
    ctx: Context = None,
) -> str:
    """
    Create or retrieve a return code and printable owner-only PDF return label for an eligible order.
    Call with confirmed=False first to verify eligibility and ask the customer to confirm.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: get_return_label(order_id=%s, confirmed=%s, customer=%s)",
        order_id,
        confirmed,
        session_ctx.customer_id,
    )
    return get_return_label_impl(
        order_id=order_id,
        reason=reason,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def track_return(return_code_or_order_id: str, ctx: Context = None) -> str:
    """
    Show the stage and progress timeline of an owned return (requested, label_created, picked_up, received, refunded).
    Accepts either a return code (e.g. 'RET-20001') or an order ID (e.g. 'ORD-109').
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: track_return(ref=%s, customer=%s)",
        return_code_or_order_id,
        session_ctx.customer_id,
    )
    return track_return_impl(return_code_or_order_id=return_code_or_order_id, customer_id=session_ctx.customer_id)


@mcp.tool()
def report_missing_item(
    order_id: str,
    item_name: str,
    notes: str = "",
    confirmed: bool = False,
    ctx: Context = None,
) -> str:
    """
    Start a missing-item claim for a delivered order. Verifies item_name against the order's actual items
    and routes a High-priority claim ticket to Manager review after explicit customer confirmation.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: report_missing_item(order_id=%s, item=%s, confirmed=%s, customer=%s)",
        order_id,
        item_name,
        confirmed,
        session_ctx.customer_id,
    )
    return report_missing_item_impl(
        order_id=order_id,
        item_name=item_name,
        notes=notes,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def product_info(product_query: str, ctx: Context = None) -> str:
    """
    Look up product size, price, warranty period, description, and stock availability by name or SKU.
    """
    _extract_session_context(ctx)
    logger.info("MCP tool called: product_info(query=%s)", product_query)
    return product_info_impl(product_query=product_query)


@mcp.tool()
def compare_products(product_a: str, product_b: str, ctx: Context = None) -> str:
    """
    Compare two products side by side and return a Markdown table for chat display.
    """
    _extract_session_context(ctx)
    logger.info("MCP tool called: compare_products(a=%s, b=%s)", product_a, product_b)
    return compare_products_impl(product_a=product_a, product_b=product_b)


@mcp.tool()
def check_stock(product_query: str, ctx: Context = None) -> str:
    """
    Check whether a product is in stock and its expected restock date (if known).
    """
    _extract_session_context(ctx)
    logger.info("MCP tool called: check_stock(query=%s)", product_query)
    return check_stock_impl(product_query=product_query)


@mcp.tool()
def subscribe_back_in_stock(
    product_query: str,
    confirmed: bool = False,
    ctx: Context = None,
) -> str:
    """
    Subscribe the logged-in customer to back-in-stock alerts for an out-of-stock product.
    Call with confirmed=False first to preview and ask the customer to confirm.
    """
    session_ctx = _extract_session_context(ctx)
    logger.info(
        "MCP tool called: subscribe_back_in_stock(query=%s, confirmed=%s, customer=%s)",
        product_query,
        confirmed,
        session_ctx.customer_id,
    )
    return subscribe_back_in_stock_impl(
        product_query=product_query,
        confirmed=confirmed,
        customer_id=session_ctx.customer_id,
        actor_username=session_ctx.actor_username,
        actor_role=session_ctx.actor_role,
    )


@mcp.tool()
def get_faq_answer(question: str, ctx: Context = None) -> str:
    """
    Answer a customer question from FAQ documents in the /faq folder.
    Explicitly says "I don't know" and offers to open a support ticket if nothing matches.
    """
    _extract_session_context(ctx)
    logger.info("MCP tool called: get_faq_answer(question=%s)", question[:80])
    return get_faq_answer_impl(question=question)


@mcp.tool()
def translate_message(text: str, target_language: str, ctx: Context = None) -> str:
    """
    Translate a customer-facing message into target_language (including Hindi), keeping
    order IDs, dollar amounts, dates, times, and PDF links unchanged. Policy and refund
    decisions always stay in English internally.
    """
    _extract_session_context(ctx)
    logger.info("MCP tool called: translate_message(lang=%s, len=%d)", target_language, len(text or ""))
    return translate_message_impl(text=text, target_language=target_language)


if __name__ == "__main__":
    logger.info("Starting SupportDesk Customer MCP server on http://%s:%d/mcp", MCP_HOST, MCP_PORT)
    mcp.run(transport="streamable-http")
