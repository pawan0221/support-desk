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
class RouteDecision(BaseModel):
    next_agent: Literal["order_agent", "policy_agent", "refund_agent", "ticket_agent"] = Field(
        description="The specialist agent best equipped to handle the customer's request."
    )
    reasoning: str = Field(
        description="Brief explanation of why this agent was selected."
    )
    extracted_order_id: str | None = Field(
        default=None,
        description="Any explicit Order ID mentioned by the customer (e.g. ORD-101). Must be null/None if no order ID is specified."
    )

    @field_validator("extracted_order_id", mode="before")
    @classmethod
    def clean_order_id(cls, v):
        if v and str(v).strip().lower() in ["null", "none", "n/a", "undefined", "unknown", ""]:
            return None
        return v

SUPERVISOR_SYSTEM_PROMPT = """You are the Supervisor for an enterprise customer service desk.
Your job is to analyze the conversation and route the customer's request to the appropriate specialist agent:

SPECIALIST AGENTS:
1. 'policy_agent':
   - Use when the customer asks general or procedural questions about HOW things work:
     * "How can I return my order?"
     * "What is your return policy?"
     * "How long do I have to return an item?"
     * "What is your warranty for electronics?"
     * "Do you ship internationally?"

2. 'order_agent':
   - Use when the customer asks about existing order status, shipment tracking, or package delivery:
     * "Where is my order ORD-101?"
     * "Track shipment TRK-98765"
     * "What items were in my last order?"

3. 'refund_agent':
   - Use when the customer explicitly wants to INITIATE a return or refund for a specific purchase, or cancel for money back:
     * "I want a refund for ORD-101"
     * "My keyboard is broken, refund my money"
     * "I want to return my order ORD-103"

4. 'ticket_agent':
   - Use when the customer's request is an out-of-scope escalation, formal complaint, website bug, asks for a human manager, or asks about existing support ticket status:
     * "Your website crashed and charged me twice"
     * "Open a support ticket for me"
     * "What is the status of ticket TICK-1234?"
     * "Check on my ticket TICK-5678"

CRITICAL: If the customer asks general procedural questions like "How can I return my order?" or "How do returns work?", route to 'policy_agent'.
"""

def supervisor_node(state: AgentState) -> dict:
    """
    Supervisor node function.
    Reads `state["messages"]`, invokes LLM with structured output,
    and returns state update with `next_agent`.
    """
    llm = get_llm(temperature=0.0)
    structured_router = llm.with_structured_output(RouteDecision)
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", SUPERVISOR_SYSTEM_PROMPT),
        *state["messages"]
    ])
    
    decision: RouteDecision = structured_router.invoke(prompt.format_messages())
    
    updates = {
        "next_agent": decision.next_agent,
    }
    if decision.extracted_order_id:
        updates["order_id"] = decision.extracted_order_id
        
    return updates
