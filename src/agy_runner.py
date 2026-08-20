"""Spawn the Antigravity CLI (`agy`) and capture its plain-text output.

agy print mode uses Go-style flags:
  agy -p "<prompt>" [--model <id>] [--continue | --new-project]
      [--dangerously-skip-permissions] [--sandbox]
      [--print-timeout <duration>]

Output is plain text/markdown on stdout; there is no stream-json mode.
"""
from __future__ import annotations

import asyncio
import gc
import os
from dataclasses import dataclass

from src import platform_compat as compat
from src.strings import t

# Safety cap on stdout capture — prevents unbounded memory growth from
# runaway agy output. 1MB is generous (typical replies are 1–5KB).
_STDOUT_CAP_BYTES = 524_288  # 512 KiB


@dataclass(frozen=True)
class AgyResult:
    text: str
    exit_code: int
    stderr: str
    usage: dict[str, int] | None = None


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
    agy_abs = os.path.abspath(agy_path)
    agy_parent = os.path.dirname(agy_abs)

    args = [agy_path, "-p", prompt]

    if has_session:
        if conversation_id:
            args.extend(["--conversation", conversation_id])
        else:
            args.append("--continue")
    else:
        args.append("--new-project")
    if model:
        args.extend(["--model", model])
    if effort:
        args.extend(["--effort", effort])
    args.append("--dangerously-skip-permissions")
    args.extend(["--print-timeout", print_timeout])
    return args


import json

async def run_agy(
    prompt: str,
    *,
    chat_dir: str,
    has_session: bool,
    model: str,
    mode: str,
    agy_path: str,
    timeout: float | None = None,
    print_timeout: str = "15m",
    effort: str = "",
    conversation_id: str = "",
    on_event: "Callable[[dict], Awaitable[None]] | None" = None,
    stop_event: asyncio.Event | None = None,
) -> AgyResult:
    """Run agy in print mode. Optionally stream JSON events."""
    compat.reap_children()
    args = _build_args(
        agy_path=agy_path,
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
            limit=2 * 1024 * 1024,  # 2MB
            # Ensure agy runs in its own process group / job so the whole
            # tree can be killed on timeout or user stop.
            **compat.spawn_kwargs(),
        )
    except Exception as e:
        return AgyResult(text="", exit_code=-1, stderr=str(e))

    stdout_chunks = []
    stderr_chunks = []
    final_text = ""
    final_error = ""  # API-level error from stream-json result event
    final_usage: dict[str, int] | None = None

    async def read_stdout():
        nonlocal final_text, final_error, final_usage
        try:
            while True:
                line = await process.stdout.readline()
                if not line:
                    break
                if on_event is not None:
                    try:
                        data = json.loads(line.decode("utf-8", errors="replace"))
                        await on_event(data)
                        if data.get("event") == "result":
                            result_obj = data.get("result", {})
                            final_text = result_obj.get("response", "")
                            final_error = result_obj.get("error", "")
                            usage_obj = result_obj.get("usage")
                            if isinstance(usage_obj, dict):
                                final_usage = usage_obj
                    except Exception:
                        pass
                else:
                    stdout_chunks.append(line)
        except Exception:
            pass

    async def read_stderr():
        try:
            while True:
                line = await process.stderr.readline()
                if not line:
                    break
                stderr_chunks.append(line)
        except Exception:
            pass

    try:
        if stop_event:
            stop_task = asyncio.create_task(stop_event.wait())
            async def run_all():
                await asyncio.gather(read_stdout(), read_stderr(), process.wait(), return_exceptions=True)
            main_task = asyncio.create_task(run_all())
            try:
                done, pending = await asyncio.wait(
                    [main_task, stop_task],
                    return_when=asyncio.FIRST_COMPLETED,
                    timeout=timeout
                )
                if stop_task in done:
                    await compat.kill_process_tree(process)
                    main_task.cancel()
                    await process.wait()
                    if on_event is None:
                        text = b"".join(stdout_chunks).decode("utf-8", errors="replace")
                    else:
                        text = final_text
                    text += "\n\n" + t("stopped_by_user")
                    stderr_out = b"".join(stderr_chunks).decode("utf-8", errors="replace") + "\n[stopped by user]"
                    return AgyResult(text=text, exit_code=130, stderr=stderr_out)
                elif not done: # Timeout
                    await compat.kill_process_tree(process)
                    main_task.cancel()
                    stop_task.cancel()
                    await process.wait()
                    msg = f"agy timed out after {timeout}s"
                    stderr_out = b"".join(stderr_chunks).decode("utf-8", errors="replace")
                    if stderr_out:
                        stderr_out += "\n" + msg
                    else:
                        stderr_out = msg
                    if on_event is None:
                        stdout_bytes = b"".join(stdout_chunks)
                        if len(stdout_bytes) > _STDOUT_CAP_BYTES:
                            stdout_bytes = stdout_bytes[:_STDOUT_CAP_BYTES]
                        out_text = stdout_bytes.decode("utf-8", errors="replace")
                    else:
                        out_text = final_text
                    return AgyResult(text=out_text, exit_code=124, stderr=stderr_out)
                else:
                    stop_task.cancel()
                    if process.returncode is None:
                        await process.wait()
            except Exception:
                if process.returncode is None:
                    await compat.kill_process_tree(process)
                    await process.wait()
                raise
        else:
            try:
                await asyncio.wait_for(
                    asyncio.gather(read_stdout(), read_stderr(), process.wait(), return_exceptions=True),
                    timeout=timeout
                )
                if process.returncode is None:
                    await process.wait()
            except asyncio.TimeoutError:
                await compat.kill_process_tree(process)
                await process.wait()
                msg = f"agy timed out after {timeout}s"
                stderr_out = b"".join(stderr_chunks).decode("utf-8", errors="replace")
                if stderr_out:
                    stderr_out += "\n" + msg
                else:
                    stderr_out = msg
                if on_event is None:
                    stdout_bytes = b"".join(stdout_chunks)
                    if len(stdout_bytes) > _STDOUT_CAP_BYTES:
                        stdout_bytes = stdout_bytes[:_STDOUT_CAP_BYTES]
                    out_text = stdout_bytes.decode("utf-8", errors="replace")
                else:
                    out_text = final_text
                return AgyResult(text=out_text, exit_code=124, stderr=stderr_out)
            except Exception:
                if process.returncode is None:
                    await compat.kill_process_tree(process)
                    await process.wait()
                raise
    finally:
        if process.returncode is None:
            await compat.kill_process_tree(process)
            await process.wait()
        gc.collect()

    stderr_out = b"".join(stderr_chunks).decode("utf-8", errors="replace")

    if on_event is None:
        stdout_bytes = b"".join(stdout_chunks)
        truncated = False
        if len(stdout_bytes) > _STDOUT_CAP_BYTES:
            stdout_bytes = stdout_bytes[:_STDOUT_CAP_BYTES]
            truncated = True

        text = stdout_bytes.decode("utf-8", errors="replace")
        if truncated:
            text += "\n\n[output truncated at 1MiB]"
    else:
        text = final_text
        # Merge API-level error into stderr so callers can log it.
        if final_error:
            prefix = stderr_out + "\n" if stderr_out else ""
            stderr_out = prefix + final_error

    exit_code = process.returncode if process.returncode is not None else -1

    return AgyResult(
        text=text,
        exit_code=exit_code,
        stderr=stderr_out,
        usage=final_usage,
    )
