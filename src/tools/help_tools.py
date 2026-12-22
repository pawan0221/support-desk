"""
src/tools/help_tools.py
--------------------------------------------------------------------------------
Phase 3 Help MCP Tool implementations:
  - get_faq_answer:    searches local /faq documents; explicitly says "I don't know"
                       and offers a support ticket when nothing matches.
  - translate_message: translates customer replies (including Hindi) while locking
                       exact order IDs, dollar amounts, ISO dates, times, and PDF
                       URLs so they never change. Internal refund & policy rules
                       always remain in English.
--------------------------------------------------------------------------------
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Optional

from src.config import get_llm

FAQ_DIR = Path(__file__).resolve().parent.parent.parent / "faq"

_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been", "being",
    "to", "of", "in", "for", "on", "with", "at", "by", "from", "as", "into",
    "and", "or", "but", "if", "then", "than", "so", "do", "does", "did",
    "can", "could", "will", "would", "should", "may", "might", "my", "your",
    "our", "i", "me", "we", "you", "it", "its", "this", "that", "these",
    "those", "what", "how", "when", "where", "why", "who", "which", "get",
    "have", "has", "had", "about", "there", "please", "tell",
}

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Immutable tokens that must NEVER be altered during translation
_LOCK_PATTERNS = re.compile(
    r"(/api/(?:invoices|returns)/[A-Za-z0-9_./-]+|"
    r"\b(?:ORD|TICK|RET|REF|CB|SMS|SUB|HND|PROD|INV)-[A-Z0-9-]+\b|"
    r"\$\d+(?:,\d{3})*(?:\.\d{1,2})?|"
    r"\b\d{4}-\d{2}-\d{2}\b|"
    r"\b\d{2}:\d{2}\b)"
)

_LANG_MAP = {
    "hi": "Hindi",
    "hindi": "Hindi",
    "हिंदी": "Hindi",
    "en": "English",
    "english": "English",
    "es": "Spanish",
    "spanish": "Spanish",
    "fr": "French",
    "french": "French",
    "de": "German",
    "german": "German",
}

# Deterministic phrase fallback map so translation stays accurate even during LLM rate limits
_OFFLINE_PHRASES: dict[str, list[tuple[str, str]]] = {
    "Hindi": [
        ("your order", "आपका ऑर्डर"),
        ("is delivered", "डिलीवर हो गया है"),
        ("has been delivered", "डिलीवर हो गया है"),
        ("was delivered on", "को डिलीवर किया गया था"),
        ("delivered on", "डिलीवरी तिथि"),
        ("in transit", "रास्ते में है"),
        ("processing", "प्रोसेसिंग में है"),
        ("total amount", "कुल राशि"),
        ("total", "कुल"),
        ("refund approved", "रिफंड स्वीकृत हुआ"),
        ("refund", "रिफंड"),
        ("return window", "रिटर्न अवधि"),
        ("return label", "रिटर्न लेबल"),
        ("return", "रिटर्न"),
        ("download your invoice", "अपना चालान डाउनलोड करें"),
        ("invoice", "चालान (इनवॉइस)"),
        ("callback scheduled", "कॉलबैक निर्धारित किया गया है"),
        ("please confirm", "कृपया पुष्टि करें"),
        ("thank you", "धन्यवाद"),
        ("hello", "नमस्ते"),
        ("on", "को"),
        ("for", "के लिए"),
        ("amount", "राशि"),
        ("status", "स्थिति"),
    ],
    "Spanish": [
        ("your order", "Su pedido"),
        ("was delivered on", "fue entregado el"),
        ("is delivered", "está entregado"),
        ("delivered on", "entregado el"),
        ("total amount", "monto total"),
        ("total", "total"),
        ("refund approved", "reembolso aprobado"),
        ("refund", "reembolso"),
        ("download your invoice", "descargue su factura"),
        ("invoice", "factura"),
        ("please confirm", "por favor confirme"),
        ("thank you", "gracias"),
        ("hello", "hola"),
        ("for", "para"),
    ],
    "French": [
        ("your order", "Votre commande"),
        ("was delivered on", "a été livrée le"),
        ("is delivered", "est livrée"),
        ("total amount", "montant total"),
        ("total", "total"),
        ("refund approved", "remboursement approuvé"),
        ("refund", "remboursement"),
        ("download your invoice", "téléchargez votre facture"),
        ("invoice", "facture"),
        ("please confirm", "veuillez confirmer"),
        ("thank you", "merci"),
        ("hello", "bonjour"),
    ],
    "German": [
        ("your order", "Ihre Bestellung"),
        ("was delivered on", "wurde geliefert am"),
        ("is delivered", "ist geliefert"),
        ("total amount", "Gesamtbetrag"),
        ("total", "gesamt"),
        ("refund approved", "Erstattung genehmigt"),
        ("refund", "Erstattung"),
        ("download your invoice", "Laden Sie Ihre Rechnung herunter"),
        ("invoice", "Rechnung"),
        ("please confirm", "bitte bestätigen"),
        ("thank you", "danke"),
        ("hello", "hallo"),
    ],
}

_OFFLINE_PREFIX = {
    "Hindi": "हिंदी अनुवाद:",
    "Spanish": "Traducción al español:",
    "French": "Traduction française :",
    "German": "Deutsche Übersetzung:",
}


def _tokenize(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.findall((text or "").lower()) if len(t) > 1 and t not in _STOPWORDS}


def _load_faq_entries() -> list[dict]:
    entries: list[dict] = []
    if not FAQ_DIR.exists():
        return entries

    for path in sorted(FAQ_DIR.iterdir()):
        if path.suffix.lower() not in (".md", ".txt") or not path.is_file():
            continue
        content = path.read_text(encoding="utf-8")
        sections = re.split(r"(?m)^##\s+", content)
        for sec in sections:
            sec = sec.strip()
            if not sec or sec.startswith("#"):
                continue
            lines = sec.splitlines()
            heading = re.sub(r"^Q:\s*", "", lines[0].strip(), flags=re.IGNORECASE)
            answer = "\n".join(lines[1:]).strip()
            if heading and answer:
                entries.append({
                    "source_file": path.name,
                    "faq_question": heading,
                    "answer": answer,
                })
    return entries


def get_faq_answer_impl(question: str) -> str:
    """
    Search FAQ documents in /faq and return the best match.
    Explicitly returns "I don't know" and offers a ticket if nothing matches.
    """
    clean_q = (question or "").strip()
    if len(clean_q) < 3:
        return json.dumps({
            "matched": False,
            "offer_ticket": True,
            "answer": "Please enter a clear question so I can check our FAQ documents, or let me know if you'd like to open a support ticket.",
        })

    entries = _load_faq_entries()
    if not entries:
        return json.dumps({
            "matched": False,
            "offer_ticket": True,
            "answer": "I don't know — no FAQ documents are available right now. Would you like me to open a support ticket?",
        })

    q_tokens = _tokenize(clean_q)
    if not q_tokens:
        return json.dumps({
            "matched": False,
            "offer_ticket": True,
            "answer": "I don't know the answer to that from our FAQ documents. Would you like me to open a support ticket so a specialist can help?",
        })

    best: Optional[dict] = None
    best_score = 0.0
    best_overlap = 0

    for entry in entries:
        head_tokens = _tokenize(entry["faq_question"])
        body_tokens = _tokenize(entry["answer"])
        all_tokens = head_tokens | body_tokens

        overlap = len(q_tokens & all_tokens)
        head_overlap = len(q_tokens & head_tokens)
        if overlap == 0:
            continue

        score = (overlap / len(q_tokens)) + (0.25 * (head_overlap / max(len(q_tokens), 1)))
        if score > best_score:
            best_score = score
            best_overlap = overlap
            best = entry

    if best is None or (best_overlap < 2 and best_score < 0.6):
        return json.dumps({
            "matched": False,
            "offer_ticket": True,
            "answer": (
                "I don't know the answer to that from our FAQ documents. "
                "Would you like me to open a support ticket so a specialist can help you?"
            ),
        })

    return json.dumps({
        "matched": True,
        "offer_ticket": False,
        "source_file": best["source_file"],
        "faq_question": best["faq_question"],
        "answer": best["answer"],
        "score": round(best_score, 3),
    })


def _lock_immutable_tokens(text: str) -> tuple[str, list[tuple[str, str]]]:
    placeholders: list[tuple[str, str]] = []

    def _replace(match: re.Match) -> str:
        idx = len(placeholders)
        token = f"__KEEP_{idx}__"
        placeholders.append((token, match.group(0)))
        return token

    return _LOCK_PATTERNS.sub(_replace, text), placeholders


def _restore_tokens(translated: str, placeholders: list[tuple[str, str]]) -> str:
    result = translated
    for token, original in placeholders:
        if token in result:
            result = result.replace(token, original)
        elif original not in result:
            result = f"{result.rstrip()} {original}"
    return result


def _offline_translate(masked_text: str, language: str) -> str:
    result = masked_text
    for src, dst in _OFFLINE_PHRASES.get(language, []):
        result = re.sub(re.escape(src), dst, result, flags=re.IGNORECASE)
    prefix = _OFFLINE_PREFIX.get(language, f"{language}:")
    return f"{prefix} {result}"


def translate_message_impl(text: str, target_language: str, *, use_llm: bool = True) -> str:
    """
    Translate a customer-facing message into target_language (including Hindi)
    while locking exact order IDs, amounts, dates, times, and PDF URLs verbatim.
    Internal refund and policy decisions remain in English.
    """
    clean_text = (text or "").strip()
    raw_lang = (target_language or "").strip()
    if not clean_text:
        return json.dumps({"translated": False, "error": "Text to translate cannot be empty."})
    if not raw_lang:
        return json.dumps({"translated": False, "error": "target_language is required (e.g. 'Hindi', 'hi', 'Spanish')."})

    canonical_lang = _LANG_MAP.get(raw_lang.lower(), raw_lang.title())
    if canonical_lang == "English":
        return json.dumps({
            "translated": True,
            "target_language": "English",
            "original_text": clean_text,
            "translated_text": clean_text,
            "preserved_tokens": [m.group(0) for m in _LOCK_PATTERNS.finditer(clean_text)],
            "provider": "passthrough",
        })

    masked, placeholders = _lock_immutable_tokens(clean_text)
    provider = "fallback"
    translated_masked: Optional[str] = None

    if use_llm:
        try:
            llm = get_llm(temperature=0.0)
            prompt = (
                f"Translate the following customer service message into {canonical_lang}. "
                f"Keep every placeholder like __KEEP_0__ EXACTLY unchanged. "
                f"Return ONLY the translated message, with no extra commentary.\n\n{masked}"
            )
            resp = llm.invoke(prompt)
            candidate = str(getattr(resp, "content", "") or "").strip()
            if candidate:
                translated_masked = candidate
                provider = "llm"
        except Exception:
            translated_masked = None

    if not translated_masked:
        translated_masked = _offline_translate(masked, canonical_lang)
        provider = "fallback"

    final_text = _restore_tokens(translated_masked, placeholders)
    preserved = [orig for _, orig in placeholders]
    all_preserved = all(tok in final_text for tok in preserved)

    return json.dumps({
        "translated": True,
        "target_language": canonical_lang,
        "original_text": clean_text,
        "translated_text": final_text,
        "preserved_tokens": preserved,
        "all_tokens_preserved": all_preserved,
        "provider": provider,
    })
