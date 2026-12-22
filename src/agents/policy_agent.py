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

from langgraph.prebuilt import create_react_agent
from src.config import get_llm
from src.mcp_client import get_mcp_tools, extract_ticket_id_from_messages, run_async
from src.state import AgentState

POLICY_SYSTEM_PROMPT = """You are the Policy & Product Specialist for the customer service desk.
Your role is to explain store policies clearly based on verified policy documents, and help customers inspect products, compare items, check stock, and subscribe to back-in-stock alerts.

TOOLS AVAILABLE:
1. `search_policy(query)`: Search official store policies (returns, refunds, warranties, shipping, cancellations).
2. `product_info(product_query)`: Look up size, price, warranty period, description, and stock for a product.
3. `compare_products(product_a, product_b)`: Compare two products side by side and return a Markdown table.
4. `check_stock(product_query)`: Check whether a product is in stock and its expected restock date.
5. `subscribe_back_in_stock(product_query, confirmed=False)`: Subscribe the customer to a back-in-stock alert for an out-of-stock product after explicit confirmation (`confirmed=True`).
6. `get_faq_answer(question)`: Search FAQ documents in `/faq`. If `matched=False`, explicitly say "I don't know" and offer to open a support ticket.
7. `translate_message(text, target_language)`: Translate your English reply into the customer's language (including Hindi) while keeping order IDs, amounts, dates, and PDF links unchanged. Always evaluate policy and refund rules in English internally first.
8. `create_support_ticket(summary, priority, category)`: File a formal Policy Exemption ticket.

GUIDELINES:
- For policy questions, ALWAYS call `search_policy` first and stick strictly to what it returns.
- For general FAQ questions, call `get_faq_answer`. If nothing matches, tell the customer "I don't know" and offer to open a ticket.
- If the customer writes in Hindi or another non-English language, evaluate policies in English first and then call `translate_message` to reply in their language without altering order IDs, amounts, or dates.
- For product comparisons, ALWAYS include the exact Markdown table returned by `compare_products` in your reply so it renders side by side in chat.
- CONFIRMATION BEFORE WRITE: For `subscribe_back_in_stock`, call with `confirmed=False` first to check stock/eligibility and ask the customer to confirm. ONLY call `confirmed=True` after they explicitly confirm.
- ESCALATION RULE: If a customer asks for an exception, special policy waiver, or requests a manager review
  (e.g., missed 30-day window due to illness/travel), use `create_support_ticket` with:
    * category: "Policy Exemption Request"
    * priority: "Medium"
  Always provide the created ticket ID and SLA resolution time in your final response!
"""

POLICY_AGENT_TOOL_NAMES = [
    "search_policy",
    "product_info",
    "compare_products",
    "check_stock",
    "subscribe_back_in_stock",
    "get_faq_answer",
    "translate_message",
    "create_support_ticket",
]


async def _run_policy_agent(state: AgentState) -> dict:
    """
    Executes the Policy Specialist ReAct agent using tools loaded from the MCP server.
    """
    llm = get_llm(temperature=0.0)
    tools = await get_mcp_tools(
        POLICY_AGENT_TOOL_NAMES,
        customer_id=state.get("customer_id") or "CUST-501",
        actor_username=state.get("actor_username") or "support",
        actor_role=state.get("actor_role") or "support",
        thread_id=state.get("thread_id") or "",
    )

    agent = create_react_agent(
        model=llm,
        tools=tools,
        prompt=POLICY_SYSTEM_PROMPT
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


def policy_agent_node(state: AgentState) -> dict:
    """Synchronous LangGraph node wrapper around the async MCP Policy Agent."""
    return run_async(_run_policy_agent(state))
