"""`agy` CLI option contracts: effort suffixes, CLI/ACP modes, `--print-timeout`.

Builds on the bridge-level contracts in `src.core.options`; every value that
reaches `agy`'s argv goes through one of these helpers.
"""
from __future__ import annotations

import re

from src.core.options import ASK_MODE, _BARE_INT_RE, _duration_parts, normalize_mode, parse_duration_seconds

# --- Effort -----------------------------------------------------------------

_EFFORT_SUFFIX_RE = re.compile(r"^(?P<base>.+?)-(?P<effort>low|medium|high|xhigh|max)$")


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
# Bridge mode -> ACP `session/set_mode` id (agy acp offers default|accept-edits|auto|plan).
ACP_MODE_IDS: dict[str, str] = {
    "auto": "auto",
    "accept-edits": "accept-edits",
    "plan": "plan",
    ASK_MODE: "default",
}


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

# agy exits 3 on its own print timeout; the asyncio backstop fires this much later.
OUTER_TIMEOUT_GRACE_S = 30.0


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
