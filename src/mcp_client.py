"""
src/mcp_client.py
--------------------------------------------------------------------------------
Shared MCP client helper using MultiServerMCPClient over streamable HTTP.
Returns only the subset of tools requested by a given agent and normalizes
MCP tool responses (plain strings or lists of content blocks).
--------------------------------------------------------------------------------
"""

import asyncio
import base64
import json
import os
import threading
from collections.abc import Iterable
from typing import Any

from dotenv import load_dotenv
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

from src.auth import get_internal_mcp_secret

load_dotenv()

DEFAULT_MCP_SERVER_URL = "http://127.0.0.1:8001/mcp"
DEFAULT_MANAGER_MCP_SERVER_URL = "http://127.0.0.1:8002/mcp"

_mcp_loop: asyncio.AbstractEventLoop | None = None
_mcp_loop_lock = threading.Lock()


def _get_mcp_loop() -> asyncio.AbstractEventLoop:
    global _mcp_loop
    with _mcp_loop_lock:
        if _mcp_loop is None or _mcp_loop.is_closed():
            loop = asyncio.new_event_loop()
            thread = threading.Thread(
                target=loop.run_forever,
                name="supportdesk-mcp-loop",
                daemon=True,
            )
            thread.start()
            _mcp_loop = loop
        return _mcp_loop


def run_async(coro: Any) -> Any:
    """Run an async MCP coroutine on the shared persistent background event loop."""
    return asyncio.run_coroutine_threadsafe(coro, _get_mcp_loop()).result()


def get_mcp_server_url() -> str:
    return os.getenv("MCP_SERVER_URL", DEFAULT_MCP_SERVER_URL).strip() or DEFAULT_MCP_SERVER_URL


def get_manager_mcp_server_url() -> str:
    return os.getenv("MANAGER_MCP_SERVER_URL", DEFAULT_MANAGER_MCP_SERVER_URL).strip() or DEFAULT_MANAGER_MCP_SERVER_URL


async def get_mcp_tools(
    allowed_names: Iterable[str],
    *,
    customer_id: str | None = None,
    actor_username: str = "support",
    actor_role: str = "support",
    thread_id: str = "",
) -> list[BaseTool]:
    """
    Connect to the local SupportDesk MCP server over streamable HTTP, forward the
    server-signed internal session headers, and return only the requested tools.
    """
    allowed_set = set(allowed_names)
    headers = {
        "X-Internal-Secret": get_internal_mcp_secret(),
        "X-Customer-Id": (customer_id or "CUST-501").strip(),
        "X-Actor-Username": (actor_username or "support").strip(),
        "X-Actor-Role": (actor_role or "support").strip(),
        "X-Thread-Id": (thread_id or "").strip(),
    }
    client = MultiServerMCPClient(
        {
            "supportdesk": {
                "url": get_mcp_server_url(),
                "transport": "streamable_http",
                "headers": headers,
            }
        }
    )
    all_tools = await client.get_tools()
    selected = [tool for tool in all_tools if tool.name in allowed_set]

    found_names = {tool.name for tool in selected}
    missing = allowed_set - found_names
    if missing:
        raise RuntimeError(
            f"Requested MCP tools missing from server ({get_mcp_server_url()}): {sorted(missing)}"
        )
    return selected


async def get_manager_mcp_tools(
    allowed_names: Iterable[str],
    *,
    actor_username: str,
    actor_role: str,
    paused_refunds: list[dict] | None = None,
) -> list[BaseTool]:
    """
    Connect ONLY to the separate read-only Manager MCP server (127.0.0.1:8002/mcp).
    Requires actor_role == 'manager'; customer agents must never call this helper.
    """
    if (actor_role or "").strip().lower() != "manager":
        raise PermissionError("Access denied: manager role required for Manager MCP tools.")

    allowed_set = set(allowed_names)
    paused_json = json.dumps(paused_refunds or [], separators=(",", ":")).encode("utf-8")
    paused_b64 = base64.urlsafe_b64encode(paused_json).decode("ascii")

    headers = {
        "X-Internal-Secret": get_internal_mcp_secret(),
        "X-Actor-Username": (actor_username or "manager").strip(),
        "X-Actor-Role": "manager",
        "X-Paused-Refunds": paused_b64,
    }
    client = MultiServerMCPClient(
        {
            "supportdesk-manager": {
                "url": get_manager_mcp_server_url(),
                "transport": "streamable_http",
                "headers": headers,
            }
        }
    )
    all_tools = await client.get_tools()
    selected = [tool for tool in all_tools if tool.name in allowed_set]

    found_names = {tool.name for tool in selected}
    missing = allowed_set - found_names
    if missing:
        raise RuntimeError(
            f"Requested Manager MCP tools missing from server ({get_manager_mcp_server_url()}): {sorted(missing)}"
        )
    return selected


def extract_tool_text(content: Any) -> str:
    """
    Normalize a ToolMessage content payload from either a plain string
    or a list of MCP content blocks into a string.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if "text" in block and block["text"] is not None:
                    parts.append(str(block["text"]))
                elif "content" in block and block["content"] is not None:
                    parts.append(str(block["content"]))
            elif hasattr(block, "text") and getattr(block, "text") is not None:
                parts.append(str(getattr(block, "text")))
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def extract_ticket_id_from_messages(
    messages: list[Any],
    fallback: str | None = None,
) -> str | None:
    """
    Inspect agent messages for `create_support_ticket` tool output and extract
    `ticket_id`, supporting both plain JSON strings and MCP content-block lists.
    """
    ticket_id = fallback
    for msg in messages:
        if getattr(msg, "name", None) == "create_support_ticket":
            raw_text = extract_tool_text(getattr(msg, "content", ""))
            try:
                ticket_info = json.loads(raw_text)
                if isinstance(ticket_info, dict) and ticket_info.get("ticket_id"):
                    ticket_id = ticket_info["ticket_id"]
            except Exception:
                pass
    return ticket_id
