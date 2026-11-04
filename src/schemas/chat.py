"""
src/schemas/chat.py
--------------------------------------------------------------------------------
Pydantic schemas for chat requests, responses, and HITL interrupts.
--------------------------------------------------------------------------------
"""

from typing import Optional, Literal, Any
from pydantic import BaseModel, Field, model_validator


class Attachment(BaseModel):
    filename: str
    file_url: str
    content_type: Optional[str] = "image/jpeg"


class ChatRequest(BaseModel):
    message: str = Field(
        ...,
        description="Customer message or query",
        examples=["Where is my order ORD-101?"]
    )
    thread_id: Optional[str] = Field(
        default=None,
        description="Session thread ID for multi-turn conversation memory",
        examples=["session-001"]
    )
    attachment: Optional[Attachment] = Field(
        default=None,
        description="Optional uploaded photographic proof / image file"
    )

    @model_validator(mode="before")
    @classmethod
    def resolve_aliases(cls, data: Any):
        if isinstance(data, dict):
            # Automatically accept query, text, prompt, or content if message is omitted
            if "message" not in data or not data["message"]:
                for alt in ["query", "text", "prompt", "input", "content"]:
                    if alt in data and data[alt]:
                        data["message"] = str(data[alt])
                        break
        return data


class InterruptPayload(BaseModel):
    type: str
    order_id: Optional[str] = None
    amount: Optional[float] = None
    reason: Optional[str] = None
    message: str


class ChatResponse(BaseModel):
    thread_id: str
    status: Literal["completed", "interrupted", "blocked"]
    response: str
    routed_agent: Optional[str] = None
    interrupt_data: Optional[dict[str, Any]] = None
    ticket_id: Optional[str] = None
    order_id: Optional[str] = None


class ResumeRequest(BaseModel):
    thread_id: str = Field(..., description="The thread_id currently paused at an interrupt", examples=["session-001"])
    action: Literal["approve", "reject"] = Field(..., description="Manager decision", examples=["approve"])
    feedback: Optional[str] = Field(default="", description="Manager explanation or notes", examples=["Approved per store policy"])


class MessageHistoryItem(BaseModel):
    role: str
    content: str


class ThreadHistoryResponse(BaseModel):
    thread_id: str
    messages: list[MessageHistoryItem]
    state: dict[str, Any]
