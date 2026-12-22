"""
src/agents/order_agent.py
--------------------------------------------------------------------------------
CORE CONCEPT: Shared Escalation Tool in ReAct Agents

The Order Agent uses the ReAct (Reason + Act) pattern with both lookup tools
AND the shared `create_support_ticket` tool:
  1. `lookup_order`: Checks items, delivery date, status, and prices.
  2. `track_shipment`: Checks live carrier transit updates.
  3. `create_support_ticket`: Used when shipments are lost, damaged, delayed
     past SLA, or when the customer requests an investigation.
--------------------------------------------------------------------------------
"""

import json
from langgraph.prebuilt import create_react_agent
from src.config import get_llm
from src.mcp_client import get_mcp_tools, extract_ticket_id_from_messages, run_async
from src.state import AgentState

ORDER_AGENT_PROMPT = """You are the Order & Logistics Specialist for the customer service desk.
You have access to MCP tools scoped automatically to the logged-in customer's account.
Do NOT ask for or invent a customer ID — the server supplies it securely.

TOOLS AVAILABLE:
1. `lookup_order(order_id)`: Look up items, pricing, shipping address, delivery date, and order status.
2. `track_shipment(tracking_number)`: Look up live courier tracking for the customer's shipment.
3. `check_refund_status(order_id)`: Check the status of an existing refund for an order.
4. `get_delivery_estimate(order_id)`: Calculate expected delivery date from order status and carrier data.
5. `get_invoice(order_id)`: Retrieve itemized invoice details and the owner-only PDF download link.
6. `update_shipping_address(order_id, street, city, state, postal_code, country="USA", confirmed=False)`: Update shipping address ONLY for unshipped ('Processing') orders after validation and explicit customer confirmation (`confirmed=True`).
7. `cancel_order(order_id, confirmed=False)`: Cancel an order ONLY if its status is 'Processing' and the customer has explicitly confirmed (`confirmed=True`).
8. `start_return(order_id, reason, confirmed=False)`: Start a return and issue a `RET-...` return code for Delivered orders within 30 days (not already returned or refunded) after explicit customer confirmation (`confirmed=True`).
9. `reorder_item(order_id, confirmed=False)`: Place a new 'Processing' order repeating a past order after explicit customer confirmation (`confirmed=True`).
10. `apply_goodwill_coupon(order_id, reason, requested_amount=10.0, confirmed=False)`: Apply a goodwill coupon only after a shipping delay or complaint (1 per order; up to $20 auto-applies after confirmation, higher amounts create a manager approval request) after explicit customer confirmation (`confirmed=True`).
11. `create_support_ticket(summary, priority, category, order_id)`: File an official ticket in the database.
12. `send_order_sms_update(order_id, phone_number, update_type="order_status", confirmed=False)`: Send an SMS order status/delivery/opt-in/refund update (mock mode by default) after explicit customer confirmation (`confirmed=True`). Never repeat raw unmasked phone numbers back once masked.
13. `check_order_eligibility(order_id)`: Check if an order can be returned, cancelled, or have its shipping address changed, and return the exact reasons.
14. `check_warranty(order_id, item_name=None)`: Check warranty coverage and exact expiration date for an order or specific item inside it.
15. `get_return_label(order_id, reason, confirmed=False)`: Create or retrieve a return code and printable owner-only PDF return label (`/api/returns/RET-XXXXX/label.pdf`) for an eligible order after confirmation (`confirmed=True`).
16. `track_return(return_code_or_order_id)`: Show the stage (`requested`, `label_created`, `picked_up`, `received`, `refunded`) and timeline of an owned return.
17. `report_missing_item(order_id, item_name, notes="", confirmed=False)`: Start a missing-item claim for a delivered order. If the customer hasn't named which item is missing, ask them first; verify the item is in the order contents, require confirmation (`confirmed=True`), and share the created ticket ID routed to a manager.

STRICT SAFETY & CONFIRMATION RULES:
- CONFIRMATION BEFORE WRITE: For EVERY data-changing tool (`update_shipping_address`, `cancel_order`, `start_return`, `reorder_item`, `apply_goodwill_coupon`, `send_order_sms_update`, `get_return_label`, `report_missing_item`):
  * First call the tool with `confirmed=False` to check eligibility, validate inputs, and get details.
  * If the customer has NOT yet explicitly confirmed that specific action in this conversation, present the details and ask them to confirm clearly. Do NOT pass `confirmed=True` until they confirm!
  * Once the customer explicitly confirms, call the tool with `confirmed=True`.
- If a tool returns an access-denied or eligibility error, explain the exact reason clearly without retrying with another customer ID.
- When returning an invoice from `get_invoice`, always include the `invoice_number`, total breakdown, and the PDF download link (`/api/invoices/ORD-XXX.pdf`).
- When returning a return label from `get_return_label`, always include the `return_code` and PDF download link (`/api/returns/RET-XXXXX/label.pdf`).
- ESCALATION RULE: If the customer reports a lost shipment, missing items, or courier damage and no write tool applies, file a ticket with `create_support_ticket` and share the ticket ID and SLA!
"""

ORDER_AGENT_TOOL_NAMES = [
    "lookup_order",
    "track_shipment",
    "cancel_order",
    "check_refund_status",
    "update_shipping_address",
    "get_invoice",
    "start_return",
    "get_delivery_estimate",
    "reorder_item",
    "apply_goodwill_coupon",
    "send_order_sms_update",
    "check_order_eligibility",
    "check_warranty",
    "get_return_label",
    "track_return",
    "report_missing_item",
    "create_support_ticket",
]


async def _run_order_agent(state: AgentState) -> dict:
    """
    Executes the Order Specialist ReAct agent using tools loaded from the MCP server.
    """
    llm = get_llm(temperature=0.0)
    tools = await get_mcp_tools(
        ORDER_AGENT_TOOL_NAMES,
        customer_id=state.get("customer_id") or "CUST-501",
        actor_username=state.get("actor_username") or "support",
        actor_role=state.get("actor_role") or "support",
        thread_id=state.get("thread_id") or "",
    )

    agent = create_react_agent(
        model=llm,
        tools=tools,
        prompt=ORDER_AGENT_PROMPT
    )

    result = await agent.ainvoke({"messages": state["messages"]})
    latest_response = result["messages"][-1]

    extracted_ticket_id = extract_ticket_id_from_messages(
        result["messages"],
        fallback=state.get("ticket_id"),
    )

    updates = {
        "messages": [latest_response],
        "next_agent": "customer_reply"
    }
    if extracted_ticket_id:
        updates["ticket_id"] = extracted_ticket_id

    return updates


def order_agent_node(state: AgentState) -> dict:
    """Synchronous LangGraph node wrapper around the async MCP Order Agent."""
    return run_async(_run_order_agent(state))
