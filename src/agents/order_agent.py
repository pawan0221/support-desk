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
from langchain_core.messages import HumanMessage, AIMessage, SystemMessage
from langgraph.prebuilt import create_react_agent
from src.config import get_llm
from src.tools.order_tools import lookup_order, track_shipment
from src.tools.ticket_tools import create_support_ticket
from src.state import AgentState

ORDER_AGENT_PROMPT = """You are the Order & Logistics Specialist for the customer service desk.
You have access to tools to look up order details, live shipment tracking, and file support tickets.

TOOLS AVAILABLE:
1. `lookup_order(order_id)`: Look up items, pricing, delivery date, and order status.
2. `track_shipment(tracking_number)`: Look up live courier tracking.
3. `create_support_ticket(summary, priority, category)`: File an official ticket in PostgreSQL.

GUIDELINES:
- When a customer asks about an order, check details with `lookup_order`.
- If tracking is requested or relevant, check `track_shipment`.
- ESCALATION RULE: If the customer reports that a shipment is lost, severely delayed,
  missing items, damaged by courier, or asks for an investigation, DO NOT leave them stranded.
  Immediately use `create_support_ticket` with:
    * category: "Shipping / Lost Package" or "Damaged Goods"
    * priority: "High" if damaged/missing, "Medium" for tracking delays
  Always give the customer their created ticket ID and SLA resolution time!
"""

def order_agent_node(state: AgentState) -> dict:
    """
    Executes the Order Specialist ReAct agent with lookup and ticketing tools.
    """
    llm = get_llm(temperature=0.0)
    tools = [lookup_order, track_shipment, create_support_ticket]
    
    agent = create_react_agent(
        model=llm,
        tools=tools,
        prompt=ORDER_AGENT_PROMPT
    )
    
    result = agent.invoke({"messages": state["messages"]})
    latest_response = result["messages"][-1]
    
    # Check if a support ticket was created during tool execution
    extracted_ticket_id = state.get("ticket_id")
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
