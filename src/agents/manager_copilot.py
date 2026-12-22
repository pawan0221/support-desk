"""
src/agents/manager_copilot.py
--------------------------------------------------------------------------------
Read-only Manager Copilot agent powered by the dedicated Manager MCP server.
Never given to customer agents and never modifies refunds, orders, or tickets.
--------------------------------------------------------------------------------
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.prebuilt import create_react_agent

from src.config import get_llm
from src.mcp_client import get_manager_mcp_tools, run_async

MANAGER_COPILOT_TOOL_NAMES = [
    "list_pending_refunds",
    "get_customer_history",
    "get_refund_stats",
    "get_risky_refunds",
    "find_overdue_tickets",
]

MANAGER_COPILOT_PROMPT = """You are the Manager Copilot for SupportDesk operations.
You help managers review refund queues, customer history summaries, SLA overdue tickets,
and risk signals using ONLY your read-only Manager MCP tools.

STRICT RULES:
1. Always call the appropriate read-only MCP tool(s) before citing numbers, customer history, risk scores, or overdue tickets.
2. You are strictly READ-ONLY. You cannot approve, reject, issue coupons, or change orders/tickets. If asked to decide a request, remind the manager to use the Approval Queue drawer buttons.
3. Never invent metrics, order IDs, or ticket IDs. Keep answers clear, concise, and factual.
"""


async def _run_manager_copilot_async(
    message: str,
    *,
    actor_username: str,
    actor_role: str,
    paused_refunds: list[dict],
    history: list[dict] | None = None,
) -> dict:
    llm = get_llm(temperature=0.0)
    tools = await get_manager_mcp_tools(
        MANAGER_COPILOT_TOOL_NAMES,
        actor_username=actor_username,
        actor_role=actor_role,
        paused_refunds=paused_refunds,
    )
    agent = create_react_agent(
        model=llm,
        tools=tools,
        prompt=MANAGER_COPILOT_PROMPT,
    )

    conv_messages = []
    for item in (history or [])[-8:]:
        role = (item.get("role") or "").strip().lower()
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        if role == "user":
            conv_messages.append(HumanMessage(content=content))
        elif role == "assistant":
            conv_messages.append(AIMessage(content=content))
    conv_messages.append(HumanMessage(content=message))

    result = await agent.ainvoke({"messages": conv_messages})
    msgs = result.get("messages") or []
    reply = msgs[-1].content if msgs else "No response generated."

    tools_called: list[str] = []
    for m in msgs:
        if isinstance(m, ToolMessage) and getattr(m, "name", None):
            if m.name not in tools_called:
                tools_called.append(m.name)
        for tc in getattr(m, "tool_calls", None) or []:
            tname = tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None)
            if tname and tname not in tools_called:
                tools_called.append(tname)

    return {
        "response": str(reply),
        "tools_called": tools_called,
    }


def run_manager_copilot(
    message: str,
    *,
    actor_username: str,
    actor_role: str,
    paused_refunds: list[dict],
    history: list[dict] | None = None,
) -> dict:
    """Synchronous entry point for the FastAPI Manager Copilot endpoint."""
    return run_async(
        _run_manager_copilot_async(
            message=message,
            actor_username=actor_username,
            actor_role=actor_role,
            paused_refunds=paused_refunds,
            history=history,
        )
    )
