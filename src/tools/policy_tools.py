"""
src/tools/policy_tools.py
--------------------------------------------------------------------------------
Store policy knowledge sections and search tool.
--------------------------------------------------------------------------------
"""

import json
import re
from langchain_core.tools import tool

POLICY_SECTIONS = [
    {
        "title": "Return Policy",
        "keywords": {"return", "returns", "returning", "exchange", "restocking", "window", "days", "software", "apparel", "packaging"},
        "content": (
            "1. RETURN POLICY:\n"
            "   - Customers may return any eligible item within 30 days of the delivery date.\n"
            "   - Items must be in original condition and include all packaging/accessories.\n"
            "   - Opened software or intimate apparel cannot be returned.\n"
            "   - Return shipping is free for damaged or defective items; standard returns have a $5 restocking fee deducted."
        ),
    },
    {
        "title": "Refund Policy",
        "keywords": {"refund", "refunds", "money", "credit", "approval", "manager", "days", "business", "threshold"},
        "content": (
            "2. REFUND POLICY:\n"
            "   - Once a return is received, refunds are processed within 3 to 5 business days to the original payment method.\n"
            "   - For refunds under $50, instant automated approval is available if requested within 14 days of delivery.\n"
            "   - Refunds of $50 or greater require supervisor/manager authorization."
        ),
    },
    {
        "title": "Warranty Coverage",
        "keywords": {"warranty", "electronic", "electronics", "hardware", "defect", "defective", "careplus", "accidental", "damage", "spill", "drop"},
        "content": (
            "3. WARRANTY COVERAGE:\n"
            "   - All electronic hardware comes with a 1-year limited warranty against manufacturer defects.\n"
            "   - Accidental damage (spills, drops) is not covered unless the customer purchased 'CarePlus Protection'."
        ),
    },
    {
        "title": "Shipping & Delivery",
        "keywords": {"shipping", "ship", "delivery", "deliver", "express", "standard", "international", "duties", "transit"},
        "content": (
            "4. SHIPPING & DELIVERY:\n"
            "   - Standard shipping takes 3-5 business days. Express shipping takes 1-2 business days.\n"
            "   - International shipping is available to select countries with applicable import duties."
        ),
    },
    {
        "title": "Order Cancellation Policy",
        "keywords": {"cancel", "cancellation", "processing", "shipped", "modify"},
        "content": (
            "5. ORDER CANCELLATION POLICY:\n"
            "   - Orders can only be cancelled while their status is 'Processing' (before shipment).\n"
            "   - Once an order is 'In Transit' or 'Delivered', it cannot be cancelled and must follow the Return Policy."
        ),
    },
]

POLICY_KNOWLEDGE_BASE = "\n\n".join(section["content"] for section in POLICY_SECTIONS)


@tool
def search_policy(query: str) -> str:
    """
    Search official store policies for returns, refunds, warranty coverage,
    shipping timelines, and order cancellation rules.
    """
    tokens = set(re.findall(r"[a-z0-9]+", (query or "").lower()))
    scored: list[tuple[int, dict]] = []
    for section in POLICY_SECTIONS:
        score = len(tokens & section["keywords"])
        if section["title"].lower() in (query or "").lower():
            score += 2
        if score > 0:
            scored.append((score, section))

    scored.sort(key=lambda item: item[0], reverse=True)
    matched = [section for _, section in scored] or POLICY_SECTIONS

    return json.dumps({
        "query": query,
        "matched_sections": [s["title"] for s in matched],
        "policy_text": "\n\n".join(s["content"] for s in matched),
    })
