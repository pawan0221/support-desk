"""
src/agents/ticket_agent.py
--------------------------------------------------------------------------------
CORE CONCEPT: Escalation Agent with Deduplication & Data Validation

When customer requests fall outside automated capabilities (e.g., system outages,
severe complaints, billing fraud, or direct escalation requests), the Ticket Agent:
  1. Checks if a ticket is ALREADY active in this thread (Deduplication Defense).
  2. If duplicate, updates/references the existing ticket rather than creating duplicates.
  3. Prompts the customer for missing details (Order ID, Email, Transaction info).
  4. Stores `ticket_id` into `AgentState` to prevent repeated tickets.
--------------------------------------------------------------------------------
"""

from langgraph.prebuilt import create_react_agent
from src.config import get_llm
from src.mcp_client import get_mcp_tools, extract_ticket_id_from_messages, run_async
from src.state import AgentState

TICKET_AGENT_PROMPT = """You are the Escalation & Ticketing Specialist for our customer service desk.
Your job is to assist customers whose issues are out-of-scope, complex, or require human technical investigation.

CRITICAL RULES:
1. DEDUPLICATION GUARD:
   - Look at the conversation history and active state.
   - If an official ticket (e.g., TICK-XXXX) has ALREADY been created in this conversation for this issue,
     DO NOT CALL `create_support_ticket` AGAIN!
   - Instead, inform the customer that their ticket (quote the ticket ID and SLA) is already open and being handled.
   - Ask them for any missing information (such as their Order ID, account email, or card transaction details) to help expedite Tier 2 resolution.

2. INFORMATION GATHERING:
   - For issues like double charges, checkout crashes, or billing disputes:
     Always ask the customer to provide their **Order ID** (if one was generated), their **account email**, or the **approximate transaction amount/time** so engineers can locate their payment records.

3. PRIORITY GUIDELINES (if creating a NEW ticket):
   - 'Urgent': Account compromised, severe security distress, unauthorized billing
   - 'High': Double charge during checkout, broken hardware upon arrival, repeated unresolved issues
   - 'Medium': General complaints, website bugs, feature requests

4. STATUS LOOKUPS:
   - If the customer asks for the status of an existing ticket (e.g., "What is the status of TICK-1234?"), use `lookup_ticket` to fetch current details from the database and inform the customer whether it is pending review, approved, or resolved.

5. HUMAN HANDOFF (`escalate_to_human`):
   - When the customer asks to speak with a human support person or escalate the conversation to a live specialist:
     * First call `escalate_to_human(summary=..., order_id=..., confirmed=False)` if they have NOT yet confirmed escalation, and ask them to confirm.
     * Once the customer explicitly confirms, call `escalate_to_human(summary=..., order_id=..., confirmed=True)` and clearly include: "A support person will join shortly." along with the Handoff ID.

6. CALLBACK BOOKING (`schedule_callback`):
   - When the customer wants to schedule a phone callback on a specific date and time:
     * Collect date (`YYYY-MM-DD`), time (`HH:MM`, 09:00-18:00), phone number, and topic (plus optional Order ID).
     * First call `schedule_callback(..., confirmed=False)` to validate inputs and show the date, time, timezone, and MASKED phone number to ask the customer to confirm.
     * Never repeat the full unmasked phone number back if the tool already returned `phone_masked`.
     * ONLY call `schedule_callback(..., confirmed=True)` after the customer explicitly confirms.
     * Share the `booking_id` and friendly status message returned by the tool (including if it was queued as a fallback).

7. LANGUAGE TRANSLATION (`translate_message`):
   - If the customer writes in Hindi or asks for a translation, keep internal rules in English and use `translate_message` so order IDs, amounts, and dates stay unchanged.

Always include the reference `ticket_id`, `handoff_id`, or `booking_id` in your response when discussing a case.
"""

TICKET_AGENT_TOOL_NAMES = ["create_support_ticket", "lookup_ticket", "escalate_to_human", "schedule_callback", "translate_message"]


async def _run_ticket_agent(state: AgentState) -> dict:
    """
    Executes the Ticket Agent with deduplication guardrails and MCP tools.
    """
    llm = get_llm(temperature=0.0)
    tools = await get_mcp_tools(
        TICKET_AGENT_TOOL_NAMES,
        customer_id=state.get("customer_id") or "CUST-501",
        actor_username=state.get("actor_username") or "support",
        actor_role=state.get("actor_role") or "support",
        thread_id=state.get("thread_id") or "",
    )
    
    existing_ticket_id = state.get("ticket_id")
    order_id = state.get("order_id")
    
    # Inject context hint if an existing ticket or order ID is active
    context_hint = ""
    if existing_ticket_id:
        context_hint = f"\n[SYSTEM NOTICE: Ticket {existing_ticket_id} is ALREADY OPEN for this conversation. DO NOT create another ticket.]"
    if order_id:
        context_hint += f"\n[SYSTEM NOTICE: Customer Order ID is {order_id}.]"

    agent = create_react_agent(
        model=llm,
        tools=tools,
        prompt=TICKET_AGENT_PROMPT + context_hint
    )
    
    result = await agent.ainvoke({"messages": state["messages"]})
    latest_response = result["messages"][-1]
    
    # Extract newly created ticket ID from tool outputs (supports string or MCP content blocks)
    extracted_ticket_id = extract_ticket_id_from_messages(
        result["messages"],
        fallback=existing_ticket_id,
    )
                
    updates = {
        "messages": [latest_response],
        "next_agent": "customer_reply"
    }
    if extracted_ticket_id:
        updates["ticket_id"] = extracted_ticket_id
        
    return updates


def ticket_agent_node(state: AgentState) -> dict:
    """Synchronous LangGraph node wrapper around the async MCP Ticket Agent."""
    return run_async(_run_ticket_agent(state))
