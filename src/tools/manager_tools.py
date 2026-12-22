"""
src/tools/manager_tools.py
--------------------------------------------------------------------------------
Phase 2 Read-Only Manager MCP Tool implementations.

Security & Privacy:
  - Strictly read-only: NEVER approves, rejects, or mutates refunds/orders/tickets.
  - Never returns passwords, session tokens, payment/card details, or full street addresses.
  - Fixed-rule Python fraud/risk scoring (not AI guessing).
--------------------------------------------------------------------------------
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Optional

from src.database import (
    CouponRecord,
    Customer,
    Order,
    RefundRecord,
    ReturnRequest,
    SupportTicket,
    get_db,
)
from src.tools.ticket_tools import SLA_HOURS_BY_PRIORITY


def _mask_email(email: str | None) -> str:
    if not email or "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    prefix = local[0] if local else "*"
    return f"{prefix}***@{domain}"


def compute_refund_risk(
    amount: float,
    customer_refund_count: int = 0,
    reused_photo: bool = False,
    priority: str = "Medium",
    is_damaged: bool = False,
) -> dict:
    """Compute deterministic fraud/operational risk score using fixed Python rules."""
    score = 0
    reasons: list[str] = []

    amt = float(amount or 0.0)
    if amt >= 100.0:
        score += 30
        reasons.append(f"High order value (${amt:.2f} >= $100)")
    if amt >= 200.0:
        score += 20
        reasons.append(f"Very high value (${amt:.2f} >= $200)")
    if int(customer_refund_count or 0) >= 2:
        score += 30
        reasons.append(f"Repeat refund history ({customer_refund_count} prior refunds)")
    if reused_photo:
        score += 35
        reasons.append("Uploaded photo URL reused across multiple claims")
    if (priority or "").strip().lower() in ("high", "urgent"):
        score += 15
        reasons.append(f"Elevated priority ({priority})")
    if is_damaged:
        score += 10
        reasons.append("Damaged-item claim requires evidence review")

    if score >= 60:
        level = "High"
    elif score >= 30:
        level = "Medium"
    else:
        level = "Low"

    if not reasons:
        reasons.append("Standard low-risk claim")

    return {"score": score, "level": level, "reasons": reasons}


def _collect_risk_lookups(session, orders_by_id: dict[str, Order] | None = None) -> tuple[dict[str, int], dict[str, int]]:
    refunds = session.query(RefundRecord).all()
    tickets = session.query(SupportTicket).all()
    if orders_by_id is None:
        orders_by_id = {o.order_id: o for o in session.query(Order).all()}

    cust_refund_counts: dict[str, int] = {}
    for r in refunds:
        ord_obj = orders_by_id.get(r.order_id)
        cid = (ord_obj.customer_id if ord_obj else "") or ""
        if cid:
            cust_refund_counts[cid] = cust_refund_counts.get(cid, 0) + 1

    photo_counts: dict[str, int] = {}
    for t in tickets:
        url = (t.image_url or "").strip()
        if url:
            photo_counts[url] = photo_counts.get(url, 0) + 1

    return cust_refund_counts, photo_counts


def list_pending_refunds_impl(paused_refunds: list[dict] | None = None) -> str:
    """List pending chat refunds, pending DB refunds, open damaged tickets, and pending goodwill coupons."""
    items: list[dict] = []

    with get_db() as session:
        orders_by_id = {o.order_id: o for o in session.query(Order).all()}
        cust_refund_counts, photo_counts = _collect_risk_lookups(session, orders_by_id)

        for pr in (paused_refunds or []):
            oid = (pr.get("order_id") or "").strip().upper()
            order = orders_by_id.get(oid)
            cid = pr.get("customer_id") or (order.customer_id if order else None)
            amt = float(pr.get("amount") or (order.total_amount if order else 0.0) or 0.0)
            img = pr.get("image_url")
            risk = compute_refund_risk(
                amount=amt,
                customer_refund_count=cust_refund_counts.get(cid or "", 0),
                reused_photo=bool(img and photo_counts.get(img, 0) > 1),
                priority="High" if pr.get("is_damaged") else "Medium",
                is_damaged=bool(pr.get("is_damaged") or img),
            )
            items.append({
                "source": "chat_refund",
                "reference_id": pr.get("thread_id"),
                "order_id": oid or "N/A",
                "customer_id": cid or "Unknown",
                "amount": amt,
                "reason": pr.get("reason") or pr.get("message") or "",
                "status": "Pending Approval",
                "has_photo": bool(img),
                "risk": risk,
            })

        pending_db_refunds = (
            session.query(RefundRecord)
            .filter(RefundRecord.status == "pending_approval")
            .order_by(RefundRecord.id.desc())
            .all()
        )
        for rec in pending_db_refunds:
            ord_obj = orders_by_id.get(rec.order_id)
            cid = ord_obj.customer_id if ord_obj else "Unknown"
            risk = compute_refund_risk(
                amount=rec.amount,
                customer_refund_count=cust_refund_counts.get(cid, 0),
            )
            items.append({
                "source": "refund_record",
                "reference_id": rec.refund_id,
                "order_id": rec.order_id,
                "customer_id": cid,
                "amount": rec.amount,
                "reason": rec.reason,
                "status": rec.status,
                "has_photo": False,
                "risk": risk,
            })

        open_tickets = (
            session.query(SupportTicket)
            .order_by(SupportTicket.id.desc())
            .all()
        )
        for t in open_tickets:
            st_lower = (t.status or "").strip().lower()
            if st_lower.startswith("resolved"):
                continue
            is_damaged = (
                "damaged" in (t.category or "").lower()
                or "damaged" in (t.summary or "").lower()
                or bool(t.image_url)
            )
            if not is_damaged:
                continue
            order = orders_by_id.get(t.order_id) if t.order_id else None
            amt = float(order.total_amount) if order else 0.0
            cid = t.customer_id or (order.customer_id if order else None)
            img = t.image_url
            risk = compute_refund_risk(
                amount=amt,
                customer_refund_count=cust_refund_counts.get(cid or "", 0),
                reused_photo=bool(img and photo_counts.get(img, 0) > 1),
                priority=t.priority,
                is_damaged=True,
            )
            items.append({
                "source": "damaged_ticket",
                "reference_id": t.ticket_id,
                "order_id": t.order_id or "N/A",
                "customer_id": cid or "Unknown",
                "amount": amt if order else None,
                "reason": t.summary,
                "priority": t.priority,
                "status": t.status,
                "has_photo": bool(img),
                "risk": risk,
            })

        pending_coupons = (
            session.query(CouponRecord)
            .filter(CouponRecord.status == "Pending Manager Approval")
            .order_by(CouponRecord.id.desc())
            .all()
        )
        for c in pending_coupons:
            items.append({
                "source": "goodwill_coupon",
                "reference_id": c.coupon_code,
                "order_id": c.order_id,
                "customer_id": c.customer_id,
                "amount": c.amount,
                "reason": c.reason,
                "status": c.status,
                "has_photo": False,
                "risk": compute_refund_risk(amount=c.amount),
            })

    return json.dumps({
        "count": len(items),
        "pending_items": items,
    })


def get_customer_history_impl(customer_id: str) -> str:
    """
    Return a limited, privacy-safe customer history summary for manager review.
    Excludes passwords, payment/card details, and full street addresses.
    """
    clean_cid = (customer_id or "").strip().upper()
    if not clean_cid:
        return json.dumps({"error": "Customer ID is required."})

    with get_db() as session:
        customer = session.query(Customer).filter(Customer.customer_id == clean_cid).first()
        orders = (
            session.query(Order)
            .filter(Order.customer_id == clean_cid)
            .order_by(Order.id.desc())
            .all()
        )
        if not customer and not orders:
            return json.dumps({"error": f"Customer '{clean_cid}' not found."})

        order_ids = [o.order_id for o in orders]
        refunds = (
            session.query(RefundRecord)
            .filter(RefundRecord.order_id.in_(order_ids))
            .order_by(RefundRecord.id.desc())
            .all()
            if order_ids
            else []
        )
        tickets = (
            session.query(SupportTicket)
            .filter(
                (SupportTicket.customer_id == clean_cid)
                | (SupportTicket.order_id.in_(order_ids) if order_ids else False)
            )
            .order_by(SupportTicket.id.desc())
            .all()
        )
        returns = (
            session.query(ReturnRequest)
            .filter(ReturnRequest.customer_id == clean_cid)
            .order_by(ReturnRequest.id.desc())
            .all()
        )
        coupons = (
            session.query(CouponRecord)
            .filter(CouponRecord.customer_id == clean_cid)
            .order_by(CouponRecord.id.desc())
            .all()
        )

        safe_orders = [
            {
                "order_id": o.order_id,
                "status": o.status,
                "total_amount": o.total_amount,
                "delivery_date": o.delivery_date,
                "carrier": o.carrier,
            }
            for o in orders
        ]
        safe_refunds = [
            {
                "refund_id": r.refund_id,
                "order_id": r.order_id,
                "amount": r.amount,
                "status": r.status,
                "reason": r.reason,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in refunds
        ]
        safe_tickets = [
            {
                "ticket_id": t.ticket_id,
                "order_id": t.order_id,
                "category": t.category,
                "priority": t.priority,
                "status": t.status,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in tickets
        ]

        return json.dumps({
            "customer_id": clean_cid,
            "name": customer.name if customer else clean_cid,
            "email_masked": _mask_email(customer.email if customer else None),
            "counts": {
                "orders": len(safe_orders),
                "refunds": len(safe_refunds),
                "tickets": len(safe_tickets),
                "returns": len(returns),
                "coupons": len(coupons),
            },
            "orders": safe_orders,
            "refunds": safe_refunds,
            "tickets": safe_tickets,
        })


def _compute_overdue_list(session) -> list[dict]:
    now = datetime.utcnow()
    tickets = session.query(SupportTicket).order_by(SupportTicket.id.asc()).all()
    overdue: list[dict] = []
    for t in tickets:
        st_lower = (t.status or "").strip().lower()
        if st_lower.startswith("resolved"):
            continue
        due_at = t.due_at
        if due_at is None and t.created_at is not None:
            sla_h = t.sla_hours or SLA_HOURS_BY_PRIORITY.get(t.priority or "Medium", 48)
            due_at = t.created_at + timedelta(hours=sla_h)
        if due_at is not None and due_at < now:
            hours_overdue = round((now - due_at).total_seconds() / 3600.0, 2)
            overdue.append({
                "ticket_id": t.ticket_id,
                "order_id": t.order_id or "N/A",
                "customer_id": t.customer_id or "Unknown",
                "priority": t.priority,
                "category": t.category,
                "status": t.status,
                "due_at": due_at.isoformat(),
                "hours_overdue": hours_overdue,
                "summary": t.summary,
            })
    return overdue


def get_refund_stats_impl(paused_refunds: list[dict] | None = None) -> str:
    """Return aggregate refund & ticket metrics for the Manager portal."""
    with get_db() as session:
        refunds = session.query(RefundRecord).all()
        tickets = session.query(SupportTicket).all()
        overdue = _compute_overdue_list(session)

        approved = 0
        auto_approved = 0
        rejected = 0
        pending_db = 0
        approved_amount = 0.0
        total_amount = 0.0

        for r in refunds:
            st = (r.status or "").strip().lower()
            amt = float(r.amount or 0.0)
            total_amount += amt
            if st == "approved":
                approved += 1
                approved_amount += amt
            elif st == "auto_approved":
                auto_approved += 1
                approved_amount += amt
            elif st == "rejected":
                rejected += 1
            else:
                pending_db += 1

        open_tickets = sum(
            1 for t in tickets if not (t.status or "").strip().lower().startswith("resolved")
        )
        open_damaged = sum(
            1
            for t in tickets
            if not (t.status or "").strip().lower().startswith("resolved")
            and (
                "damaged" in (t.category or "").lower()
                or "damaged" in (t.summary or "").lower()
                or bool(t.image_url)
            )
        )
        pending_total = len(paused_refunds or []) + pending_db + open_damaged
        decided = approved + auto_approved + rejected
        approval_rate = round(((approved + auto_approved) / decided) * 100.0, 1) if decided else 0.0
        avg_refund = round(total_amount / len(refunds), 2) if refunds else 0.0

        return json.dumps({
            "total_refund_records": len(refunds),
            "pending": pending_total,
            "approved": approved,
            "auto_approved": auto_approved,
            "rejected": rejected,
            "decided_total": decided,
            "approval_rate_pct": approval_rate,
            "approved_amount": round(approved_amount, 2),
            "average_refund_amount": avg_refund,
            "open_tickets": open_tickets,
            "overdue_tickets": len(overdue),
        })


def get_risky_refunds_impl(
    min_risk: str = "Medium",
    paused_refunds: list[dict] | None = None,
) -> str:
    """Evaluate refunds & damaged tickets with fixed-rule risk scoring and filter by min_risk."""
    rank = {"Low": 1, "Medium": 2, "High": 3}
    norm_min = (min_risk or "Medium").strip().capitalize()
    threshold = rank.get(norm_min, 2)

    flagged: list[dict] = []
    with get_db() as session:
        orders_by_id = {o.order_id: o for o in session.query(Order).all()}
        cust_refund_counts, photo_counts = _collect_risk_lookups(session, orders_by_id)

        for pr in (paused_refunds or []):
            oid = (pr.get("order_id") or "").strip().upper()
            order = orders_by_id.get(oid)
            cid = pr.get("customer_id") or (order.customer_id if order else None)
            amt = float(pr.get("amount") or (order.total_amount if order else 0.0) or 0.0)
            img = pr.get("image_url")
            risk = compute_refund_risk(
                amount=amt,
                customer_refund_count=cust_refund_counts.get(cid or "", 0),
                reused_photo=bool(img and photo_counts.get(img, 0) > 1),
                priority="High" if pr.get("is_damaged") else "Medium",
                is_damaged=bool(pr.get("is_damaged") or img),
            )
            if rank[risk["level"]] >= threshold:
                flagged.append({
                    "source": "chat_refund",
                    "reference_id": pr.get("thread_id"),
                    "order_id": oid or "N/A",
                    "customer_id": cid or "Unknown",
                    "amount": amt,
                    "status": "Pending Approval",
                    "risk": risk,
                })

        for r in session.query(RefundRecord).order_by(RefundRecord.id.desc()).all():
            ord_obj = orders_by_id.get(r.order_id)
            cid = ord_obj.customer_id if ord_obj else "Unknown"
            risk = compute_refund_risk(
                amount=r.amount,
                customer_refund_count=cust_refund_counts.get(cid, 0),
            )
            if rank[risk["level"]] >= threshold:
                flagged.append({
                    "source": "refund_record",
                    "reference_id": r.refund_id,
                    "order_id": r.order_id,
                    "customer_id": cid,
                    "amount": r.amount,
                    "status": r.status,
                    "risk": risk,
                })

        for t in session.query(SupportTicket).order_by(SupportTicket.id.desc()).all():
            if (t.status or "").strip().lower().startswith("resolved"):
                continue
            is_damaged = (
                "damaged" in (t.category or "").lower()
                or "damaged" in (t.summary or "").lower()
                or bool(t.image_url)
            )
            if not is_damaged:
                continue
            order = orders_by_id.get(t.order_id) if t.order_id else None
            amt = float(order.total_amount) if order else 0.0
            cid = t.customer_id or (order.customer_id if order else None)
            img = t.image_url
            risk = compute_refund_risk(
                amount=amt,
                customer_refund_count=cust_refund_counts.get(cid or "", 0),
                reused_photo=bool(img and photo_counts.get(img, 0) > 1),
                priority=t.priority,
                is_damaged=True,
            )
            if rank[risk["level"]] >= threshold:
                flagged.append({
                    "source": "damaged_ticket",
                    "reference_id": t.ticket_id,
                    "order_id": t.order_id or "N/A",
                    "customer_id": cid or "Unknown",
                    "amount": amt if order else None,
                    "status": t.status,
                    "risk": risk,
                })

    flagged.sort(key=lambda item: item["risk"]["score"], reverse=True)
    return json.dumps({
        "min_risk": norm_min if norm_min in rank else "Medium",
        "count": len(flagged),
        "risky_refunds": flagged,
    })


def find_overdue_tickets_impl() -> str:
    """Find all non-resolved tickets whose SLA due_at timestamp is past due."""
    with get_db() as session:
        overdue = _compute_overdue_list(session)
        return json.dumps({
            "count": len(overdue),
            "overdue_tickets": overdue,
        })
