"""
src/agents/supervisor.py
--------------------------------------------------------------------------------
CORE CONCEPT: The Supervisor (Hierarchical Routing with Structured Output)

In multi-agent systems, the Supervisor acts as a traffic controller (router).
Uses Pydantic structured output with field validation to prevent 'null' string leaks.
--------------------------------------------------------------------------------
"""

from typing import Literal
from pydantic import BaseModel, Field, field_validator
from langchain_core.prompts import ChatPromptTemplate
from src.config import get_llm
from src.state import AgentState

# Pydantic schema for structured routing decision
class SubIntent(BaseModel):
    agent: Literal["order_agent", "policy_agent", "refund_agent", "ticket_agent"] = Field(
        description="The specialist agent best equipped to handle this sub-request."
    )
    sub_query: str = Field(
        description="Focused version of this single request for that specialist agent."
    )
    order_id: str | None = Field(
        default=None,
        description="Order ID relevant to this sub-request (e.g. ORD-101). Must be null/None if none."
    )

    @field_validator("order_id", mode="before")
    @classmethod
    def clean_sub_order_id(cls, v):
        if v and str(v).strip().lower() in ["null", "none", "n/a", "undefined", "unknown", ""]:
            return None
        return v


class RouteDecision(BaseModel):
    next_agent: Literal["order_agent", "policy_agent", "refund_agent", "ticket_agent"] = Field(
        description="Primary specialist agent best equipped to handle the customer's request."
    )
    reasoning: str = Field(
        description="Brief explanation of why these agent(s) were selected."
    )
    extracted_order_id: str | None = Field(
        default=None,
        description="Any explicit Order ID mentioned by the customer (e.g. ORD-101). Must be null/None if no order ID is specified."
    )
    intents: list[SubIntent] = Field(
        default_factory=list,
        description="List of distinct intents in the customer message. Emit 1 item for a single request, or multiple items if the customer asked multiple distinct things."
    )

    @field_validator("extracted_order_id", mode="before")
    @classmethod
    def clean_order_id(cls, v):
        if v and str(v).strip().lower() in ["null", "none", "n/a", "undefined", "unknown", ""]:
            return None
        return v

SUPERVISOR_SYSTEM_PROMPT = """You are the Supervisor for an enterprise customer service desk.
Your job is to analyze the conversation and route the customer's request to the appropriate specialist agent(s):

SPECIALIST AGENTS:
1. 'policy_agent':
   - Use when the customer asks general or procedural questions about HOW things work:
     * "How can I return my order?"
     * "What is your return policy?"
     * "How long do I have to return an item?"
     * "What is your warranty for electronics?"
     * "Do you ship internationally?"
     * "What is the price and size of the Ergonomic Mechanical Keyboard?"
     * "Compare the Mechanical Keyboard and Wireless Mouse"
     * "Is the Portable SSD 1TB in stock? When will it restock?"
     * "Notify me when the Headphones are back in stock"
     * FAQ questions ("What are your office hours?", "What carriers do you use?")
     * Requests to translate a message or reply in Hindi (keep refund and policy decisions strictly in English internally)

2. 'order_agent':
   - Use when the customer asks about existing order status, shipment tracking, delivery estimates/ETAs,
     updating a shipping address, getting an order invoice/PDF receipt, starting a return for a return code/label,
     reordering a past order, requesting a goodwill coupon for a delay or complaint,
     cancelling an unshipped order (or confirming cancellation), or checking the status of an existing refund:
     * "Where is my order ORD-101?"
     * "When will ORD-106 arrive?" / "What is the delivery estimate for ORD-104?"
     * "Update my shipping address for ORD-104"
     * "Send me the invoice for ORD-101"
     * "Start a return for ORD-105" / "Generate a return code for ORD-105"
     * "Can I return or cancel ORD-104?" / "Is ORD-107 eligible for a return?"
     * "Is my keyboard in ORD-101 still under warranty?" / "Check warranty for ORD-108"
     * "Give me a return label PDF for ORD-105"
     * "Track my return RET-20001" / "What stage is my return for ORD-109?"
     * "The HDMI cable is missing from my delivered order ORD-112" / "Report a missing item"
     * "Reorder ORD-101"
     * "Apply a $15 goodwill coupon for delayed order ORD-106"
     * "Text me an SMS update for order ORD-106" / "Send delivery SMS for ORD-101"
     * "Cancel my order ORD-104" / "Yes, please cancel it"
     * "What is the status of my refund for ORD-103?"

3. 'refund_agent':
   - Use when the customer explicitly wants a monetary REFUND processed for a specific purchase (or sends damaged-item photos for a refund):
     * "I want a refund for ORD-101"
     * "My keyboard is broken, refund my money"
     * "Refund my order ORD-103"

4. 'ticket_agent':
   - Use when the customer's request is an out-of-scope escalation, formal complaint, website bug,
     asks to speak with / escalate to a human support specialist, wants to schedule a phone callback,
     or asks about an existing support ticket status:
     * "Your website crashed and charged me twice"
     * "Open a support ticket for me"
     * "Let me speak to a human support person" / "Escalate this to a human"
     * "Schedule a callback for tomorrow at 14:00" / "Book a phone call with support"
     * "What is the status of ticket TICK-1234?"
     * "Check on my ticket TICK-5678"

MULTI-INTENT RULE:
- If the customer's latest message contains multiple distinct requests (for example, "Where is ORD-102 and what is your return policy?" or "What is your warranty and refund ORD-101"), populate `intents` with one `SubIntent` per distinct specialist agent needed, giving each its own clear `sub_query` and relevant `order_id`.
- If the message has only ONE intent, put 1 item in `intents` matching `next_agent`.
- CRITICAL: If the customer asks general procedural questions like "How can I return my order?" or "How do returns work?", route to 'policy_agent'.
"""

def supervisor_node(state: AgentState) -> dict:
    """
    Supervisor node function.
    Reads `state["messages"]`, invokes LLM with structured output,
    and returns state update with `next_agent` (or `multi_intent_dispatch`).
    """
    llm = get_llm(temperature=0.0)
    structured_router = llm.with_structured_output(RouteDecision)
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", SUPERVISOR_SYSTEM_PROMPT),
        *state["messages"]
    ])
    
    decision: RouteDecision = structured_router.invoke(prompt.format_messages())

    # Deduplicate intents by target agent while preserving order
    deduped_by_agent: dict[str, dict] = {}
    for item in decision.intents:
        if item.agent in deduped_by_agent:
            existing = deduped_by_agent[item.agent]
            existing["sub_query"] = f"{existing['sub_query']}; {item.sub_query}"
            if not existing["order_id"] and item.order_id:
                existing["order_id"] = item.order_id
        else:
            deduped_by_agent[item.agent] = {
                "agent": item.agent,
                "sub_query": item.sub_query,
                "order_id": item.order_id,
            }
    deduped_intents = list(deduped_by_agent.values())

    updates: dict = {
        "agent_outputs": {},
        "pending_refund_in_multi": False,
    }

    if len(deduped_intents) >= 2:
        updates["next_agent"] = "multi_intent_dispatch"
        updates["intents"] = deduped_intents

        preferred_order_id = None
        for item in deduped_intents:
            if item["agent"] == "refund_agent" and item.get("order_id"):
                preferred_order_id = item["order_id"]
                break
        if not preferred_order_id:
            preferred_order_id = decision.extracted_order_id or next(
                (item["order_id"] for item in deduped_intents if item.get("order_id")),
                None,
            )
        if preferred_order_id:
            updates["order_id"] = preferred_order_id
    else:
        target = deduped_intents[0]["agent"] if deduped_intents else decision.next_agent
        updates["next_agent"] = target
        updates["intents"] = deduped_intents or [
            {
                "agent": target,
                "sub_query": state["messages"][-1].content if state.get("messages") else "",
                "order_id": decision.extracted_order_id,
            }
        ]
        order_id = (
            deduped_intents[0].get("order_id") if deduped_intents else None
        ) or decision.extracted_order_id
        if order_id:
            updates["order_id"] = order_id

    return updates
