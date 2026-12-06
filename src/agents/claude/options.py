"""Claude adapter constants and the bridge-mode -> Claude permission-mode mapping."""
from __future__ import annotations

from src.core.options import ASK_MODE, normalize_mode

# Bridge mode -> claude-agent-acp `session/set_mode` id.
CLAUDE_MODE_IDS: dict[str, str] = {
    "auto": "bypassPermissions",
    "accept-edits": "acceptEdits",
    "plan": "plan",
    ASK_MODE: "default",
}

DEFAULT_ADAPTER = "claude-agent-acp"
# Background subagents would report back out of turn; this keeps them inside it, like agy.
ADAPTER_ENV: dict[str, str] = {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}
ADAPTER_PACKAGE = "@agentclientprotocol/claude-agent-acp@0.115.0"

# Used until the adapter has reported the account's own list.
FALLBACK_MODELS: list[tuple[str, str]] = [
    ("default", "Default"), ("opus", "Opus"), ("sonnet", "Sonnet"), ("fable", "Fable"), ("haiku", "Haiku"),
]
DEFAULT_MODEL = "default"


def resolve_claude_mode(mode: object) -> str:
    """The Claude permission mode for a bridge mode: unset or invalid -> ``"bypassPermissions"``."""
    return CLAUDE_MODE_IDS.get(normalize_mode(mode) or "auto", "bypassPermissions")
