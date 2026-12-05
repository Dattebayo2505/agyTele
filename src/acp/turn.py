"""Agent-neutral pieces of one ACP turn: usage mapping and reply assembly."""
from __future__ import annotations

# Between the parent's separate replies (e.g. "spawned, waiting…" and the final answer).
REPLY_SEPARATOR = "\n\n"

# ACP PromptResponse.usage -> keys format_usage_footer reads.
_USAGE_KEYS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cachedReadTokens": "cache_read_tokens",
    "cachedWriteTokens": "cache_write_tokens",
    "thoughtTokens": "thinking_tokens",
    "totalTokens": "total_tokens",
}


def map_usage(usage: object) -> dict[str, int] | None:
    """ACP camelCase usage counters -> the bridge's snake_case footer keys."""
    if not isinstance(usage, dict):
        return None
    out: dict[str, int] = {}
    for src_key, dst_key in _USAGE_KEYS.items():
        val = usage.get(src_key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            out[dst_key] = int(val)
    return out or None


def text_of(content: object) -> str:
    if isinstance(content, dict) and content.get("type") == "text":
        text = content.get("text")
        return text if isinstance(text, str) else ""
    return ""


def join_replies(segments: list[str]) -> str:
    """The turn's reply text: the parent's separate replies, in order, split by REPLY_SEPARATOR.

    A lone segment is returned untouched. Otherwise blank segments are dropped
    and edge newlines trimmed, so agy's own leading "\\n" doesn't stack on the separator.
    """
    if len(segments) <= 1:
        return segments[0] if segments else ""
    parts = [s.strip("\n") for s in segments if s.strip()]
    return REPLY_SEPARATOR.join(parts)
