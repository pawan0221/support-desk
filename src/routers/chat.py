"""
src/routers/chat.py
--------------------------------------------------------------------------------
Chat, HITL Resume, and Conversation History router.
--------------------------------------------------------------------------------
"""

from fastapi import APIRouter, Depends, HTTPException, status
from src.auth import SessionUser, require_authenticated, require_manager
from src.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ResumeRequest,
    ThreadHistoryResponse,
)
from src.services.agent_service import agent_service

router = APIRouter(prefix="/api", tags=["Agents"])


@router.post("/chat", response_model=ChatResponse)
def handle_chat(request: ChatRequest, user: SessionUser = Depends(require_authenticated)):
    """
    Main conversational endpoint:
      1. Evaluates message with Input Guardrail.
      2. Streams through LangGraph (Supervisor -> Specialist Agent).
      3. Checks for Human-in-the-Loop interrupts (returns status="interrupted").
      4. Returns structured AI response with routing metadata.
    """
    try:
        return agent_service.process_message(
            message=request.message,
            thread_id=request.thread_id,
            attachment=request.attachment,
            customer_id=user.customer_id,
            actor_username=user.username,
            actor_role=user.role,
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Agent graph execution error: {str(e)}"
        )


@router.post("/resume", response_model=ChatResponse)
def handle_resume(request: ResumeRequest, _manager: SessionUser = Depends(require_manager)):
    """
    Resumes a paused Human-in-the-Loop workflow:
      Passes manager action ('approve' | 'reject') and feedback back to the graph.
    """
    try:
        return agent_service.resume_workflow(
            thread_id=request.thread_id,
            action=request.action,
            feedback=request.feedback or ""
        )
    except ValueError as ve:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(ve)
        )
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to resume graph: {str(e)}"
        )


@router.get("/history/{thread_id}", response_model=ThreadHistoryResponse)
def get_thread_history(thread_id: str, _user: SessionUser = Depends(require_authenticated)):
    """
    Retrieves full message history and state variables for a given conversation thread.
    """
    return agent_service.get_thread_history(thread_id)

