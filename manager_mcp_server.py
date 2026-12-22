"""
manager_mcp_server.py
--------------------------------------------------------------------------------
Separate, read-only Manager MCP (Model Context Protocol) server running on
127.0.0.1:8002 (private network only).

Security:
  - Exposes ONLY manager read-only tools:
      list_pending_refunds, get_customer_history, get_refund_stats,
      get_risky_refunds, find_overdue_tickets
  - Requires BOTH valid X-Internal-Secret (verified via secrets.compare_digest)
    AND X-Actor-Role == "manager". Support sessions are rejected.
  - Logs go exclusively to stderr so stdout remains clean.
--------------------------------------------------------------------------------
"""

import base64
import json
import logging
import os
import secrets
import sys
from dataclasses import dataclass

from dotenv import load_dotenv
from mcp.server.fastmcp import Context, FastMCP

from src.auth import get_internal_mcp_secret
from src.tools.manager_tools import (
    find_overdue_tickets_impl,
    get_customer_history_impl,
    get_refund_stats_impl,
    get_risky_refunds_impl,
    list_pending_refunds_impl,
)

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [MANAGER-MCP] %(levelname)s: %(message)s",
    stream=sys.stderr,
    force=True,
)
logger = logging.getLogger("supportdesk-manager-mcp")

MANAGER_MCP_HOST = os.getenv("MANAGER_MCP_HOST", "127.0.0.1")
MANAGER_MCP_PORT = int(os.getenv("MANAGER_MCP_PORT", "8002"))

mcp = FastMCP("supportdesk-manager-tools", host=MANAGER_MCP_HOST, port=MANAGER_MCP_PORT)


@dataclass(frozen=True)
class ManagerContext:
    actor_username: str
    paused_refunds: list[dict]


def _require_manager_context(ctx: Context) -> ManagerContext:
    """Validate internal API secret and require the caller role to be 'manager'."""
    request = getattr(getattr(ctx, "request_context", None), "request", None)
    headers = getattr(request, "headers", None)
    if headers is None:
        raise PermissionError("Access denied: missing manager MCP HTTP request context.")

    expected_secret = get_internal_mcp_secret()
    provided_secret = (headers.get("x-internal-secret") or "").strip()
    if not expected_secret or not provided_secret or not secrets.compare_digest(
        provided_secret.encode("utf-8"),
        expected_secret.encode("utf-8"),
    ):
        raise PermissionError("Access denied: invalid internal MCP authentication header.")

    actor_role = (headers.get("x-actor-role") or "").strip().lower()
    if actor_role != "manager":
        raise PermissionError("Access denied: manager session required.")

    actor_username = (headers.get("x-actor-username") or "manager").strip() or "manager"
    paused_refunds: list[dict] = []
    paused_b64 = (headers.get("x-paused-refunds") or "").strip()
    if paused_b64:
        try:
            decoded = base64.urlsafe_b64decode(paused_b64.encode("ascii")).decode("utf-8")
            parsed = json.loads(decoded)
            if isinstance(parsed, list):
                paused_refunds = parsed
        except Exception:
            paused_refunds = []

    return ManagerContext(actor_username=actor_username, paused_refunds=paused_refunds)


@mcp.tool()
def list_pending_refunds(ctx: Context) -> str:
    """
    List all pending chat refunds awaiting manager approval, pending DB refunds,
    open damaged-item tickets, and pending goodwill coupons with risk scores.
    """
    mgr = _require_manager_context(ctx)
    logger.info("Manager MCP tool called: list_pending_refunds(manager=%s)", mgr.actor_username)
    return list_pending_refunds_impl(paused_refunds=mgr.paused_refunds)


@mcp.tool()
def get_customer_history(customer_id: str, ctx: Context) -> str:
    """
    Look up a privacy-safe customer history summary (orders, refunds, tickets, returns)
    for a Customer ID such as 'CUST-501'. No passwords, payment info, or full addresses.
    """
    mgr = _require_manager_context(ctx)
    logger.info(
        "Manager MCP tool called: get_customer_history(customer_id=%s, manager=%s)",
        customer_id,
        mgr.actor_username,
    )
    return get_customer_history_impl(customer_id=customer_id)


@mcp.tool()
def get_refund_stats(ctx: Context) -> str:
    """
    Return aggregate refund counts (pending, approved, auto_approved, rejected),
    approval rate, approved dollar total, and open/overdue ticket counts.
    """
    mgr = _require_manager_context(ctx)
    logger.info("Manager MCP tool called: get_refund_stats(manager=%s)", mgr.actor_username)
    return get_refund_stats_impl(paused_refunds=mgr.paused_refunds)


@mcp.tool()
def get_risky_refunds(min_risk: str = "Medium", ctx: Context = None) -> str:
    """
    Return refunds and damaged-item tickets scored at or above min_risk ('Low', 'Medium', 'High')
    using fixed Python fraud/operational risk rules.
    """
    mgr = _require_manager_context(ctx)
    logger.info(
        "Manager MCP tool called: get_risky_refunds(min_risk=%s, manager=%s)",
        min_risk,
        mgr.actor_username,
    )
    return get_risky_refunds_impl(min_risk=min_risk, paused_refunds=mgr.paused_refunds)


@mcp.tool()
def find_overdue_tickets(ctx: Context) -> str:
    """
    List all open support tickets whose SLA due date has passed, ordered oldest first.
    """
    mgr = _require_manager_context(ctx)
    logger.info("Manager MCP tool called: find_overdue_tickets(manager=%s)", mgr.actor_username)
    return find_overdue_tickets_impl()


if __name__ == "__main__":
    logger.info(
        "Starting SupportDesk Manager MCP server on http://%s:%d/mcp",
        MANAGER_MCP_HOST,
        MANAGER_MCP_PORT,
    )
    mcp.run(transport="streamable-http")
