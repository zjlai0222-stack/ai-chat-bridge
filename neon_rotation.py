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


# ---------------------------------------------------------------------------
# Numbered accounts.  Callers pin an account by number 1..N instead of a
# prefix, because the prefix is a piece of an e-mail address and should not
# have to leave this module.  The numbering follows PREFIXES order and is part
# of the public contract, so it must not be reordered.
# ---------------------------------------------------------------------------
ACCOUNT_NUMBERS: dict[int, str] = {number: prefix for number, prefix in enumerate(PREFIXES, start=1)}


def prefix_for_number(number) -> str:
    """1..N -> authorized prefix.  A bad number is a caller bug, never a retry case."""
    if isinstance(number, bool) or number is None:
        raise ValueError(f"account must be a number 1..{len(PREFIXES)}")
    if isinstance(number, str):
        text = number.strip()
        if not text.isdigit():
            raise ValueError(f"account must be a number 1..{len(PREFIXES)}")
        wanted = int(text)
    elif isinstance(number, int):
        wanted = number
    else:
        raise ValueError(f"account must be a number 1..{len(PREFIXES)}")
    if wanted not in ACCOUNT_NUMBERS:
        raise ValueError(f"account {wanted} is not one of the {len(PREFIXES)} authorized accounts "
                         f"(use 1..{len(PREFIXES)})")
    return ACCOUNT_NUMBERS[wanted]


def number_for_prefix(prefix: str | None) -> int | None:
    for number, known in ACCOUNT_NUMBERS.items():
        if known == prefix:
            return number
    return None


def pick_number(state: dict, found: dict[int, str], number, now: float | None = None) -> tuple[tuple[int, str] | None, str]:
    """Resolve a pinned account number against a probe map.

    Returns ((index, prefix), "ok") or (None, reason) where reason is
    "exhausted" (signed in but walled) or "not_signed_in" (no page showed it).
    Never falls back to another account: the caller asked for this one.
    """
    prefix = prefix_for_number(number)
    if prefix in active_exhausted(state, now):
        return None, "exhausted"
    for index, got in found.items():
        if got == prefix:
            return (index, prefix), "ok"
    return None, "not_signed_in"


# ---------------------------------------------------------------------------
# Persistent rotation state.  Only account PREFIXES and indexes are stored,
# never e-mail addresses, tokens or cookies.  The state lives next to the
# server and is git-ignored.
# ---------------------------------------------------------------------------
import json
import os
import time
from pathlib import Path

STATE_FILE = Path(__file__).with_name("neon_state.json")
# Assumption, not a measured Gemini fact: how long an account is skipped after a
# quota wall.  When it expires the account is simply tried again, and a new wall
# re-marks it, so a wrong value costs one extra ask, not a wrong answer.
EXHAUSTED_TTL_SEC = float(os.environ.get("NEON_EXHAUSTED_TTL_SEC", "3600"))
# Google account indexes (/u/N) can move when accounts sign in or out, so the
# cache is only a hint.  Every switch re-reads the page label to confirm it.
INDEX_MAP_TTL_SEC = float(os.environ.get("NEON_INDEX_MAP_TTL_SEC", "86400"))


def load_state(path: Path | None = None) -> dict:
    path = path or STATE_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    exhausted = raw.get("exhausted")
    index_map = raw.get("index_map")
    return {
        "exhausted": {k: float(v) for k, v in exhausted.items()
                      if k in PREFIXES and isinstance(v, (int, float))} if isinstance(exhausted, dict) else {},
        "index_map": {str(k): v for k, v in index_map.items() if v in PREFIXES}
        if isinstance(index_map, dict) else {},
        "probed_at": float(raw["probed_at"]) if isinstance(raw.get("probed_at"), (int, float)) else 0.0,
    }


def save_state(state: dict, path: Path | None = None) -> None:
    path = path or STATE_FILE
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def active_exhausted(state: dict, now: float | None = None) -> set[str]:
    now = time.time() if now is None else now
    return {p for p, until in state["exhausted"].items() if until > now}


def mark_exhausted(state: dict, prefix: str | None, now: float | None = None) -> None:
    if prefix in PREFIXES:
        now = time.time() if now is None else now
        state["exhausted"][prefix] = now + EXHAUSTED_TTL_SEC


def cached_found(state: dict, now: float | None = None) -> dict[int, str]:
    now = time.time() if now is None else now
    if not state["index_map"] or now - state["probed_at"] > INDEX_MAP_TTL_SEC:
        return {}
    return {int(k): v for k, v in state["index_map"].items()}


def remember_found(state: dict, found: dict[int, str], now: float | None = None) -> None:
    state["index_map"] = {str(k): v for k, v in found.items()}
    state["probed_at"] = time.time() if now is None else now


def choose_index(state: dict, found: dict[int, str], now: float | None = None) -> tuple[int, str] | None:
    """First non-exhausted authorized account, in PREFIXES order."""
    index = next_index(found, active_exhausted(state, now))
    return None if index is None else (index, found[index])
