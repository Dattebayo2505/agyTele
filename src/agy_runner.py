"""Spawn the Antigravity CLI (`agy`) and capture its output.

agy print mode uses Go-style flags:
  agy -p "<prompt>" [--model <id>] [--effort <level>]
      [--conversation <id> | --continue | --new-project]
      [--mode auto|accept-edits|plan] [--dangerously-skip-permissions]
      [--print-timeout <duration>] [--output-format stream-json]

Without `on_event` the reply is plain text/markdown on stdout. With
`on_event` agy emits one stream-json event per line (`init`,
`step_update`, `result`), which are parsed and forwarded to the callback.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from contextlib import aclosing, suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from src.core import platform_compat as compat
from src.agy_options import (
    DEFAULT_PRINT_TIMEOUT,
    EFFORT_LEVELS,
    is_orchestrator_model,
    is_valid_conversation_id,
    normalize_duration_flag,
    resolve_cli_mode,
    skips_permissions,
    split_effort_suffix,
)
from src.core.strings import t

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

LOG = logging.getLogger("antigravity_telegram_bridge")

# Safety cap on stdout capture — prevents unbounded memory growth from
# runaway agy output. 512 KiB is generous (typical replies are 1–5KB).
_STDOUT_CAP_BYTES = 524_288  # 512 KiB
_STDOUT_CAP_LABEL = "512KiB"
# Only the tail of stderr is kept; the actual error is almost always last.
_STDERR_CAP_BYTES = 262_144  # 256 KiB
# A single stream-json line larger than this is dropped (not fatal).
_MAX_LINE_BYTES = 8 * 1024 * 1024
_READ_CHUNK_BYTES = 65_536
# How long to let pipes drain after the child exits or is killed.
_DRAIN_GRACE_S = 5.0


@dataclass(frozen=True)
class AgyResult:
    text: str
    exit_code: int
    stderr: str
    usage: dict[str, int] | None = None
    error: str = ""  # result.error from stream-json, coerced to str
    finished_reason: str = ""  # e.g. "print_timeout", "interrupted"
    denied_actions: tuple[str, ...] = ()  # soft-denied protected actions


def _build_args(
    *,
    agy_path: str,
    prompt: str,
    has_session: bool,
    model: str,
    mode: str,
    print_timeout: str,
    effort: str = "",
    chat_dir: str = "",
    conversation_id: str = "",
) -> list[str]:
    args = [agy_path, "-p", prompt]

    if has_session:
        # An ID that could be read as a flag must never reach argv.
        if conversation_id and is_valid_conversation_id(conversation_id):
            args.extend(["--conversation", conversation_id])
        else:
            args.append("--continue")
    else:
        args.append("--new-project")

    model = model if model and not model.startswith("-") else ""
    effort = effort if effort in EFFORT_LEVELS else ""
    if model and is_orchestrator_model(model):
        effort = ""  # Orchestrator ignores --effort; sending it is a conflict.
    elif model and effort:
        base, suffix = split_effort_suffix(model)
        if suffix:
            # Pre-suffixed slug plus an explicit /effort: the explicit choice wins.
            model = base
    if model:
        args.extend(["--model", model])
    if effort:
        args.extend(["--effort", effort])

    cli_mode = resolve_cli_mode(mode)
    args.extend(["--mode", cli_mode])
    # plan must stay read-only and ask must not auto-approve, so neither bypasses permissions.
    if skips_permissions(mode):
        args.append("--dangerously-skip-permissions")

    try:
        flag = normalize_duration_flag(print_timeout or DEFAULT_PRINT_TIMEOUT)
    except ValueError:
        flag = DEFAULT_PRINT_TIMEOUT
    args.extend(["--print-timeout", flag])
    return args


async def _iter_lines(
    stream: asyncio.StreamReader, *, max_line_bytes: int = _MAX_LINE_BYTES
) -> AsyncIterator[bytes]:
    """Yield newline-terminated lines without StreamReader's line-length limit.

    A line longer than `max_line_bytes` is discarded up to its newline and
    reading continues, so one huge event can never stall the pipe or hide
    the final `result` event.
    """
    buf = bytearray()
    discarding = False
    while True:
        chunk = await stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        start = 0
        while start < len(chunk):
            nl = chunk.find(b"\n", start)
            end = len(chunk) if nl < 0 else nl + 1
            if not discarding:
                buf += chunk[start:end]
                if len(buf) > max_line_bytes:
                    LOG.warning("agy output line exceeded %d bytes; dropped", max_line_bytes)
                    buf.clear()
                    discarding = True
            if nl < 0:
                break
            if discarding:
                discarding = False
            else:
                line = bytes(buf)
                buf.clear()
                yield line
            start = end
    if buf and not discarding:
        yield bytes(buf)


def _utf8_prefix(data: bytes | bytearray, limit: int) -> bytes:
    """First `limit` bytes of `data`, backed off so no UTF-8 sequence is split."""
    if len(data) <= limit:
        return bytes(data)
    cut = limit
    # Continuation bytes look like 0b10xxxxxx; a sequence is at most 4 bytes.
    while cut > 0 and limit - cut < 4 and (data[cut] & 0xC0) == 0x80:
        cut -= 1
    return bytes(data[:cut])


def _coerce_error(val: object) -> str:
    if val is None:
        return ""
    if isinstance(val, str):
        return val
    if isinstance(val, (dict, list)):
        try:
            return json.dumps(val, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(val)
    return str(val)


def _coerce_denied(val: object) -> tuple[str, ...]:
    if not isinstance(val, list):
        return ()
    return tuple(v if isinstance(v, str) else _coerce_error(v) for v in val)


async def _settle(tasks: list[asyncio.Task[Any]], grace: float) -> None:
    """Give `tasks` up to `grace` seconds to finish, then cancel and await the rest."""
    pending = {task for task in tasks if not task.done()}
    if pending and grace > 0:
        _, pending = await asyncio.wait(pending, timeout=grace)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)
    for task in tasks:
        # Retrieve exceptions so asyncio never logs "exception was never retrieved".
        if task.done() and not task.cancelled():
            task.exception()


async def _kill(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    try:
        await compat.kill_process_tree(process)
    except Exception as exc:  # noqa: BLE001 - best effort, fall back below
        LOG.debug("kill_process_tree failed: %s", exc)
    if process.returncode is None:
        with suppress(ProcessLookupError, OSError):
            process.kill()


async def run_agy(
    prompt: str,
    *,
    chat_dir: str,
    has_session: bool,
    model: str,
    mode: str,
    agy_path: str,
    timeout: float | None = None,
    print_timeout: str = DEFAULT_PRINT_TIMEOUT,
    effort: str = "",
    conversation_id: str = "",
    on_event: Callable[[dict], Awaitable[None]] | None = None,
    stop_event: asyncio.Event | None = None,
) -> AgyResult:
    """Run agy in print mode, optionally streaming JSON events to `on_event`.

    `timeout=None` means no asyncio-level timeout (agy's own
    `--print-timeout` still applies). Returns exit code 124 on timeout and
    130 when `stop_event` fires; the child process tree is killed in both
    cases, and also if this coroutine is cancelled.
    """
    # Resolving via PATH lets Windows launch .cmd/.bat shims for agy.
    exe = shutil.which(agy_path) or agy_path
    args = _build_args(
        agy_path=exe,
        prompt=prompt,
        has_session=has_session,
        model=model,
        mode=mode,
        print_timeout=print_timeout,
        effort=effort,
        chat_dir=chat_dir,
        conversation_id=conversation_id,
    )
    if on_event is not None:
        args.extend(["--output-format", "stream-json"])

    try:
        process = await asyncio.create_subprocess_exec(
            *args,
            cwd=chat_dir,
            env=os.environ.copy(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # Ensure agy runs in its own process group / job so the whole
            # tree can be killed on timeout or user stop.
            **compat.spawn_kwargs(),
        )
    except Exception as e:
        return AgyResult(text="", exit_code=-1, stderr=str(e))

    stdout_buf = bytearray()
    stdout_truncated = False
    stderr_buf = bytearray()
    stderr_truncated = False
    streamed_chunks: list[str] = []
    # The parent's distinct replies; subagent turns interleave "waiting..." replies with the answer.
    reply_segments: list[list[str]] = []
    segment_key: object = None
    final_text = ""
    final_error = ""  # API-level error from stream-json result event
    final_finished_reason = ""
    final_denied: tuple[str, ...] = ()
    final_usage: dict[str, int] | None = None

    async def handle_json_line(line: bytes) -> None:
        nonlocal final_text, final_error, final_finished_reason, final_denied, final_usage
        nonlocal segment_key
        try:
            data = json.loads(line.decode("utf-8", errors="replace"))
        except ValueError:
            return
        if not isinstance(data, dict):
            return
        # Capture state before the callback so a callback failure can't lose it.
        event = data.get("event")
        if event == "result":
            result_obj = data.get("result")
            if isinstance(result_obj, dict):
                response = result_obj.get("response")
                final_text = response if isinstance(response, str) else ""
                final_error = _coerce_error(result_obj.get("error"))
                reason = result_obj.get("finished_reason")
                final_finished_reason = reason if isinstance(reason, str) else ""
                final_denied = _coerce_denied(result_obj.get("denied_actions"))
                usage_obj = result_obj.get("usage")
                if isinstance(usage_obj, dict):
                    final_usage = usage_obj
        elif event == "step_update":
            su = data.get("step_update")
            delta = su.get("text_delta") if isinstance(su, dict) else None
            if isinstance(delta, str) and delta:
                streamed_chunks.append(delta)
                key = (su.get("step_type"), su.get("step_index"))
                if key != segment_key or not reply_segments:
                    reply_segments.append([])
                    segment_key = key
                reply_segments[-1].append(delta)
            elif isinstance(su, dict):
                # A tool, subagent or system step between replies ends the current one.
                segment_key = None
        try:
            await on_event(data)
        except Exception as exc:  # noqa: BLE001 - a UI callback must never kill the reader
            LOG.debug("on_event callback failed: %s", exc)

    async def read_stdout() -> None:
        nonlocal stdout_truncated
        assert process.stdout is not None
        if on_event is not None:
            async with aclosing(_iter_lines(process.stdout)) as lines:
                async for line in lines:
                    await handle_json_line(line)
            return
        while True:
            chunk = await process.stdout.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            if stdout_truncated:
                continue  # keep draining so the child never blocks on a full pipe
            # Keep a few bytes past the cap so _utf8_prefix can find a boundary.
            room = _STDOUT_CAP_BYTES + 4 - len(stdout_buf)
            stdout_buf.extend(chunk[:room])
            if len(stdout_buf) > _STDOUT_CAP_BYTES:
                stdout_truncated = True

    async def read_stderr() -> None:
        nonlocal stderr_truncated
        assert process.stderr is not None
        while True:
            chunk = await process.stderr.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            stderr_buf.extend(chunk)
            if len(stderr_buf) > _STDERR_CAP_BYTES:
                del stderr_buf[: len(stderr_buf) - _STDERR_CAP_BYTES]
                stderr_truncated = True

    def collected_text() -> str:
        if on_event is None:
            text = _utf8_prefix(stdout_buf, _STDOUT_CAP_BYTES).decode("utf-8", errors="replace")
            if stdout_truncated:
                text += f"\n\n[output truncated at {_STDOUT_CAP_LABEL}]"
            return text
        streamed = "".join(streamed_chunks)
        if len(reply_segments) > 1 and (not final_text or final_text == streamed):
            parts = ("".join(seg).strip("\n") for seg in reply_segments)
            return "\n\n".join(p for p in parts if p.strip())
        # A stream that disagrees with result.response can't be trusted to rebuild it.
        return final_text or streamed

    def collected_stderr(extra: str = "") -> str:
        out = stderr_buf.decode("utf-8", errors="replace")
        if stderr_truncated:
            out = "[stderr truncated]\n" + out
        # Merge API-level error into stderr so callers can log it.
        for part in (final_error, extra):
            if part:
                out = f"{out}\n{part}" if out else part
        return out

    reader_tasks = [
        asyncio.create_task(read_stdout()),
        asyncio.create_task(read_stderr()),
    ]
    wait_task = asyncio.create_task(process.wait())
    stop_task = asyncio.create_task(stop_event.wait()) if stop_event is not None else None
    helpers = [*reader_tasks, wait_task] + ([stop_task] if stop_task else [])
    loop = asyncio.get_running_loop()
    deadline = None if timeout is None else loop.time() + timeout
    outcome = "done"

    try:
        core = {*reader_tasks, wait_task}
        drain_deadline: float | None = None
        while core:
            # Once the child has exited only the drain grace applies, never the turn timeout.
            limit = drain_deadline if wait_task.done() else deadline
            remaining = None if limit is None else max(0.0, limit - loop.time())
            watch = set(core) | ({stop_task} if stop_task else set())
            done, _ = await asyncio.wait(
                watch, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
            )
            core -= done
            if not core:
                break
            if stop_task is not None and stop_task in done:
                outcome = "stopped"
                break
            if wait_task.done() and drain_deadline is None:
                # A grandchild holding the pipes open must not stall the turn forever.
                drain_deadline = loop.time() + _DRAIN_GRACE_S
            if not done:
                if wait_task.done():
                    break  # child already exited; abandon the stuck readers
                outcome = "timeout"
                break

        if outcome != "done":
            await _kill(process)
            # Let the readers collect whatever the child wrote before dying.
            await _settle([*reader_tasks, wait_task], _DRAIN_GRACE_S)
    finally:
        # Also runs on CancelledError, so a cancelled turn never orphans agy.
        await _kill(process)
        await _settle(helpers, 0.0 if process.returncode is not None else _DRAIN_GRACE_S)

    if outcome == "stopped":
        text = collected_text()
        text = (text + "\n\n" if text else "") + t("stopped_by_user")
        return AgyResult(
            text=text,
            exit_code=130,
            stderr=collected_stderr("[stopped by user]"),
            usage=final_usage,
            error=final_error,
            finished_reason="interrupted",
            denied_actions=final_denied,
        )
    if outcome == "timeout":
        return AgyResult(
            text=collected_text(),
            exit_code=124,
            stderr=collected_stderr(f"agy timed out after {timeout}s"),
            usage=final_usage,
            error=final_error,
            finished_reason=final_finished_reason or "timeout",
            denied_actions=final_denied,
        )

    exit_code = process.returncode if process.returncode is not None else -1
    return AgyResult(
        text=collected_text(),
        exit_code=exit_code,
        stderr=collected_stderr(),
        usage=final_usage,
        error=final_error,
        finished_reason=final_finished_reason,
        denied_actions=final_denied,
    )
