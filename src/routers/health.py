"""
src/routers/health.py
--------------------------------------------------------------------------------
Healthcheck & System status router.
--------------------------------------------------------------------------------
"""

from fastapi import APIRouter
from src.services.agent_service import agent_service

router = APIRouter(tags=["System"])


@router.get("/api/health")
def health_check():
    """Returns system status and verifies LangGraph readiness."""
    return {
        "status": "healthy",
        "service": "AI SupportDesk Multi-Agent API",
        "langgraph_initialized": agent_service._graph_app is not None
    }

