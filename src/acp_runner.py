"""One bridge turn over ACP, returning the same `AgyResult` as print mode.

`run_agy_acp` opens (or reuses) the chat's ACP session, applies the chat's
model/mode/effort only when they differ from what the session already has,
sends the prompt and waits for the turn to end, a /stop, or the chat's
/timeout (both of which send ``session/cancel``).

ACP ``session/update`` notifications are translated into the stream-json
event shapes `src.core.turn.execute_agy` already understands, so the status
message, tool counter and conversation-ID bookkeeping are backend-agnostic:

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

Text after a tool step starts a new reply segment; segments are joined with
`REPLY_SEPARATOR` so the parent's interim notes don't run into its answer.

Exit codes mirror print mode: 0 success, 1 agent/transport error (retryable
unless the message says otherwise), 3 + ``print_timeout`` for the chat's
/timeout, 130 for a user stop.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from typing import TYPE_CHECKING, Any

from src.acp.client import (
    INVALID_PARAMS,
    SESSION_NOT_FOUND,
    AcpClient,
    AcpConnectionLost,
    AcpError,
    AcpRpcError,
    AcpSessionNotFound,
    AcpStartError,
    SessionListener,
    SessionRecord,
)
from src.core.options import EFFORT_LEVELS, is_valid_conversation_id
from src.agents.agy.options import (
    is_orchestrator_model,
    resolve_acp_mode,
    split_effort_suffix,
)
from src.agy_runner import AgyResult
from src.core.strings import t

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

LOG = logging.getLogger("antigravity_telegram_bridge")

# How long a cancelled prompt may take to report stopReason "cancelled".
_CANCEL_GRACE_S = 5.0
# Only these spawn subagents; other browser_* or *agent* tools are ordinary tools.
_SUBAGENT_TOOLS = frozenset({"invoke_subagent", "browser_subagent"})
# agy forwards a child's interactive steps under "<child-uuid>:call_…" ids.
_CHILD_CALL_RE = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}):call_", re.IGNORECASE)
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


class UnknownModelError(Exception):
    """The requested model is not offered by agy for this account."""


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


def _text_of(content: object) -> str:
    if isinstance(content, dict) and content.get("type") == "text":
        text = content.get("text")
        return text if isinstance(text, str) else ""
    return ""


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
        text = _text_of(update.get("content"))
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


def join_replies(segments: list[str]) -> str:
    """The turn's reply text: the parent's separate replies, in order, split by REPLY_SEPARATOR.

    A lone segment is returned untouched. Otherwise blank segments are dropped
    and edge newlines trimmed, so agy's own leading "\\n" doesn't stack on the separator.
    """
    if len(segments) <= 1:
        return segments[0] if segments else ""
    parts = [s.strip("\n") for s in segments if s.strip()]
    return REPLY_SEPARATOR.join(parts)


def _error_result(message: str, *, stderr: str = "", code: int = 1) -> AgyResult:
    return AgyResult(text="", exit_code=code, stderr=stderr or message, error=message)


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
) -> AgyResult:
    """Run one prompt over ACP. Raises AcpStartError if agy acp can't be (re)started.

    `timeout` is the chat's /timeout in seconds (None = unlimited); on expiry
    the turn is cancelled and reported as exit 3 / ``print_timeout``.
    """
    async def emit(event: dict[str, Any]) -> None:
        if on_event is None:
            return
        try:
            await on_event(event)
        except Exception as exc:  # noqa: BLE001 - a UI callback must never fail the turn
            LOG.debug("on_event callback failed: %s", exc)

    try:
        rec = await _open(client, chat_dir=chat_dir, has_session=has_session,
                          conversation_id=conversation_id)
        await emit({"event": "init", "conversation_id": rec.session_id})
        await apply_settings(client, rec, model=model, mode=mode, effort=effort)
    except AcpStartError:
        raise
    except UnknownModelError as exc:
        msg = f"invalid model selection (--model {exc.args[0]}): not offered by agy acp"
        return _error_result(msg)
    except AcpSessionNotFound as exc:
        return _error_result(exc.message)
    except AcpConnectionLost as exc:
        return _error_result(f"agy acp connection lost: {exc.message}")
    except AcpError as exc:
        return _error_result(f"agy acp error: {exc.message}")

    sid = rec.session_id
    segments: list[str] = [""]
    seen_tools: set[str] = set()
    permission_tasks: set[asyncio.Task[Any]] = set()

    async def permission(params: dict[str, Any]) -> dict[str, Any]:
        if on_permission is None:
            return {"outcome": {"outcome": "cancelled"}}
        task = asyncio.current_task()
        if task is not None:
            permission_tasks.add(task)
        try:
            return await on_permission(params)
        finally:
            if task is not None:
                permission_tasks.discard(task)

    listener = SessionListener(on_permission=permission)
    try:
        client.subscribe(sid, listener)
    except AcpError as exc:
        return _error_result(f"agy acp error: {exc.message}")

    prompt_task = asyncio.ensure_future(client.prompt(sid, [{"type": "text", "text": prompt}]))
    stop_task = asyncio.ensure_future(stop_event.wait()) if stop_event is not None else None
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout
    outcome = "done"

    async def handle(update: dict[str, Any]) -> None:
        if update.get("sessionUpdate") in ("tool_call", "tool_call_update") and segments[-1]:
            # Text after a tool step is a new reply, not a continuation of the last one.
            segments.append("")
        event = translate_update(update, seen_tools)
        if event is None:
            return
        delta = event.get("step_update", {}).get("text_delta")
        if delta:
            segments[-1] += delta
        await emit(event)

    async def pump() -> None:
        while not listener.updates.empty():
            await handle(listener.updates.get_nowait())

    try:
        while True:
            get_task = asyncio.ensure_future(listener.updates.get())
            watch = {prompt_task, get_task} | ({stop_task} if stop_task else set())
            remaining = None if deadline is None else max(0.0, deadline - loop.time())
            done, _ = await asyncio.wait(watch, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            if get_task in done:
                await handle(get_task.result())
            else:
                get_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await get_task
            await pump()
            if prompt_task in done:
                break
            if stop_task is not None and stop_task in done:
                outcome = "stopped"
                break
            if not done:
                outcome = "timeout"
                break

        if outcome != "done":
            await client.cancel(sid)
            # ACP: the client must answer pending permission requests with "cancelled".
            for task in list(permission_tasks):
                task.cancel()
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(asyncio.shield(prompt_task), timeout=_CANCEL_GRACE_S)
            await pump()
            if not prompt_task.done():
                # A turn that ignores cancel must not block the next one on this session.
                LOG.warning("agy acp session %s ignored session/cancel; closing it", sid)
                prompt_task.cancel()
                await client.close_session(sid)
    except BaseException:
        # Daemon shutdown / task cancellation: tell agy to stop working on this turn.
        if not prompt_task.done():
            prompt_task.cancel()
            with contextlib.suppress(Exception):
                await asyncio.shield(client.cancel(sid))
        raise
    finally:
        client.unsubscribe(sid, listener)
        for task in (stop_task, prompt_task):
            if task is not None and not task.done():
                task.cancel()
        for task in (stop_task, prompt_task):
            if task is not None:
                with contextlib.suppress(BaseException):
                    await task

    text = join_replies([s for s in segments if s])
    response: dict[str, Any] = {}
    error = ""
    if prompt_task.done() and not prompt_task.cancelled():
        exc = prompt_task.exception()
        if exc is None:
            response = prompt_task.result()
        elif isinstance(exc, AcpRpcError):
            if exc.code == SESSION_NOT_FOUND:
                client.forget_session(sid)  # worker gone; the retry re-attaches it
            error = f"agy acp error {exc.code}: {exc.message}"
        elif isinstance(exc, AcpConnectionLost):
            error = f"agy acp connection lost: {exc.message}"
        else:
            error = f"agy acp error: {exc}"
    usage = map_usage(response.get("usage"))
    stop_reason = response.get("stopReason") if isinstance(response.get("stopReason"), str) else ""
    await emit({"event": "result", "result": {
        "conversation_id": sid, "response": text, "usage": usage,
        "finished_reason": stop_reason, "error": error,
    }})

    if outcome == "stopped":
        return AgyResult(
            text=(text + "\n\n" if text else "") + t("stopped_by_user"),
            exit_code=130, stderr="[stopped by user]", usage=usage,
            finished_reason="interrupted",
        )
    if outcome == "timeout":
        return AgyResult(
            text=text, exit_code=3, stderr=f"agy acp turn timed out after {timeout}s",
            usage=usage, finished_reason="print_timeout",
        )
    if error:
        return AgyResult(text=text, exit_code=1, stderr=error, usage=usage, error=error)
    if stop_reason == "cancelled":
        # Cancelled by agy itself (we didn't ask): report it like a stop.
        return AgyResult(text=text, exit_code=130, stderr="[cancelled by agent]", usage=usage,
                         finished_reason="interrupted")
    return AgyResult(text=text, exit_code=0, stderr="", usage=usage, finished_reason=stop_reason)
