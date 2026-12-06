"""Bridge-level value contracts shared by config, state and slash commands.

Single source of truth for modes, effort levels, durations and conversation
IDs, so config/state validation, slash commands and the agent argv builders
all agree on exactly what may reach an agent's argv. Every validator here
rejects a leading `-` so tampered persisted values can never inject CLI flags.
"""
from __future__ import annotations

import hashlib
import os
import re
import urllib.parse

# --- Agents -----------------------------------------------------------------

# Agents a chat may run, in picker order; config and state reject anything else.
AGENT_NAMES: tuple[str, ...] = ("agy", "claude")


# --- Effort -----------------------------------------------------------------

# `xhigh` exists on gemini-4-hydrogen/neon; `max` exists for Claude 5.5.
EFFORT_LEVELS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")


def is_valid_effort(raw: object) -> bool:
    """True for "" (agy default) or one of EFFORT_LEVELS."""
    return isinstance(raw, str) and (raw == "" or raw in EFFORT_LEVELS)


# --- Mode -------------------------------------------------------------------

# Bridge-only mode: ask before edits/commands. ACP routes those asks to Telegram
# approval buttons; print mode can't ask, so it just drops the permission bypass.
ASK_MODE = "ask"
# The agent CLI modes (`agents.agy.options.CLI_MODES`) plus ASK_MODE, in that order.
BRIDGE_MODES: tuple[str, ...] = ("auto", "accept-edits", "plan", ASK_MODE)
# Legacy bridge values kept for backwards compatibility with old config/state.
MODE_ALIASES: dict[str, str] = {"code": "auto"}
ACCEPTED_MODES: frozenset[str] = frozenset({"", *BRIDGE_MODES, *MODE_ALIASES})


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


# --- Durations (`--print-timeout`) -------------------------------------------

DEFAULT_PRINT_TIMEOUT = "15m"
# ACP approval buttons auto-deny after this long without a tap.
DEFAULT_PERMISSION_TIMEOUT = "5m"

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


# --- Conversation IDs ---------------------------------------------------------

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,127}$")


def is_valid_conversation_id(raw: object) -> bool:
    """argv-safe agy conversation ID (UUID-like; never starts with ``-``)."""
    return isinstance(raw, str) and bool(_CONVERSATION_ID_RE.match(raw))


# --- Workspace paths ----------------------------------------------------------

_DRIVE_PREFIX_RE = re.compile(r"^/[A-Za-z]:")
_DRIVE_RELATIVE_RE = re.compile(r"^[A-Za-z]:(?![\\/])")
_DRIVE_HOST_RE = re.compile(r"^[A-Za-z]:$")


def _normalize_workspace_uri(uri: str) -> str:
    """Local filesystem path for a workspace URI or path; "" when unusable."""
    if not uri or not isinstance(uri, str):
        return ""
    if uri[:5].lower() == "file:":
        parsed = urllib.parse.urlsplit(uri)
        host = parsed.netloc
        path = urllib.parse.unquote(parsed.path)
        if _DRIVE_HOST_RE.match(host):
            # Malformed "file://E:/foo" puts the drive in the authority.
            path = host + path
        elif host and host.lower() != "localhost":
            # UNC share: file://server/share/path → //server/share/path.
            return os.path.normpath(f"//{host}{path}")
    else:
        path = urllib.parse.unquote(uri)
    if _DRIVE_PREFIX_RE.match(path):
        path = path[1:]
    # "C:foo" is relative to the drive's current directory: never a stable workspace.
    if _DRIVE_RELATIVE_RE.match(path):
        return ""
    if not path:
        return ""
    return os.path.normpath(path)


def dir_hash(path: str) -> str:
    clean_path = _normalize_workspace_uri(path).replace("\\", "/").lower()
    return hashlib.md5(clean_path.encode("utf-8"), usedforsecurity=False).hexdigest()[:8]
