"""Agent-neutral ACP turn: the driver loop, usage mapping and reply assembly.

`run_acp_turn` opens (or reuses) a session through an `AcpProfile`, applies the
chat's model/mode/effort, sends the prompt and waits for the turn to end, a
/stop, or the chat's /timeout (both of which send ``session/cancel``). The
profile translates ``session/update`` notifications into the stream-json event
shapes `src.core.turn.execute_turn` understands.

Text after a tool step starts a new reply segment; segments are joined with
`REPLY_SEPARATOR` so the parent's interim notes don't run into its answer.

Exit codes mirror print mode: 0 success, 1 agent/transport error, 3 +
``print_timeout`` for the chat's /timeout, 130 for a user stop.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import TYPE_CHECKING, Any, Protocol

from src.acp.client import (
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
from src.agents.base import TurnResult
from src.core.strings import t

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

LOG = logging.getLogger("antigravity_telegram_bridge")

# How long a cancelled prompt may take to report stopReason "cancelled".
_CANCEL_GRACE_S = 5.0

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


class UnknownModelError(Exception):
    """The requested model is not offered by the agent for this account."""


class AcpProfile(Protocol):
    """What differs per agent in one ACP turn: opening, settings and update translation."""

    label: str  # names the agent in error text, e.g. "agy acp"

    async def open(
        self, client: AcpClient, *, chat_dir: str, has_session: bool, session_id: str
    ) -> SessionRecord: ...

    async def apply(
        self, client: AcpClient, rec: SessionRecord, *, model: str, mode: str, effort: str
    ) -> None: ...

    def translate(self, update: dict[str, Any], seen_tools: set[str]) -> dict[str, Any] | None: ...


def _error_result(message: str, *, stderr: str = "", code: int = 1) -> TurnResult:
    return TurnResult(text="", exit_code=code, stderr=stderr or message, error=message)


async def run_acp_turn(
    client: AcpClient,
    profile: AcpProfile,
    prompt: str,
    *,
    chat_dir: str,
    has_session: bool,
    model: str,
    mode: str,
    effort: str = "",
    session_id: str = "",
    timeout: float | None = None,
    on_event: Callable[[dict], Awaitable[None]] | None = None,
    stop_event: asyncio.Event | None = None,
    on_permission: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None = None,
) -> TurnResult:
    """Run one prompt over ACP through `profile`. Raises AcpStartError if the agent can't be (re)started.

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
        rec = await profile.open(client, chat_dir=chat_dir, has_session=has_session,
                                 session_id=session_id)
        await emit({"event": "init", "conversation_id": rec.session_id})
        await profile.apply(client, rec, model=model, mode=mode, effort=effort)
    except AcpStartError:
        raise
    except UnknownModelError as exc:
        msg = f"invalid model selection (--model {exc.args[0]}): not offered by {profile.label}"
        return _error_result(msg)
    except AcpSessionNotFound as exc:
        return _error_result(exc.message)
    except AcpConnectionLost as exc:
        return _error_result(f"{profile.label} connection lost: {exc.message}")
    except AcpError as exc:
        return _error_result(f"{profile.label} error: {exc.message}")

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
        return _error_result(f"{profile.label} error: {exc.message}")

    prompt_task = asyncio.ensure_future(client.prompt(sid, [{"type": "text", "text": prompt}]))
    stop_task = asyncio.ensure_future(stop_event.wait()) if stop_event is not None else None
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout
    outcome = "done"

    async def handle(update: dict[str, Any]) -> None:
        if update.get("sessionUpdate") in ("tool_call", "tool_call_update") and segments[-1]:
            # Text after a tool step is a new reply, not a continuation of the last one.
            segments.append("")
        event = profile.translate(update, seen_tools)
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
                LOG.warning("%s session %s ignored session/cancel; closing it", profile.label, sid)
                prompt_task.cancel()
                await client.close_session(sid)
    except BaseException:
        # Daemon shutdown / task cancellation: tell the agent to stop working on this turn.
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
            error = f"{profile.label} error {exc.code}: {exc.message}"
        elif isinstance(exc, AcpConnectionLost):
            error = f"{profile.label} connection lost: {exc.message}"
        else:
            error = f"{profile.label} error: {exc}"
    usage = map_usage(response.get("usage"))
    stop_reason = response.get("stopReason") if isinstance(response.get("stopReason"), str) else ""
    await emit({"event": "result", "result": {
        "conversation_id": sid, "response": text, "usage": usage,
        "finished_reason": stop_reason, "error": error,
    }})

    if outcome == "stopped":
        return TurnResult(
            text=(text + "\n\n" if text else "") + t("stopped_by_user"),
            exit_code=130, stderr="[stopped by user]", usage=usage,
            finished_reason="interrupted",
        )
    if outcome == "timeout":
        return TurnResult(
            text=text, exit_code=3, stderr=f"{profile.label} turn timed out after {timeout}s",
            usage=usage, finished_reason="print_timeout",
        )
    if error:
        return TurnResult(text=text, exit_code=1, stderr=error, usage=usage, error=error)
    if stop_reason == "cancelled":
        # Cancelled by the agent itself (we didn't ask): report it like a stop.
        return TurnResult(text=text, exit_code=130, stderr="[cancelled by agent]", usage=usage,
                         finished_reason="interrupted")
    return TurnResult(text=text, exit_code=0, stderr="", usage=usage, finished_reason=stop_reason)
