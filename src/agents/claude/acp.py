"""Claude's ACP profile for `src.acp.turn.run_acp_turn` (claude-agent-acp 0.115.0).

Updates become the same stream-json event shapes agy's profile produces:

==================================  =========================================
ACP update                          synthetic event
==================================  =========================================
``Agent`` tool call                 ``subagent`` ACTIVE (again on new role/type),
                                    DONE on completed/failed
call with ``parentToolUseId``       ``subagent_child`` ACTIVE only
other tool call                     ``tool`` ACTIVE, then DONE
``agent_message_chunk``             ``agent_response`` ACTIVE + text_delta
``agent_thought_chunk``             ``thinking`` ACTIVE
``usage_update``                    (none; rate-limit windows and context recorded)
==================================  =========================================

The "Remote Control connected" notice is cut from reply text and its URL kept in
`remote_url`. The adapter usually sends it before the first prompt, so the agent
also reads it from updates outside a turn (`ClaudeAgent._on_unsolicited`).
"""
from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from src.acp.client import (
    INVALID_PARAMS,
    AcpClient,
    AcpRpcError,
    AcpSessionNotFound,
    SessionRecord,
)
from src.acp.turn import UnknownModelError, text_of
from src.agents.claude.options import resolve_claude_mode

LOG = logging.getLogger("antigravity_telegram_bridge")

_REMOTE_MARKER = "Remote Control connected"
_REMOTE_URL_RE = re.compile(r"https://claude\.ai/code/session_[A-Za-z0-9]+")
_REMOTE_LINE_PREFIXES = ("> **Remote Control connected", "> Run /remote-control")
_SUBAGENT_TOOL = "Agent"
_ASK_TOOL = "AskUserQuestion"


def _claude_meta(update: dict[str, Any]) -> dict[str, Any]:
    meta = update.get("_meta")
    cc = meta.get("claudeCode") if isinstance(meta, dict) else None
    return cc if isinstance(cc, dict) else {}


def _str(val: object) -> str:
    return val if isinstance(val, str) else ""


def _tool_name(update: dict[str, Any]) -> str:
    return (_str(_claude_meta(update).get("toolName")) or _str(update.get("name"))
            or _str(update.get("title")) or "unknown")


def _subagent_key(raw_input: dict[str, Any]) -> tuple[str, str]:
    return _str(raw_input.get("description")), _str(raw_input.get("subagent_type"))


def strip_remote_control(text: str) -> tuple[str, str | None]:
    """(text without the Remote Control notice, its URL) — untouched text and None if absent."""
    if _REMOTE_MARKER not in text:
        return text, None
    match = _REMOTE_URL_RE.search(text)
    lines = text.splitlines(keepends=True)
    drop = {i for i, line in enumerate(lines) if line.startswith(_REMOTE_LINE_PREFIXES)}
    for i in sorted(drop):
        j = i - 1
        while j >= 0 and j not in drop and not lines[j].strip():
            drop.add(j)
            j -= 1
        j = i + 1
        while j < len(lines) and j not in drop and not lines[j].strip():
            drop.add(j)
            j += 1
    kept = "".join(line for i, line in enumerate(lines) if i not in drop)
    return kept, match.group(0) if match else None


class ClaudeAcpProfile:
    """Claude's side of `run_acp_turn`. One instance per turn: it collects the turn's
    Remote Control URL and rate-limit windows for the agent to read afterwards."""

    label = "claude"

    def __init__(self, on_opened: Callable[[str], Awaitable[None]] | None = None) -> None:
        # Awaited with the session id after a new or reopened session, before any prompt.
        self.on_opened = on_opened
        self.remote_url: str | None = None
        # window ("five_hour", "seven_day", ...) -> (utilization 0..1, resetsAt epoch seconds)
        self.rate_limits: dict[str, tuple[float, int]] = {}
        # (tokens in context, context window or 0) from the latest usage_update. The adapter
        # counts the last main-chain call's input + output + cache, so subagents are left out.
        self.context: tuple[int, int] | None = None
        self._subagents: dict[str, tuple[str, str]] = {}

    async def open(
        self, client: AcpClient, *, chat_dir: str, has_session: bool, session_id: str
    ) -> SessionRecord:
        # The freshness check (reopen after an outside turn) is the agent's job, before this.
        fresh = not (session_id and client.attached(session_id))
        if session_id:
            try:
                rec = await client.open_session(session_id, chat_dir)
            except AcpSessionNotFound as exc:
                raise AcpSessionNotFound(
                    f"Claude session {session_id} not found ({exc.message})") from exc
        else:
            rec = await client.new_session(chat_dir)
        if fresh and self.on_opened is not None:
            await self.on_opened(rec.session_id)
        return rec

    async def apply(
        self, client: AcpClient, rec: SessionRecord, *, model: str, mode: str, effort: str
    ) -> None:
        """Bring the session to the chat's settings, sending only what changed."""
        if model:
            if rec.available_models and model not in rec.available_models:
                raise UnknownModelError(model)
            if model != rec.current_model:
                try:
                    await client.set_model(rec, model)
                except AcpRpcError as exc:
                    if exc.code == INVALID_PARAMS:
                        raise UnknownModelError(model) from exc
                    raise
        # After the model: switching it can change the offered effort levels.
        if effort and effort in rec.thought_levels and effort != rec.thought_level:
            try:
                await client.set_thought_level(rec, effort)
            except AcpRpcError as exc:
                LOG.warning("claude rejected effort %r: %s", effort, exc.message)
        mode_id = resolve_claude_mode(mode)
        if mode_id != rec.current_mode:
            try:
                await client.set_mode(rec, mode_id)
            except AcpRpcError as exc:
                if mode_id in ("plan", "default"):
                    raise  # never run a read-only/ask turn in a more permissive mode
                LOG.warning("claude rejected mode %r (%s); keeping %r", mode_id, exc.message,
                            rec.current_mode)

    def _record_rate_limits(self, update: dict[str, Any]) -> None:
        meta = update.get("_meta")
        limit = meta.get("_claude/rateLimit") if isinstance(meta, dict) else None
        windows = limit.get("unifiedWindows") if isinstance(limit, dict) else None
        if not isinstance(windows, dict):
            return
        out: dict[str, tuple[float, int]] = {}
        for name, win in windows.items():
            if not isinstance(win, dict):
                continue
            util, resets = win.get("utilization"), win.get("resetsAt")
            if isinstance(util, (int, float)) and isinstance(resets, (int, float)):
                out[name] = (float(util), int(resets))
        if out:
            self.rate_limits = out

    def _record_context(self, update: dict[str, Any]) -> None:
        used, size = update.get("used"), update.get("size")
        if isinstance(used, int) and not isinstance(used, bool):
            ok_size = isinstance(size, int) and not isinstance(size, bool) and size > 0
            self.context = (max(0, used), size if ok_size else 0)

    def _step(self, update: dict[str, Any], name: str, call_id: str) -> dict[str, Any]:
        """The step_update body for a tool call, before its state is known."""
        parent = _str(_claude_meta(update).get("parentToolUseId"))
        if parent:
            # Never DONE, so turn.py doesn't count it as one of the parent's tool calls.
            return {"step_type": "subagent_child", "tool_name": name, "subagent_id": parent,
                    "awaiting_user": update.get("status") == "pending" and name == _ASK_TOOL}
        raw = update.get("rawInput") if isinstance(update.get("rawInput"), dict) else {}
        if name == _SUBAGENT_TOOL:
            role, type_name = self._subagents.get(call_id, ("", ""))
            # step_index lets turn.py replace this spawn's label when the role arrives late.
            return {"step_type": "subagent", "tool_name": name, "step_index": call_id,
                    "subagent_info": {"subagents": [{"role": role, "type_name": type_name}]}}
        return {"step_type": "tool", "tool_name": name, "tool_info": {"parameters": raw},
                "subagent": False}

    def _translate_tool(self, update: dict[str, Any], seen_tools: set[str]) -> dict[str, Any] | None:
        call_id = _str(update.get("toolCallId"))
        status = update.get("status")
        name = _tool_name(update)
        is_spawn = name == _SUBAGENT_TOOL and not _claude_meta(update).get("parentToolUseId")
        changed = False
        if is_spawn and isinstance(update.get("rawInput"), dict):
            # rawInput fills in over several updates; frames without it keep what we had.
            key = _subagent_key(update["rawInput"])
            changed = self._subagents.get(call_id, ("", "")) != key
            self._subagents[call_id] = key
        step = self._step(update, name, call_id)
        if status in ("completed", "failed"):
            if call_id and call_id in seen_tools:
                seen_tools.discard(call_id)
                if step["step_type"] == "subagent_child":
                    return None
                return {"event": "step_update", "step_update": {**step, "state": "DONE"}}
            return None
        if call_id and call_id in seen_tools:
            if is_spawn and changed:
                return {"event": "step_update", "step_update": {**step, "state": "ACTIVE"}}
            return None
        if update.get("sessionUpdate") == "tool_call" or status in ("pending", "in_progress"):
            if call_id:
                seen_tools.add(call_id)
            return {"event": "step_update", "step_update": {**step, "state": "ACTIVE"}}
        return None

    def translate(self, update: dict[str, Any], seen_tools: set[str]) -> dict[str, Any] | None:
        """ACP session/update -> stream-json-shaped event, or None if not shown."""
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            text, url = strip_remote_control(text_of(update.get("content")))
            if url:
                self.remote_url = url
            if not text.strip() and text != text_of(update.get("content")):
                return None  # the chunk was only the Remote Control notice
            return {"event": "step_update", "step_update": {
                "step_type": "agent_response", "state": "ACTIVE", "text_delta": text}}
        if kind == "agent_thought_chunk":
            return {"event": "step_update", "step_update": {"step_type": "thinking", "state": "ACTIVE"}}
        if kind in ("tool_call", "tool_call_update"):
            return self._translate_tool(update, seen_tools)
        if kind == "usage_update":
            self._record_rate_limits(update)
            self._record_context(update)
        return None
