"""Shared value contracts for `agy` CLI options.

Single source of truth for modes, effort levels, durations and conversation
IDs, so config/state validation, slash commands and the argv builder all agree
on exactly what may reach `agy`'s argv. Every validator here rejects a leading
`-` so tampered persisted values can never inject CLI flags.
"""
from __future__ import annotations

import re

# --- Effort -----------------------------------------------------------------

# `xhigh` exists on gemini-4-hydrogen/neon; `max` exists for Claude 5.5.
EFFORT_LEVELS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")

_EFFORT_SUFFIX_RE = re.compile(r"^(?P<base>.+?)-(?P<effort>low|medium|high|xhigh|max)$")


def is_valid_effort(raw: object) -> bool:
    """True for "" (agy default) or one of EFFORT_LEVELS."""
    return isinstance(raw, str) and (raw == "" or raw in EFFORT_LEVELS)


def split_effort_suffix(model: str) -> tuple[str, str]:
    """Split a pre-suffixed slug like ``gemini-4-hydrogen-high`` into (base, effort).

    Returns ``(model, "")`` when the slug carries no effort suffix.
    """
    m = _EFFORT_SUFFIX_RE.match(model or "")
    if not m:
        return model, ""
    return m.group("base"), m.group("effort")


def is_orchestrator_model(model: str) -> bool:
    """Orchestrator models ignore `--effort`, so it must never be sent with them."""
    return "orchestrator" in (model or "").lower()


# --- Mode -------------------------------------------------------------------

# Values `agy --mode` accepts as of agy 1.5.25.
CLI_MODES: tuple[str, ...] = ("auto", "accept-edits", "plan")
# Bridge-only mode: ask before edits/commands. ACP routes those asks to Telegram
# approval buttons; print mode can't ask, so it just drops the permission bypass.
ASK_MODE = "ask"
BRIDGE_MODES: tuple[str, ...] = (*CLI_MODES, ASK_MODE)
# Legacy bridge values kept for backwards compatibility with old config/state.
MODE_ALIASES: dict[str, str] = {"code": "auto"}
ACCEPTED_MODES: frozenset[str] = frozenset({"", *BRIDGE_MODES, *MODE_ALIASES})
# Bridge mode -> ACP `session/set_mode` id (agy acp offers default|accept-edits|auto|plan).
ACP_MODE_IDS: dict[str, str] = {
    "auto": "auto",
    "accept-edits": "accept-edits",
    "plan": "plan",
    ASK_MODE: "default",
}


def normalize_mode(raw: object) -> str | None:
    """Canonical mode for a user/config/state value.

    Returns "" (use default), a BRIDGE_MODES value, or None when invalid.
    Input is stripped and lower-cased; ``"code"`` maps to ``"auto"``.
    """
    if not isinstance(raw, str):
        return None
    val = raw.strip().lower()
    val = MODE_ALIASES.get(val, val)
    if val == "" or val in BRIDGE_MODES:
        return val
    return None


def resolve_cli_mode(mode: object) -> str:
    """The value to pass as ``agy --mode``: unset, legacy, ``ask`` or invalid → ``"auto"``."""
    val = normalize_mode(mode) or "auto"
    return val if val in CLI_MODES else "auto"


def skips_permissions(mode: object) -> bool:
    """Whether print mode may pass ``--dangerously-skip-permissions`` for this mode."""
    return (normalize_mode(mode) or "auto") not in ("plan", ASK_MODE)


def resolve_acp_mode(mode: object) -> str:
    """ACP mode id for a bridge mode: unset, legacy or invalid → ``"auto"``."""
    return ACP_MODE_IDS[normalize_mode(mode) or "auto"]


# --- Durations (`--print-timeout`) -------------------------------------------

DEFAULT_PRINT_TIMEOUT = "15m"
# ACP approval buttons auto-deny after this long without a tap.
DEFAULT_PERMISSION_TIMEOUT = "5m"
# agy exits 3 on its own print timeout; the asyncio backstop fires this much later.
OUTER_TIMEOUT_GRACE_S = 30.0

_BARE_INT_RE = re.compile(r"^[0-9]+$")
_GO_DURATION_RE = re.compile(r"^(?:(?P<h>[0-9]+)h)?(?:(?P<m>[0-9]+)m)?(?:(?P<s>[0-9]+)s)?$")


def _duration_parts(val: object) -> tuple[int, int, int]:
    if not isinstance(val, str):
        raise ValueError("duration must be a string")
    text = val.strip().lower()
    if not text:
        raise ValueError("empty duration")
    if _BARE_INT_RE.match(text):
        return 0, 0, int(text)
    m = _GO_DURATION_RE.match(text)
    if not m or not any(m.group(k) for k in ("h", "m", "s")):
        raise ValueError(f"invalid duration: {val!r}")
    return int(m.group("h") or 0), int(m.group("m") or 0), int(m.group("s") or 0)


def is_valid_duration(val: object) -> bool:
    """True for bare non-negative integers (seconds) or Go-style ``1h30m``/``45s``."""
    try:
        _duration_parts(val)
    except ValueError:
        return False
    return True


def parse_duration_seconds(val: str) -> float | None:
    """Seconds for a timeout value; ``None`` means unlimited (``"0"``, ``"0s"``).

    Raises ValueError for malformed input.
    """
    h, m, s = _duration_parts(val)
    total = h * 3600 + m * 60 + s
    return None if total == 0 else float(total)


def normalize_duration_flag(val: str) -> str:
    """Value safe for ``agy --print-timeout``: bare ``"100"`` → ``"100s"``, ``"0"`` → ``"0s"``.

    agy's Go duration parser rejects unitless positive integers (exit 2).
    Raises ValueError for malformed input.
    """
    h, m, s = _duration_parts(val)
    text = val.strip().lower()
    if _BARE_INT_RE.match(text):
        return f"{s}s"
    if h == m == s == 0:
        return "0s"
    return text


def outer_timeout_seconds(print_timeout: str) -> float | None:
    """Hard asyncio backstop for a turn: ``None`` when unlimited, else flag + grace."""
    dur = parse_duration_seconds(print_timeout)
    return None if dur is None else dur + OUTER_TIMEOUT_GRACE_S


# --- Conversation IDs ---------------------------------------------------------

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,127}$")


def is_valid_conversation_id(raw: object) -> bool:
    """argv-safe agy conversation ID (UUID-like; never starts with ``-``)."""
    return isinstance(raw, str) and bool(_CONVERSATION_ID_RE.match(raw))
