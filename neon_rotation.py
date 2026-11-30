"""Rotate authorized Gemini Neon accounts. Indexes are probed, never guessed."""
from __future__ import annotations

PREFIXES = ("jimj", "baol", "roob", "zhij", "baoc")
PROBE_INDEXES = range(0, 9)
QUOTA_MARKERS = (
    "you've reached your limit",
    "you have reached your gemini",
    "gemini apps limit",
    "限額已用盡",
    "用量已達上限",
    "已達到你的上限",
    "已達用量上限",
    "quota exceeded",
)


def prefix_of(label: str) -> str | None:
    text = (label or "").lower()
    for prefix in PREFIXES:
        if prefix in text:
            return prefix
    return None


def quota_hit(text: str) -> bool:
    """A short page or reply that is a quota wall, not a review that mentions the word."""
    body = text or ""
    if not body.strip() or len(body) > 800:
        return False
    low = body.lower()
    return any(marker in low or marker in body for marker in QUOTA_MARKERS)


def next_index(found: dict[int, str], exhausted: set[str]) -> int | None:
    """found maps a probed u/N to the prefix read from that page."""
    for prefix in PREFIXES:
        if prefix in exhausted:
            continue
        for index, got in found.items():
            if got == prefix:
                return index
    return None
