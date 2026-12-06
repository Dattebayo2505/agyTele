"""agy's ACP profile: session opening, settings and update translation.

`run_agy_acp` runs one turn through the generic `src.acp.turn.run_acp_turn`,
returning the same `TurnResult` as print mode. ACP ``session/update``
notifications are translated into the stream-json event shapes
`src.core.turn.execute_turn` already understands:

==========================  ===============================================
ACP update                  synthetic event
==========================  ===============================================
(session opened)            ``{"event": "init", "conversation_id": sid}``
``tool_call``               ``step_update`` tool / ACTIVE (+ ``subagent``)
``tool_call_update`` done   ``step_update`` tool / DONE
``invoke_subagent`` call    ``step_update`` subagent / ACTIVE, then DONE
``<child-uuid>:call_…``     ``step_update`` subagent_child / ACTIVE only
``agent_message_chunk``     ``step_update`` agent_response / ACTIVE + text_delta
``agent_thought_chunk``     ``step_update`` thinking / ACTIVE
(prompt returned)           ``{"event": "result", "result": {...}}``
==========================  ===============================================
"""
from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING, Any

from src.acp.client import (
    INVALID_PARAMS,
    AcpClient,
    AcpRpcError,
    AcpSessionNotFound,
    SessionRecord,
)
from src.core.options import EFFORT_LEVELS, is_valid_conversation_id
from src.agents.agy.options import (
    is_orchestrator_model,
    resolve_acp_mode,
    split_effort_suffix,
)
from src.agents.base import TurnResult
from src.acp.turn import UnknownModelError, run_acp_turn, text_of

if TYPE_CHECKING:
    import asyncio
    from collections.abc import Awaitable, Callable

__all__ = ["AgyAcpProfile", "UnknownModelError", "apply_settings", "is_subagent_call",
           "plan_model", "run_agy_acp", "translate_update"]

LOG = logging.getLogger("antigravity_telegram_bridge")

# Only these spawn subagents; other browser_* or *agent* tools are ordinary tools.
_SUBAGENT_TOOLS = frozenset({"invoke_subagent", "browser_subagent"})
# agy forwards a child's interactive steps under "<child-uuid>:call_…" ids.
_CHILD_CALL_RE = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):call_", re.IGNORECASE)

def plan_model(desired: str, effort: str, rec: SessionRecord) -> tuple[str, str]:
    """(model id to select, thought level to set) for the chat's model + /effort.

    agy's ACP model ids carry the effort as a suffix (``gemini-4-hydrogen-low``),
    and selecting one also sets the thought level. An explicit /effort beats a
    pre-suffixed model, like ``--effort`` does in print mode. Raises
    UnknownModelError when the model isn't offered at all.
    """
    ids = rec.available_models
    effort = effort if effort in EFFORT_LEVELS else ""
    if desired and is_orchestrator_model(desired):
        effort = ""
    if not desired:
        # "" means agy's default: the model the session started with.
        base, _ = split_effort_suffix(rec.default_model)
        if effort and f"{base}-{effort}" in ids:
            return f"{base}-{effort}", ""
        level = effort if effort and effort in rec.thought_levels else ""
        return rec.default_model, level
    base, suffix = split_effort_suffix(desired)
    if effort and f"{base}-{effort}" in ids:
        return f"{base}-{effort}", ""
    if desired in ids:
        # Unsuffixed id: the effort, if offered, goes through the thought_level option.
        level = effort if effort and not suffix and effort in rec.thought_levels else ""
        return desired, level
    root = base if suffix else desired
    variants = [i for i in ids if split_effort_suffix(i)[0] == root]
    if variants:
        pref = effort or suffix or split_effort_suffix(rec.default_model)[1] or "high"
        pick = f"{root}-{pref}"
        return (pick if pick in variants else variants[0]), ""
    if not ids:
        return desired, effort  # agent gave no list; let it validate
    raise UnknownModelError(desired)


async def apply_settings(
    client: AcpClient, rec: SessionRecord, *, model: str, mode: str, effort: str
) -> None:
    """Bring the session to the chat's settings, sending only what changed."""
    model_id, level = plan_model(model, effort, rec)
    if model_id and model_id != rec.current_model:
        try:
            await client.set_model(rec, model_id)
        except AcpRpcError as exc:
            if exc.code == INVALID_PARAMS or "unknown model" in exc.message.lower():
                raise UnknownModelError(model_id) from exc
            raise
    if level and level != rec.thought_level:
        try:
            await client.set_thought_level(rec, level)
        except AcpRpcError as exc:
            LOG.warning("agy acp rejected thought level %r: %s", level, exc.message)
    mode_id = resolve_acp_mode(mode)
    if mode_id != rec.current_mode:
        try:
            await client.set_mode(rec, mode_id)
        except AcpRpcError as exc:
            if mode_id in ("plan", "default"):
                raise  # never run a read-only/ask turn in a more permissive mode
            LOG.warning("agy acp rejected mode %r (%s); keeping %r", mode_id, exc.message,
                        rec.current_mode)


def _tool_params(update: dict[str, Any]) -> dict[str, Any]:
    for key in ("rawInput", "args"):
        val = update.get(key)
        if isinstance(val, dict):
            return val
    return {}


def _child_id(update: dict[str, Any]) -> str:
    """The child session id of a call forwarded from a subagent, else ""."""
    call_id = update.get("toolCallId")
    match = _CHILD_CALL_RE.match(call_id) if isinstance(call_id, str) else None
    return match.group(1) if match else ""


def is_subagent_call(update: dict[str, Any]) -> bool:
    """A subagent spawn (invoke_subagent / browser_subagent) or a call forwarded from a child."""
    name = update.get("name") if isinstance(update.get("name"), str) else ""
    return name in _SUBAGENT_TOOLS or bool(_child_id(update))


def _subagent_info(update: dict[str, Any]) -> dict[str, Any]:
    # Same shape as print mode's subagent_info, limited to what the spawn's args carry.
    params = _tool_params(update)
    role, type_name = params.get("Role"), params.get("TypeName")
    return {"subagents": [{
        "role": role if isinstance(role, str) else "",
        "type_name": type_name if isinstance(type_name, str) else "",
    }]}


def _step(update: dict[str, Any], name: str) -> dict[str, Any]:
    """The step_update body for a tool call, before its state is known."""
    child = _child_id(update)
    if child:
        # Never DONE, so turn.py doesn't count it as one of the parent's tool calls.
        return {"step_type": "subagent_child", "tool_name": name, "subagent_id": child,
                "awaiting_user": update.get("status") == "pending" and name == "ask_question"}
    if name == "invoke_subagent":
        return {"step_type": "subagent", "tool_name": name, "subagent_info": _subagent_info(update)}
    return {"step_type": "tool", "tool_name": name,
            "tool_info": {"parameters": _tool_params(update)},
            "subagent": name in _SUBAGENT_TOOLS}


def translate_update(update: dict[str, Any], seen_tools: set[str]) -> dict[str, Any] | None:
    """ACP session/update -> stream-json-shaped event, or None if not shown.

    ``invoke_subagent`` becomes a print-mode ``subagent`` step (ACTIVE, then
    DONE with the same ``subagent_info``). A call forwarded from a child
    (``<child-uuid>:call_…``) becomes an ACTIVE-only ``subagent_child`` step
    carrying ``subagent_id`` and ``awaiting_user`` (a pending ``ask_question``).
    """
    kind = update.get("sessionUpdate")
    if kind == "agent_message_chunk":
        text = text_of(update.get("content"))
        return {"event": "step_update", "step_update": {
            "step_type": "agent_response", "state": "ACTIVE", "text_delta": text}}
    if kind == "agent_thought_chunk":
        return {"event": "step_update", "step_update": {"step_type": "thinking", "state": "ACTIVE"}}
    if kind in ("tool_call", "tool_call_update"):
        call_id = update.get("toolCallId") if isinstance(update.get("toolCallId"), str) else ""
        status = update.get("status")
        name = update.get("name") if isinstance(update.get("name"), str) else ""
        name = name or (update.get("title") if isinstance(update.get("title"), str) else "") or "unknown"
        step = _step(update, name)
        if status in ("completed", "failed"):
            if call_id and call_id in seen_tools:
                seen_tools.discard(call_id)
                if step["step_type"] == "subagent_child":
                    return None
                return {"event": "step_update", "step_update": {**step, "state": "DONE"}}
            return None
        if kind == "tool_call" or status in ("pending", "in_progress"):
            if call_id and call_id in seen_tools:
                return None  # a progress update for a call already shown
            if call_id:
                seen_tools.add(call_id)
            return {"event": "step_update", "step_update": {**step, "state": "ACTIVE"}}
    return None


async def _open(
    client: AcpClient, *, chat_dir: str, has_session: bool, conversation_id: str
) -> SessionRecord:
    if has_session and conversation_id:
        try:
            return await client.open_session(conversation_id, chat_dir)
        except AcpSessionNotFound as exc:
            # Phrased so turn.py's conversation-not-found handling clears the stale ID.
            raise AcpSessionNotFound(
                f"agy conversation {conversation_id} not found ({exc.message})"
            ) from exc
    if has_session:
        # Legacy state with no stored ID: continue the folder's latest session, like --continue.
        try:
            latest = await client.latest_session(chat_dir)
            if is_valid_conversation_id(latest):
                return await client.open_session(latest, chat_dir)
        except (AcpRpcError, AcpSessionNotFound) as exc:
            LOG.info("no resumable session for chat dir (%s); starting a new one", exc.message)
    return await client.new_session(chat_dir)


class AgyAcpProfile:
    """agy's side of `run_acp_turn`; stateless, so one instance can serve every turn."""

    label = "agy acp"

    async def open(
        self, client: AcpClient, *, chat_dir: str, has_session: bool, session_id: str
    ) -> SessionRecord:
        return await _open(client, chat_dir=chat_dir, has_session=has_session,
                           conversation_id=session_id)

    async def apply(
        self, client: AcpClient, rec: SessionRecord, *, model: str, mode: str, effort: str
    ) -> None:
        await apply_settings(client, rec, model=model, mode=mode, effort=effort)

    def translate(self, update: dict[str, Any], seen_tools: set[str]) -> dict[str, Any] | None:
        return translate_update(update, seen_tools)


async def run_agy_acp(
    client: AcpClient,
    prompt: str,
    *,
    chat_dir: str,
    has_session: bool,
    model: str,
    mode: str,
    effort: str = "",
    conversation_id: str = "",
    timeout: float | None = None,
    on_event: Callable[[dict], Awaitable[None]] | None = None,
    stop_event: asyncio.Event | None = None,
    on_permission: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
) -> TurnResult:
    """Run one prompt over agy acp. Raises AcpStartError if agy acp can't be (re)started.

    `timeout` is the chat's /timeout in seconds (None = unlimited); on expiry
    the turn is cancelled and reported as exit 3 / ``print_timeout``.
    """
    return await run_acp_turn(
        client, AgyAcpProfile(), prompt, chat_dir=chat_dir, has_session=has_session,
        model=model, mode=mode, effort=effort, session_id=conversation_id, timeout=timeout,
        on_event=on_event, stop_event=stop_event, on_permission=on_permission,
    )
