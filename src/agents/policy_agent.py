"""
src/agents/policy_agent.py
--------------------------------------------------------------------------------
CORE CONCEPT: Grounded Knowledge with Escalation Tooling

The Policy Agent provides authoritative answers to customer inquiries about:
- Return and exchange policies
- Warranty coverage
- Shipping guidelines and timelines

SHARED ESCALATION TOOL (Pattern 2):
If a customer requests an exception to company policy (e.g. extending return
window due to medical emergency) or wishes to dispute a policy rule,
the agent uses `create_support_ticket` to file a formal Policy Exemption ticket!
--------------------------------------------------------------------------------
"""

import json
from langgraph.prebuilt import create_react_agent
from src.config import get_llm
from src.state import AgentState
from src.tools.ticket_tools import create_support_ticket

POLICY_KNOWLEDGE_BASE = """
OFFICIAL COMPANY POLICIES:
1. RETURN POLICY:
   - Customers may return any eligible item within 30 days of the delivery date.
   - Items must be in original condition and include all packaging/accessories.
   - Opened software or intimate apparel cannot be returned.
   - Return shipping is free for damaged or defective items; standard returns have a $5 restocking fee deducted.

2. REFUND POLICY:
   - Once a return is received, refunds are processed within 3 to 5 business days to the original payment method.
   - For refunds under $50, instant automated approval is available if requested within 14 days of delivery.
   - Refunds of $50 or greater require supervisor/manager authorization.

3. WARRANTY COVERAGE:
   - All electronic hardware comes with a 1-year limited warranty against manufacturer defects.
   - Accidental damage (spills, drops) is not covered unless the customer purchased 'CarePlus Protection'.

4. SHIPPING & DELIVERY:
   - Standard shipping takes 3-5 business days. Express shipping takes 1-2 business days.
   - International shipping is available to select countries with applicable import duties.
"""

POLICY_SYSTEM_PROMPT = f"""You are the Policy Specialist for the customer service desk.
Your role is to explain store policies clearly and politely based on the verified knowledge base below:

{POLICY_KNOWLEDGE_BASE}

GUIDELINES:
- Stick strictly to the policies above. Do NOT make up false promises or give unauthorized verbal approvals.
- Quote return windows (e.g. 30 days) and refund requirements accurately.
- ESCALATION RULE: If a customer asks for an exception, special policy waiver, or requests a manager review
  (e.g., missed 30-day window due to illness/travel), use `create_support_ticket` with:
    * category: "Policy Exemption Request"
    * priority: "Medium"
  Always provide the created ticket ID and SLA resolution time in your final response!
"""

def policy_agent_node(state: AgentState) -> dict:
    """
    Executes the Policy Specialist ReAct agent with the shared ticketing tool.
    """
    llm = get_llm(temperature=0.0)
    tools = [create_support_ticket]
    
    agent = create_react_agent(
        model=llm,
        tools=tools,
        prompt=POLICY_SYSTEM_PROMPT
    )
    
    result = agent.invoke({"messages": state["messages"]})
    latest_response = result["messages"][-1]
    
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
