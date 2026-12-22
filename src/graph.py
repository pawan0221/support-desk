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

import asyncio
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.prompts import ChatPromptTemplate
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver

from src.config import get_llm
from src.mcp_client import run_async
from src.state import AgentState
from src.agents.supervisor import supervisor_node
from src.agents.order_agent import order_agent_node, _run_order_agent
from src.agents.policy_agent import policy_agent_node, _run_policy_agent
from src.agents.refund_agent import refund_agent_node, human_approval_node
from src.agents.ticket_agent import ticket_agent_node, _run_ticket_agent


def customer_reply_node(state: AgentState) -> dict:
    """
    Final output gateway node.
    Confirms the message is ready for delivery to the customer.
    """
    return {"next_agent": END}


def route_from_supervisor(state: AgentState) -> str:
    """
    Inspects `state["next_agent"]` populated by the Supervisor
    and directs traffic to the correct specialist node (or parallel dispatcher).
    """
    target = state.get("next_agent", "ticket_agent")
    valid_targets = [
        "order_agent",
        "policy_agent",
        "refund_agent",
        "ticket_agent",
        "multi_intent_dispatch",
    ]
    return target if target in valid_targets else "ticket_agent"


def route_from_refund(state: AgentState) -> str:
    """
    Inspects whether the refund was auto-approved or requires human sign-off.
    """
    if state.get("next_agent") == "human_approval":
        return "human_approval"
    return "customer_reply"


def multi_intent_dispatch_node(state: AgentState) -> dict:
    """
    Runs multiple specialist agents concurrently when a customer message
    contains multiple distinct intents. Refund actions still route to
    `human_approval` when manager sign-off is required.
    """
    intents = state.get("intents") or []
    history_prefix = list(state.get("messages") or [])[:-1]

    async def _run_sub_intent(intent: dict) -> tuple[str, dict]:
        agent_name = intent["agent"]
        sub_state = dict(state)
        sub_state["messages"] = [*history_prefix, HumanMessage(content=intent["sub_query"])]
        if intent.get("order_id"):
            sub_state["order_id"] = intent["order_id"]

        if agent_name == "order_agent":
            res = await _run_order_agent(sub_state)
        elif agent_name == "policy_agent":
            res = await _run_policy_agent(sub_state)
        elif agent_name == "ticket_agent":
            res = await _run_ticket_agent(sub_state)
        elif agent_name == "refund_agent":
            res = await asyncio.to_thread(refund_agent_node, sub_state)
        else:
            res = await _run_ticket_agent(sub_state)
        return agent_name, res

    async def _dispatch_all():
        return await asyncio.gather(*[_run_sub_intent(item) for item in intents])

    results = run_async(_dispatch_all())

    agent_outputs: dict[str, str] = {}
    updates: dict = {}
    needs_human_approval = False

    for agent_name, res in results:
        msgs = res.get("messages") or []
        if msgs:
            agent_outputs[agent_name] = msgs[-1].content

        for key in (
            "ticket_id",
            "order_id",
            "refund_amount",
            "refund_reason",
            "refund_status",
            "is_damaged",
            "damage_photos_received",
        ):
            if key in res and res[key] is not None:
                updates[key] = res[key]

        if agent_name == "refund_agent" and res.get("next_agent") == "human_approval":
            needs_human_approval = True

    updates["agent_outputs"] = agent_outputs
    if needs_human_approval:
        updates["pending_refund_in_multi"] = True
        updates["next_agent"] = "human_approval"
    else:
        updates["pending_refund_in_multi"] = False
        updates["next_agent"] = "combine_reply"

    return updates


def route_from_multi_dispatch(state: AgentState) -> str:
    if state.get("next_agent") == "human_approval":
        return "human_approval"
    return "combine_reply"


def route_from_human_approval(state: AgentState) -> str:
    if state.get("pending_refund_in_multi"):
        return "combine_reply"
    return "customer_reply"


def combine_reply_node(state: AgentState) -> dict:
    """
    Combines outputs from parallel specialist agents (and any resumed manager
    approval decision) into one cohesive customer reply.
    """
    outputs = dict(state.get("agent_outputs") or {})
    if state.get("pending_refund_in_multi") and state.get("messages"):
        outputs["refund_agent"] = state["messages"][-1].content

    if len(outputs) == 1:
        combined_text = next(iter(outputs.values()))
    else:
        sections = "\n\n".join(
            f"[{agent_name}]\n{content}" for agent_name, content in outputs.items()
        )
        try:
            llm = get_llm(temperature=0.0)
            prompt = ChatPromptTemplate.from_messages([
                (
                    "system",
                    "You are combining responses from multiple customer support specialists into a single clear, polite reply.\n"
                    "RULES:\n"
                    "- Include EVERY section cleanly without dropping any details.\n"
                    "- Preserve all exact Order IDs, tracking numbers, dollar amounts, confirmation codes (REF-...), Ticket IDs (TICK-...), and policy figures verbatim.\n"
                    "- Do not invent any new information.",
                ),
                ("user", "Specialist responses to combine:\n\n{sections}"),
            ])
            combined_msg = llm.invoke(prompt.format_messages(sections=sections))
            combined_text = combined_msg.content
        except Exception:
            combined_text = "\n\n---\n\n".join(outputs.values())

    return {
        "messages": [AIMessage(content=combined_text)],
        "pending_refund_in_multi": False,
        "next_agent": "customer_reply",
    }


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
    builder.add_node("multi_intent_dispatch", multi_intent_dispatch_node)
    builder.add_node("combine_reply", combine_reply_node)
    builder.add_node("customer_reply", customer_reply_node)
    
    builder.add_edge(START, "supervisor")
    
    builder.add_conditional_edges(
        "supervisor",
        route_from_supervisor,
        {
            "order_agent": "order_agent",
            "policy_agent": "policy_agent",
            "refund_agent": "refund_agent",
            "ticket_agent": "ticket_agent",
            "multi_intent_dispatch": "multi_intent_dispatch",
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

    builder.add_conditional_edges(
        "multi_intent_dispatch",
        route_from_multi_dispatch,
        {
            "human_approval": "human_approval",
            "combine_reply": "combine_reply",
        }
    )

    builder.add_conditional_edges(
        "human_approval",
        route_from_human_approval,
        {
            "combine_reply": "combine_reply",
            "customer_reply": "customer_reply",
        }
    )
    
    builder.add_edge("order_agent", "customer_reply")
    builder.add_edge("policy_agent", "customer_reply")
    builder.add_edge("ticket_agent", "customer_reply")
    builder.add_edge("combine_reply", "customer_reply")
    builder.add_edge("customer_reply", END)
    
    # 6. Attach Checkpointer for State Persistence & HITL support
    checkpointer = MemorySaver()
    app = builder.compile(checkpointer=checkpointer)
    
    return app
