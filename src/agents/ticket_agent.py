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

import json
from langchain_core.messages import AIMessage
from langgraph.prebuilt import create_react_agent
from src.config import get_llm
from src.tools.ticket_tools import create_support_ticket, lookup_ticket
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

Always include the reference `ticket_id` in your response when discussing a case.
"""

def ticket_agent_node(state: AgentState) -> dict:
    """
    Executes the Ticket Agent with deduplication guardrails and state persistence.
    """
    llm = get_llm(temperature=0.0)
    tools = [create_support_ticket, lookup_ticket]
    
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
    
    result = agent.invoke({"messages": state["messages"]})
    latest_response = result["messages"][-1]
    
    # Extract newly created ticket ID from tool outputs if any
    extracted_ticket_id = existing_ticket_id
    for msg in result["messages"]:
        if hasattr(msg, "name") and msg.name == "create_support_ticket":
            try:
                ticket_info = json.loads(msg.content)
                extracted_ticket_id = ticket_info.get("ticket_id")
            except Exception:
                pass
                
    updates = {
        "messages": [latest_response],
        "next_agent": "customer_reply"
    }
    if extracted_ticket_id:
        updates["ticket_id"] = extracted_ticket_id
        
    return updates
