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
        attachment: Optional[Attachment] = None,
        customer_id: str = "CUST-501",
        actor_username: str = "support",
        actor_role: str = "support",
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
            "messages": [HumanMessage(content=content_text)],
            "customer_id": customer_id,
            "actor_username": actor_username,
            "actor_role": actor_role,
            "thread_id": active_thread_id,
        }
        if attachment:
            input_payload["attached_image_url"] = attachment.file_url
            input_payload["damage_photos_received"] = True

        # 3. Execute Graph Stream synchronously so interrupt() works on Python 3.10
        routed_agent = None
        events = self.graph.stream(
            input_payload,
            config=config,
            stream_mode="updates"
        )
        for event in events:
            for node_name, node_output in event.items():
                if node_name == "supervisor":
                    next_target = node_output.get("next_agent")
                    if next_target == "multi_intent_dispatch":
                        agents_list = [i["agent"] for i in node_output.get("intents", [])]
                        routed_agent = "multi_intent:" + ",".join(agents_list)
                    else:
                        routed_agent = next_target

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
                        routed_agent=routed_agent or "refund_agent",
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

    def get_pending_refunds(self) -> list[dict]:
        """
        Inspects LangGraph checkpointer threads and returns all chat refunds
        currently paused on a Human-in-the-Loop manager approval interrupt.
        """
        checkpointer = getattr(self.graph, "checkpointer", None)
        storage = getattr(checkpointer, "storage", {}) if checkpointer else {}
        pending: list[dict] = []

        for tid in list(storage.keys()):
            config = {"configurable": {"thread_id": tid}}
            state_snapshot = self.graph.get_state(config)
            if not state_snapshot.tasks:
                continue
            for task in state_snapshot.tasks:
                if task.interrupts:
                    interrupt_val = task.interrupts[0].value or {}
                    amount = interrupt_val.get("amount")
                    if amount is None:
                        amount = state_snapshot.values.get("refund_amount", 0.0)
                    pending.append({
                        "thread_id": tid,
                        "order_id": interrupt_val.get("order_id") or state_snapshot.values.get("order_id"),
                        "amount": amount,
                        "reason": interrupt_val.get("reason") or state_snapshot.values.get("refund_reason") or "",
                        "image_url": interrupt_val.get("image_url") or state_snapshot.values.get("attached_image_url"),
                        "message": interrupt_val.get("message") or "Manager approval required.",
                    })
                    break

        return pending


# Singleton instance
agent_service = AgentService()

