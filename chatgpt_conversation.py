"""Helpers for extracting the latest assistant reply from ChatGPT conversation JSON."""
from __future__ import annotations

import re

_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)


def _sanitize_note(msg: str) -> str:
    """Scrub accidental auth header / token patterns from diagnostic error strings."""
    cleaned = _BEARER_RE.sub("[redacted]", msg)
    for secret_word, safe_word in (
        ("accessToken", "auth_field"),
        ("Authorization", "auth_header"),
        ("Bearer", "[redacted]"),
    ):
        if secret_word in cleaned:
            cleaned = cleaned.replace(secret_word, safe_word)
    return cleaned


def extract_last_assistant_text(conv) -> str | None:
    """Walk upward from conv['current_node'] along parent links and return the raw
    concatenated text of the latest public assistant reply in the current turn.

    Stops at the first user message so an earlier turn's answer is never returned.
    Returns None on invalid input, missing fields, broken node ids, or parent cycles.
    """
    if not isinstance(conv, dict):
        return None
    mapping = conv.get("mapping")
    if not isinstance(mapping, dict):
        return None
    node_id = conv.get("current_node")
    if node_id is None:
        return None

    visited: set = set()
    while node_id is not None:
        try:
            if node_id in visited:
                return None
            visited.add(node_id)
        except TypeError:
            return None

        node = mapping.get(node_id)
        if not isinstance(node, dict):
            return None

        msg = node.get("message")
        if isinstance(msg, dict):
            author = msg.get("author")
            role = author.get("role") if isinstance(author, dict) else None
            if role == "user":
                return None
            if role == "assistant":
                recipient = msg.get("recipient")
                if recipient is None:
                    recipient = "all"
                content = msg.get("content")
                if recipient == "all" and isinstance(content, dict) and content.get("content_type") == "text":
                    parts = content.get("parts")
                    if isinstance(parts, (list, tuple)):
                        joined = "".join(p for p in parts if isinstance(p, str))
                        if joined.strip():
                            return joined

        node_id = node.get("parent")

    return None


def choose_reply(dom_text, full) -> dict:
    """Choose between the full conversation API reply and DOM fallback text.

    Always returns strictly the four keys: text, source, incomplete_risk, note.
    Never copies extra fields (tokens, headers, raw payloads) from `full`.
    """
    fallback = dom_text if isinstance(dom_text, str) else ("" if dom_text is None else str(dom_text))

    if full is None:
        return {
            "text": fallback,
            "source": "dom",
            "incomplete_risk": True,
            "note": "read_full response missing",
        }
    if not isinstance(full, dict):
        return {
            "text": fallback,
            "source": "dom",
            "incomplete_risk": True,
            "note": "invalid read_full response",
        }

    if full.get("ok") is not True:
        err = full.get("error")
        if isinstance(err, str) and err.strip():
            reason = _sanitize_note(err.strip())
        elif err is not None:
            reason = _sanitize_note(str(err))
        else:
            reason = "read_full returned ok=false"
        return {
            "text": fallback,
            "source": "dom",
            "incomplete_risk": True,
            "note": f"read_full failed: {reason}",
        }

    conv = full.get("conversation")
    if not isinstance(conv, dict):
        return {
            "text": fallback,
            "source": "dom",
            "incomplete_risk": True,
            "note": "conversation payload missing",
        }

    api_text = extract_last_assistant_text(conv)
    if api_text is None:
        return {
            "text": fallback,
            "source": "dom",
            "incomplete_risk": True,
            "note": "no assistant text found in conversation payload",
        }

    return {
        "text": api_text,
        "source": "api",
        "incomplete_risk": False,
        "note": "",
    }
