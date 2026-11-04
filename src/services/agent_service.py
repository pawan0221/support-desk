"""
src/services/agent_service.py
--------------------------------------------------------------------------------
Business logic service for interacting with LangGraph multi-agent core,
guardrails, state inspection, and Human-in-the-Loop workflows.
--------------------------------------------------------------------------------
"""

import uuid
from typing import Optional
from langchain_core.messages import HumanMessage
from langgraph.types import Command

from src.graph import build_service_desk_graph
from src.guardrails.input_guardrail import check_input_guardrail
from src.schemas.chat import (
    ChatResponse,
    ThreadHistoryResponse,
    MessageHistoryItem,
    Attachment,
)


class AgentService:
    """
    Service managing the lifecycle and invocation of the compiled LangGraph system.
    """

    def __init__(self):
        self._graph_app = None

    def initialize(self):
        """Compiles and initializes the StateGraph with MemorySaver persistence."""
        if self._graph_app is None:
            self._graph_app = build_service_desk_graph()

    def shutdown(self):
        """Cleans up resources on shutdown."""
        self._graph_app = None

    @property
    def graph(self):
        if self._graph_app is None:
            self.initialize()
        return self._graph_app

    def process_message(
        self,
        message: str,
        thread_id: Optional[str] = None,
        attachment: Optional[Attachment] = None
    ) -> ChatResponse:
        """
        Executes complete pipeline:
          1. Security Gateway (Input Guardrail).
          2. LangGraph streaming execution with optional photo attachment.
          3. HITL Interrupt detection.
          4. Returns structured ChatResponse.
        """
        active_thread_id = thread_id or str(uuid.uuid4())[:8]
        config = {"configurable": {"thread_id": active_thread_id}}

        # 1. Input Guardrail Verification
        is_allowed, rejection_msg = check_input_guardrail(message, has_attachment=attachment is not None)
        if not is_allowed:
            return ChatResponse(
                thread_id=active_thread_id,
                status="blocked",
                response=rejection_msg or "Message blocked by enterprise security guardrail."
            )

        # 2. Prepare payload with optional photographic attachment
        content_text = message
        if attachment:
            content_text += f"\n[ATTACHED EVIDENCE: Customer uploaded photo file '{attachment.filename}' (Asset URL: {attachment.file_url})]"

        input_payload = {
            "messages": [HumanMessage(content=content_text)]
        }
        if attachment:
            input_payload["attached_image_url"] = attachment.file_url
            input_payload["damage_photos_received"] = True

        # 3. Execute Graph Stream
        routed_agent = None
        events = self.graph.stream(
            input_payload,
            config=config,
            stream_mode="updates"
        )
        for event in events:
            for node_name, node_output in event.items():
                if node_name == "supervisor":
                    routed_agent = node_output.get("next_agent")

        # 3. Inspect State Snapshot
        state_snapshot = self.graph.get_state(config)

        # Check for active Human-in-the-Loop Interrupt
        if state_snapshot.tasks:
            for task in state_snapshot.tasks:
                if task.interrupts:
                    interrupt_val = task.interrupts[0].value
                    return ChatResponse(
                        thread_id=active_thread_id,
                        status="interrupted",
                        response="Approval required by a Human Support Manager before this refund can proceed.",
                        routed_agent="refund_agent",
                        interrupt_data=interrupt_val,
                        order_id=state_snapshot.values.get("order_id")
                    )

        # 4. Standard Completed Output
        messages = state_snapshot.values.get("messages", [])
        last_message_content = messages[-1].content if messages else "No response generated."

        return ChatResponse(
            thread_id=active_thread_id,
            status="completed",
            response=last_message_content,
            routed_agent=routed_agent,
            ticket_id=state_snapshot.values.get("ticket_id"),
            order_id=state_snapshot.values.get("order_id")
        )

    def resume_workflow(self, thread_id: str, action: str, feedback: str = "") -> ChatResponse:
        """
        Resumes a paused workflow via LangGraph Command(resume=...).
        """
        config = {"configurable": {"thread_id": thread_id}}
        state_snapshot = self.graph.get_state(config)

        has_interrupt = any(task.interrupts for task in state_snapshot.tasks) if state_snapshot.tasks else False
        if not has_interrupt:
            raise ValueError(f"Thread '{thread_id}' is not currently paused at a Human-in-the-Loop interrupt.")

        resume_events = self.graph.stream(
            Command(resume={"action": action, "feedback": feedback}),
            config=config,
            stream_mode="updates"
        )
        for _ in resume_events:
            pass  # Drain events

        final_state = self.graph.get_state(config)
        messages = final_state.values.get("messages", [])
        last_msg = messages[-1].content if messages else "Approval processed."

        return ChatResponse(
            thread_id=thread_id,
            status="completed",
            response=last_msg,
            routed_agent="human_approval",
            ticket_id=final_state.values.get("ticket_id"),
            order_id=final_state.values.get("order_id")
        )

    def get_thread_history(self, thread_id: str) -> ThreadHistoryResponse:
        """
        Retrieves message history and current state variables for a session thread.
        """
        config = {"configurable": {"thread_id": thread_id}}
        state_snapshot = self.graph.get_state(config)

        if not state_snapshot.values:
            return ThreadHistoryResponse(thread_id=thread_id, messages=[], state={})

        formatted_messages = []
        for msg in state_snapshot.values.get("messages", []):
            role = "user" if isinstance(msg, HumanMessage) else "assistant"
            formatted_messages.append(MessageHistoryItem(role=role, content=msg.content))

        state_summary = {
            "order_id": state_snapshot.values.get("order_id"),
            "ticket_id": state_snapshot.values.get("ticket_id"),
            "refund_status": state_snapshot.values.get("refund_status"),
            "refund_amount": state_snapshot.values.get("refund_amount"),
            "human_approval_decision": state_snapshot.values.get("human_approval_decision"),
        }

        return ThreadHistoryResponse(
            thread_id=thread_id,
            messages=formatted_messages,
            state=state_summary
        )


# Singleton instance
agent_service = AgentService()

