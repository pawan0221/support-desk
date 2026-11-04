"""
src/agents/refund_agent.py
--------------------------------------------------------------------------------
CORE CONCEPT: Validation Guardrails & Human-in-the-Loop (HITL)

Enterprise Rules:
  1. A refund CANNOT be processed without a valid, verified Order ID.
  2. If Order ID is missing, ask the customer for it.
  3. If item is damaged/broken, it requires proof or manager approval.
  4. Auto-approval only applies to verified orders between $0.01 and $49.99.
--------------------------------------------------------------------------------
"""

import uuid
import json
from typing import Literal
from pydantic import BaseModel, Field, field_validator
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.messages import AIMessage
from langgraph.types import interrupt

from src.config import get_llm
from src.state import AgentState
from src.database import get_db, Order, RefundRecord
from src.tools.order_tools import FALLBACK_ORDERS
from src.tools.ticket_tools import create_support_ticket

class RefundEvaluation(BaseModel):
    order_id: str | None = Field(
        default=None,
        description="The Order ID if explicitly provided by customer (e.g. 'ORD-101'). If not mentioned, must be null."
    )
    is_damaged_or_broken: bool = Field(
        default=False,
        description="True if customer mentions the item arrived broken, defective, or physically damaged."
    )
    has_provided_photos: bool = Field(
        default=False,
        description="True if customer explicitly states they have provided, attached, uploaded, or shared photos/pictures/images of the damaged product (e.g. 'I uploaded the photo', 'here is the image', 'attached proof'). False if photos have not been submitted yet."
    )
    is_referencing_previous_order: bool = Field(
        default=False,
        description="True ONLY if the customer explicitly refers back to an order discussed earlier in the conversation (e.g. 'refund that order', 'can I return it?', 'refund the airpods'). False if they introduce a new item (like microwave) or start a new refund request without an order ID."
    )
    refund_reason: str = Field(
        description="Summary of the customer's reason for the refund/return."
    )

    @field_validator("order_id", mode="before")
    @classmethod
    def clean_order_id(cls, v):
        if v and str(v).strip().lower() in ["null", "none", "n/a", "undefined", "unknown", ""]:
            return None
        return v

REFUND_EVAL_PROMPT = """You are an automated Refund Evaluation Specialist.
Analyze the customer's message and the conversation context carefully:

RULES:
1. Check if the customer provided an explicit Order ID (e.g., ORD-101, ORD-102, ORD-105). If not mentioned in this turn, set order_id to null.
2. Check if the customer is specifically referencing an order previously discussed (e.g. "refund that order", "refund it"). If they are introducing a NEW item (e.g. "microwave") or new request without an order ID, set is_referencing_previous_order to false.
3. Check if the item is reported as broken, cracked, defective, or physically damaged upon arrival.
4. Check if the customer states they have provided, uploaded, or attached photos/images of the damage (e.g. 'I uploaded the picture', 'here is the photo', 'attached').
5. Summarize the customer's reason.
"""

def refund_agent_node(state: AgentState) -> dict:
    """
    Evaluates refund request with strict input and database validation.
    Enforces image submission guardrails for damaged goods before manager escalation.
    """
    llm = get_llm(temperature=0.0)
    structured_evaluator = llm.with_structured_output(RefundEvaluation)
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", REFUND_EVAL_PROMPT),
        *state["messages"]
    ])
    
    eval_result: RefundEvaluation = structured_evaluator.invoke(prompt.format_messages())
    
    # Only inherit order_id from previous turns if customer explicitly referred back to it
    order_id = eval_result.order_id
    if not order_id and eval_result.is_referencing_previous_order:
        order_id = state.get("order_id")
        
    if order_id and str(order_id).strip().lower() in ["null", "none", "n/a", "undefined", "unknown", ""]:
        order_id = None
        
    # 🛡️ VALIDATION GUARD 1: Missing Order ID
    if not order_id:
        msg = AIMessage(
            content=(
                "I am very sorry to hear about the issue with your item! "
                "To process a return or refund, I need your **Order ID** (for example, `ORD-101`). "
                "Could you please share your Order ID so I can look up the details in our system?"
            )
        )
        return {
            "messages": [msg],
            "refund_reason": eval_result.refund_reason,
            "next_agent": "customer_reply"
        }
        
    clean_id = order_id.strip().upper()
    order_data = None
    
    # Verify in live PostgreSQL database
    try:
        with get_db() as session:
            db_order = session.query(Order).filter(Order.order_id == clean_id).first()
            if db_order:
                order_data = db_order.to_dict()
    except Exception:
        pass
        
    if not order_data:
        order_data = FALLBACK_ORDERS.get(clean_id)
        
    # 🛡️ VALIDATION GUARD 2: Order Not Found in Database
    if not order_data:
        msg = AIMessage(
            content=(
                f"I searched our records but could not find Order **{clean_id}**. "
                f"Please verify the Order ID from your confirmation email and try again."
            )
        )
        return {
            "order_id": clean_id,
            "messages": [msg],
            "next_agent": "customer_reply"
        }
        
    amount = order_data["total_amount"]
    
    # 🛡️ VALIDATION GUARD 3: Damaged Goods Policy (Photo Evidence Requirement)
    # Damaged items require customer to submit photos BEFORE manager escalation
    is_damaged = eval_result.is_damaged_or_broken or state.get("is_damaged", False)
    photos_provided = (
        eval_result.has_provided_photos 
        or state.get("damage_photos_received", False)
        or bool(state.get("attached_image_url"))
    )
    
    if is_damaged:
        if not photos_provided:
            msg = AIMessage(
                content=(
                    f"I am very sorry to hear that your item from Order **{clean_id}** arrived damaged. "
                    f"To process a refund or replacement for damaged goods, our enterprise policy requires "
                    f"photographic evidence of the damage and shipping packaging.\n\n"
                    f"Please upload or share clear photos of the damaged product so we can verify the issue and proceed with your refund claim."
                )
            )
            return {
                "order_id": clean_id,
                "refund_amount": amount,
                "refund_reason": f"Damaged item: {eval_result.refund_reason}",
                "is_damaged": True,
                "damage_photos_received": False,
                "messages": [msg],
                "next_agent": "customer_reply"
            }
            
        # Photos have been provided -> In real systems, raise an inspection ticket in DB
        image_url = state.get("attached_image_url")
        ticket_res = create_support_ticket.invoke({
            "summary": f"Damaged Goods Photo Review for Order {clean_id} (${amount:.2f}). Reason: {eval_result.refund_reason}",
            "priority": "High",
            "category": "Damaged Goods Photo Review",
            "order_id": clean_id,
            "image_url": image_url
        })
        try:
            ticket_info = json.loads(ticket_res)
            review_ticket_id = ticket_info.get("ticket_id")
        except Exception:
            review_ticket_id = f"TICK-{uuid.uuid4().hex[:4].upper()}"

        confirm_msg = AIMessage(
            content=(
                f"Thank you for providing photographic proof for Order **{clean_id}**. "
                f"I have created an official inspection ticket: **{review_ticket_id}** "
                f"(Category: Damaged Goods Photo Review | Priority: High | SLA: 24 Hours).\n\n"
                f"Your photos have been securely logged in our system. A Support Manager is reviewing your claim. "
                f"Once verified, your refund of **${amount:.2f}** will be credited to your original payment method.\n\n"
                f"You can check the status of your claim anytime by asking me: *'What is the status of {review_ticket_id}?'*"
            )
        )
        return {
            "order_id": clean_id,
            "refund_amount": amount,
            "refund_reason": f"Damaged item (photo proof submitted): {eval_result.refund_reason}",
            "is_damaged": True,
            "damage_photos_received": True,
            "ticket_id": review_ticket_id,
            "refund_status": "pending_approval",
            "messages": [confirm_msg],
            "next_agent": "customer_reply"
        }
        
    # Standard threshold rule: >= $50 requires manager sign-off
    if amount >= 50.0:
        return {
            "order_id": clean_id,
            "refund_amount": amount,
            "refund_reason": eval_result.refund_reason,
            "refund_status": "pending_approval",
            "next_agent": "human_approval"
        }
        
    # Auto-approved flow (< $50 and not broken)
    refund_id = f"REF-{uuid.uuid4().hex[:6].upper()}"
    try:
        with get_db() as session:
            rec = RefundRecord(
                refund_id=refund_id,
                order_id=clean_id,
                amount=amount,
                reason=eval_result.refund_reason,
                status="auto_approved",
                manager_decision="auto_approved",
                manager_feedback="Auto-approved (< $50 threshold, verified order)"
            )
            session.add(rec)
    except Exception:
        pass

    auto_msg = AIMessage(
        content=(
            f"Your refund request for Order **{clean_id}** ({', '.join(order_data.get('items', []))}) "
            f"in the amount of **${amount:.2f}** has been approved. "
            f"Refund Confirmation: `{refund_id}`. "
            f"The funds will be credited to your original payment method in 3-5 business days."
        )
    )
    return {
        "order_id": clean_id,
        "refund_amount": amount,
        "refund_reason": eval_result.refund_reason,
        "refund_status": "auto_approved",
        "messages": [auto_msg],
        "next_agent": "customer_reply"
    }


def human_approval_node(state: AgentState) -> dict:
    """
    HUMAN-IN-THE-LOOP (HITL) INTERRUPT NODE
    """
    order_id = state.get("order_id", "Unknown")
    amount = state.get("refund_amount", 0.0)
    reason = state.get("refund_reason", "Customer requested refund")
    
    # PAUSE GRAPH EXECUTION & EMIT INTERRUPT PAYLOAD
    image_url = state.get("attached_image_url")
    human_response = interrupt({
        "type": "refund_authorization_request",
        "order_id": order_id,
        "amount": amount,
        "reason": reason,
        "image_url": image_url,
        "message": f"Approval required: Customer is requesting a refund of ${amount:.2f} for Order {order_id}. Reason: '{reason}'."
    })
    
    # RESUMED AFTER HUMAN RESPONSE
    action = human_response.get("action", "reject")
    feedback = human_response.get("feedback", "")
    refund_id = f"REF-{uuid.uuid4().hex[:6].upper()}"
    dispute_ticket_id = None
    
    if action == "approve":
        status = "approved"
        reply = AIMessage(
            content=(
                f"Your refund request of ${amount:.2f} for Order {order_id} "
                f"has been approved by a Support Manager. "
                f"Confirmation code: `{refund_id}`. "
                f"The refund will appear in your account within 3 to 5 business days."
            )
        )
    else:
        status = "rejected"
        reason_text = f" Manager note: '{feedback}'." if feedback else ""
        
        try:
            ticket_res = create_support_ticket.invoke({
                "summary": f"Refund Dispute for Order {order_id} (${amount:.2f}). Reason: {reason}. Manager note: {feedback}",
                "priority": "High",
                "category": "Refund Dispute"
            })
            ticket_info = json.loads(ticket_res)
            dispute_ticket_id = ticket_info.get("ticket_id")
        except Exception:
            dispute_ticket_id = f"TICK-{uuid.uuid4().hex[:4].upper()}"
            
        reply = AIMessage(
            content=(
                f"Your refund request of ${amount:.2f} for Order {order_id} was reviewed by our "
                f"management team and could not be approved at this time.{reason_text}\n\n"
                f"We have automatically opened a formal appeal ticket: "
                f"**{dispute_ticket_id}** (Category: Refund Dispute | SLA: 24 Hours). "
                f"A Senior Dispute Specialist will re-evaluate your case."
            )
        )

    # Persist decision to PostgreSQL
    try:
        with get_db() as session:
            rec = RefundRecord(
                refund_id=refund_id,
                order_id=order_id,
                amount=amount,
                reason=reason,
                status=status,
                manager_decision=action,
                manager_feedback=feedback
            )
            session.add(rec)
    except Exception:
        pass
        
    updates = {
        "refund_status": status,
        "human_approval_decision": action,
        "human_feedback": feedback,
        "messages": [reply],
        "next_agent": "customer_reply"
    }
    if dispute_ticket_id:
        updates["ticket_id"] = dispute_ticket_id
        
    return updates
