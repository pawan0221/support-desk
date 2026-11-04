"""
src/graph.py
--------------------------------------------------------------------------------
CORE CONCEPT: LangGraph Architecture Assembly

This module stitches together all the nodes into a compiled `StateGraph`:

1. StateGraph:
   Initializes the graph with our typed `AgentState`.

2. Nodes:
   Registers each specialized python function as a graph node.

3. Edges:
   - Fixed Edges: Unconditional transitions (e.g., `order_agent` -> `customer_reply`).
   - Conditional Edges: Dynamic transitions based on state inspection
     (e.g., `supervisor` -> target agent).

4. Checkpointer (MemorySaver):
   Stores state snapshots for each `thread_id`. Essential for:
   - Multi-turn conversational memory.
   - Human-in-the-Loop (HITL) pause-and-resume workflows.

5. Human-in-the-Loop (HITL):
   When `interrupt()` is triggered in `human_approval`, execution suspends,
   allowing external human input to resume it!
--------------------------------------------------------------------------------
"""

from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver

from src.state import AgentState
from src.agents.supervisor import supervisor_node
from src.agents.order_agent import order_agent_node
from src.agents.policy_agent import policy_agent_node
from src.agents.refund_agent import refund_agent_node, human_approval_node
from src.agents.ticket_agent import ticket_agent_node


def customer_reply_node(state: AgentState) -> dict:
    """
    Final output gateway node.
    Confirms the message is ready for delivery to the customer.
    """
    return {"next_agent": END}


def route_from_supervisor(state: AgentState) -> str:
    """
    Inspects `state["next_agent"]` populated by the Supervisor
    and directs traffic to the correct specialist node.
    """
    target = state.get("next_agent", "ticket_agent")
    valid_targets = ["order_agent", "policy_agent", "refund_agent", "ticket_agent"]
    return target if target in valid_targets else "ticket_agent"


def route_from_refund(state: AgentState) -> str:
    """
    Inspects whether the refund was auto-approved or requires human sign-off.
    """
    if state.get("next_agent") == "human_approval":
        return "human_approval"
    return "customer_reply"


def build_service_desk_graph():
    """
    Constructs and compiles the complete Service Desk Multi-Agent StateGraph.
    """
    builder = StateGraph(AgentState)
    
    builder.add_node("supervisor", supervisor_node)
    builder.add_node("order_agent", order_agent_node)
    builder.add_node("policy_agent", policy_agent_node)
    builder.add_node("refund_agent", refund_agent_node)
    builder.add_node("human_approval", human_approval_node)
    builder.add_node("ticket_agent", ticket_agent_node)
    builder.add_node("customer_reply", customer_reply_node)
    
    builder.add_edge(START, "supervisor")
    
    builder.add_conditional_edges(
        "supervisor",
        route_from_supervisor,
        {
            "order_agent": "order_agent",
            "policy_agent": "policy_agent",
            "refund_agent": "refund_agent",
            "ticket_agent": "ticket_agent"
        }
    )
    
    builder.add_conditional_edges(
        "refund_agent",
        route_from_refund,
        {
            "human_approval": "human_approval",
            "customer_reply": "customer_reply"
        }
    )
    
    builder.add_edge("order_agent", "customer_reply")
    builder.add_edge("policy_agent", "customer_reply")
    builder.add_edge("ticket_agent", "customer_reply")
    builder.add_edge("human_approval", "customer_reply")
    builder.add_edge("customer_reply", END)
    
    # 6. Attach Checkpointer for State Persistence & HITL support
    checkpointer = MemorySaver()
    app = builder.compile(checkpointer=checkpointer)
    
    return app
