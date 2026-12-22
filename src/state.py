"""
src/state.py
--------------------------------------------------------------------------------
CORE CONCEPT: The State in LangGraph

In LangGraph, 'State' is the single shared blackboard that all nodes read from and write to.
Instead of passing complex function arguments between agents, each agent:
  1. Receives the current State
  2. Executes its logic (LLM call, tool call, reasoning)
  3. Returns a dictionary containing updates to the State

Key Concepts:
- TypedDict: Defines the schema (keys and types) of our state.
- Reducers (e.g., `add_messages`): Controls HOW updates are merged into state.
  Without `add_messages`, returning `{"messages": [new_msg]}` would OVERWRITE the entire history.
  With `add_messages`, new messages are appended to the list automatically!
--------------------------------------------------------------------------------
"""

from typing import Annotated, Optional, Literal
from typing_extensions import TypedDict
from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    """
    The central state schema for the Service Desk Multi-Agent System.
    """
    messages: Annotated[list[BaseMessage], add_messages]
    
    next_agent: Optional[str]
    
    customer_id: Optional[str]
    actor_username: Optional[str]
    actor_role: Optional[str]
    thread_id: Optional[str]
    order_id: Optional[str]
    
    is_damaged: Optional[bool]
    damage_photos_received: Optional[bool]
    attached_image_url: Optional[str]
    
    refund_amount: Optional[float]
    refund_reason: Optional[str]
    refund_status: Optional[Literal["not_requested", "pending_approval", "auto_approved", "approved", "rejected"]]
    
    human_approval_decision: Optional[Literal["approved", "rejected"]]
    human_feedback: Optional[str]
    
    ticket_id: Optional[str]

    intents: Optional[list[dict]]
    agent_outputs: Optional[dict[str, str]]
    pending_refund_in_multi: Optional[bool]
