"""Tests for src.agents.agy.print_runner — subprocess spawn and argv construction."""
from __future__ import annotations

import asyncio
import json
import stat
import sys
from pathlib import Path

import pytest

from src.agents.agy.print_runner import run_agy
from src.agents.base import TurnResult


def make_stub(tmp_path: Path, name: str, body: str) -> Path:
    """Create an executable `agy` stand-in that runs `body` as Python.

    run_agy takes a single argv[0] string, so the Python script is wrapped
    in a launcher the OS can execute directly: a .cmd on Windows, a chmod
    +x shell script elsewhere.
    """
    script = tmp_path / f"{name}_impl.py"
    script.write_text(body, encoding="utf-8")

    if sys.platform == "win32":
        launcher = tmp_path / f"{name}.cmd"
        launcher.write_text(
            f'@echo off\r\n"{sys.executable}" "{script}" %*\r\n',
            encoding="utf-8",
        )
    else:
        launcher = tmp_path / name
        launcher.write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n',
            encoding="utf-8",
        )
        launcher.chmod(
            launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
        )
    return launcher


@pytest.fixture
def fake_agy(tmp_path: Path) -> Path:
    """An agy stand-in that echoes a plain-text reply."""
    return make_stub(tmp_path, "agy", "print('fake reply')\n")


async def test_run_agy_returns_stdout_text(fake_agy: Path, tmp_path: Path) -> None:
    result = await run_agy(
        prompt="hello",
        chat_dir=str(tmp_path),
        has_session=False,
        model="",
        mode="code",
        agy_path=str(fake_agy),
    )
    assert isinstance(result, TurnResult)
    assert result.exit_code == 0
    assert result.text.strip() == "fake reply"


async def test_run_agy_surfaces_nonzero_exit(tmp_path: Path) -> None:
    script = make_stub(
        tmp_path,
        "agy-fail",
        "import sys\nprint('boom', file=sys.stderr)\nsys.exit(1)\n",
    )
    result = await run_agy(
        prompt="x",
        chat_dir=str(tmp_path),
        has_session=False,
        model="",
        mode="code",
        agy_path=str(script),
    )
    assert result.exit_code == 1
    assert "boom" in result.stderr
    assert result.text == ""


async def test_run_agy_builds_argv(tmp_path: Path) -> None:
    captured = tmp_path / "argv.txt"
    script = make_stub(
        tmp_path,
        "agy-record",
        "import sys\n"
        "with open(r'" + str(captured) + "', 'w', encoding='utf-8') as f:\n"
        "    f.write('\\n'.join(sys.argv[1:]))\n"
        "print('ok')\n",
    )

    workdir = tmp_path / "work"
    workdir.mkdir()
    await run_agy(
        prompt="hi",
        chat_dir=str(workdir),
        has_session=True,
        model="gemini-2.5-pro",
        mode="plan",
        agy_path=str(script),
    )
    args = captured.read_text().splitlines()
    assert "-p" in args and "hi" in args
    assert "--continue" in args
    assert "--model" in args and "gemini-2.5-pro" in args
    # BUG-RUN-01: plan mode is now enforced by agy's own `--mode plan`, so
    # permission prompts must not be bypassed there.
    assert "--dangerously-skip-permissions" not in args
    assert args[args.index("--mode") + 1] == "plan"
    # NOTE: `plan` mode no longer wraps agy in a bwrap sandbox (removed
    # because it hung under the daemon's asyncio subprocess pipes — see
    # docs/design.md).
    assert "--sandbox" not in args
    assert "--print-timeout" in args


async def test_run_agy_uses_new_project_for_fresh_session(tmp_path: Path) -> None:
    captured = tmp_path / "argv.txt"
    script = make_stub(
        tmp_path,
        "agy-record",
        "import sys\n"
        "with open(r'" + str(captured) + "', 'w', encoding='utf-8') as f:\n"
        "    f.write('\\n'.join(sys.argv[1:]))\n"
        "print('ok')\n",
    )

    workdir = tmp_path / "work"
    workdir.mkdir()
    await run_agy(
        prompt="hi",
        chat_dir=str(workdir),
        has_session=False,
        model="",
        mode="code",
        agy_path=str(script),
    )
    args = captured.read_text().splitlines()
    assert "--new-project" in args
    assert "--continue" not in args


async def test_run_agy_returns_timeout_result(tmp_path: Path) -> None:
    script = make_stub(tmp_path, "agy-hang", "import time\ntime.sleep(5)\n")

    result = await run_agy(
        prompt="x",
        chat_dir=str(tmp_path),
        has_session=False,
        model="",
        mode="code",
        agy_path=str(script),
        timeout=0.3,
    )
    assert result.exit_code == 124
    assert "timed out" in result.stderr
    assert result.text == ""


async def test_run_agy_no_timeout_by_default(fake_agy: Path, tmp_path: Path) -> None:
    result = await run_agy(
        prompt="x",
        chat_dir=str(tmp_path),
        has_session=False,
        model="",
        mode="code",
        agy_path=str(fake_agy),
    )
    assert result.exit_code == 0
    assert result.text.strip() == "fake reply"


def test_build_args_plan_mode_has_no_os_level_sandbox(monkeypatch) -> None:
    """`plan` mode used to wrap agy in a bwrap sandbox; that was removed
    (it hung under the daemon's asyncio subprocess pipes — see
    docs/design.md). `plan` only changes the agent's own instructions, it
    does not provide OS-level isolation. Guard against silently
    reintroducing a broken/partial sandbox wrapper."""
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    from src.agents.agy.print_runner import _build_args

    args = _build_args(
        agy_path="/usr/bin/agy",
        prompt="run-security-scan",
        has_session=False,
        model="gemini-2.5-pro",
        mode="plan",
        print_timeout="15m",
        chat_dir="/home/i/chat_workspace",
    )

    assert args[0] == "/usr/bin/agy"
    assert "bwrap" not in args
    assert "--sandbox" not in args
    assert "-p" in args and "run-security-scan" in args


async def test_run_agy_with_stop_event(tmp_path: Path) -> None:
    import asyncio
    script = make_stub(tmp_path, "agy-long", "import time\ntime.sleep(5)\n")
    stop = asyncio.Event()
    asyncio.get_running_loop().call_later(0.1, stop.set)

    result = await run_agy(
        prompt="test stop",
        chat_dir=str(tmp_path),
        has_session=False,
        model="",
        mode="code",
        agy_path=str(script),
        stop_event=stop,
    )
    assert result.exit_code == 130
    assert "stopped" in result.stderr.lower() or "stopped" in result.text.lower()


async def test_run_agy_timeout_preserves_partial_stdout(tmp_path: Path) -> None:
    script = make_stub(
        tmp_path,
        "agy-partial-hang",
        "import sys, time\n"
        "sys.stdout.write('partial output before timeout\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(5)\n",
    )

    result = await run_agy(
        prompt="test timeout partial",
        chat_dir=str(tmp_path),
        has_session=False,
        model="",
        mode="code",
        agy_path=str(script),
        timeout=0.3,
    )
    assert result.exit_code == 124
    assert "partial output before timeout" in result.text
    assert "timed out" in result.stderr


async def test_run_agy_timeout_with_stop_event_preserves_partial_stdout(tmp_path: Path) -> None:
    script = make_stub(
        tmp_path,
        "agy-partial-hang-stop",
        "import sys, time\n"
        "sys.stdout.write('partial output with stop event\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(5)\n",
    )

    stop = asyncio.Event()  # not triggered, so it hits timeout
    result = await run_agy(
        prompt="test timeout partial with stop",
        chat_dir=str(tmp_path),
        has_session=False,
        model="",
        mode="code",
        agy_path=str(script),
        timeout=0.3,
        stop_event=stop,
    )
    assert result.exit_code == 124
    assert "partial output with stop event" in result.text
    assert "timed out" in result.stderr




# --- BUG-RUN-01 / BUG-MOD-01: argv mode & effort handling -------------------

def _argv(**overrides: object) -> list[str]:
    from src.agents.agy.print_runner import _build_args

    kwargs: dict[str, object] = dict(
        agy_path="agy", prompt="hi", has_session=False, model="",
        mode="", print_timeout="15m",
    )
    kwargs.update(overrides)
    return _build_args(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize("mode", ["", "code", "auto", "AUTO", "bogus"])
def test_build_args_auto_modes_skip_permissions(mode: str) -> None:
    args = _argv(mode=mode)
    assert args[args.index("--mode") + 1] == "auto"
    assert "--dangerously-skip-permissions" in args


def test_build_args_plan_mode_never_skips_permissions() -> None:
    args = _argv(mode="plan")
    assert args[args.index("--mode") + 1] == "plan"
    assert "--dangerously-skip-permissions" not in args


def test_build_args_accept_edits_passes_through() -> None:
    args = _argv(mode="accept-edits")
    assert args[args.index("--mode") + 1] == "accept-edits"
    assert "--dangerously-skip-permissions" in args


def test_build_args_suffixed_model_with_explicit_effort_strips_suffix() -> None:
    args = _argv(model="gemini-4-hydrogen-high", effort="xhigh")
    assert args[args.index("--model") + 1] == "gemini-4-hydrogen"
    assert args[args.index("--effort") + 1] == "xhigh"


def test_build_args_suffixed_model_without_effort_passes_as_is() -> None:
    args = _argv(model="gemini-4-hydrogen-high")
    assert args[args.index("--model") + 1] == "gemini-4-hydrogen-high"
    assert "--effort" not in args


def test_build_args_plain_model_with_effort() -> None:
    args = _argv(model="gemini-4-neon", effort="max")
    assert args[args.index("--model") + 1] == "gemini-4-neon"
    assert args[args.index("--effort") + 1] == "max"


def test_build_args_orchestrator_never_sends_effort() -> None:
    args = _argv(model="gemini-pro-orchestrator", effort="high")
    assert args[args.index("--model") + 1] == "gemini-pro-orchestrator"
    assert "--effort" not in args


def test_build_args_rejects_flag_like_values() -> None:
    args = _argv(model="--evil", effort="--evil", has_session=True, conversation_id="-x")
    assert "--evil" not in args
    assert "-x" not in args
    assert "--continue" in args


def test_build_args_normalizes_bare_print_timeout() -> None:
    args = _argv(print_timeout="100")
    assert args[args.index("--print-timeout") + 1] == "100s"
    args = _argv(print_timeout="garbage")
    assert args[args.index("--print-timeout") + 1] == "15m"


def test_build_args_uses_conversation_id() -> None:
    cid = "0f8c2a1e-1234-4abc-9def-0123456789ab"
    args = _argv(has_session=True, conversation_id=cid)
    assert args[args.index("--conversation") + 1] == cid
    assert "--continue" not in args


# --- BUG-RUN-02 / BUG-RUN-03: stream-json parsing ----------------------------

async def _noop_event(_: dict) -> None:
    return None


def _json_stub(tmp_path: Path, name: str, lines_code: str) -> Path:
    """Stub emitting stream-json; `lines_code` is Python that writes to `out`."""
    return make_stub(
        tmp_path, name,
        "import sys, json\nout = sys.stdout.buffer\n" + lines_code + "out.flush()\n",
    )


async def _run_stream(script: Path, tmp_path: Path, **kw: object) -> TurnResult:
    kw.setdefault("on_event", _noop_event)
    return await run_agy(
        prompt="x", chat_dir=str(tmp_path), has_session=False, model="",
        mode="code", agy_path=str(script), **kw,  # type: ignore[arg-type]
    )


async def test_run_agy_survives_3mib_json_line(tmp_path: Path) -> None:
    script = _json_stub(
        tmp_path, "agy-big",
        "big = {'event': 'step_update', 'step_update': {'step_type': 'tool', "
        "'pad': 'x' * (3 * 1024 * 1024)}}\n"
        "out.write(json.dumps(big).encode() + b'\\n')\n"
        "out.write(json.dumps({'event': 'result', 'result': {'response': 'final answer'}})"
        ".encode() + b'\\n')\n",
    )
    result = await asyncio.wait_for(_run_stream(script, tmp_path, timeout=30), timeout=60)
    assert result.exit_code == 0
    assert result.text == "final answer"


async def test_iter_lines_drops_oversized_line_and_continues() -> None:
    from src.acp.proc import iter_lines

    reader = asyncio.StreamReader()
    reader.feed_data(b"short\n" + b"y" * 5000 + b"\nafter\ntail")
    reader.feed_eof()
    lines = [line async for line in iter_lines(reader, max_line_bytes=1000)]
    assert lines == [b"short\n", b"after\n", b"tail"]


async def test_run_agy_on_event_exception_does_not_lose_result(tmp_path: Path) -> None:
    script = _json_stub(
        tmp_path, "agy-cb",
        "out.write(json.dumps({'event': 'result', 'result': {'response': 'kept', "
        "'usage': {'input_tokens': 5}}}).encode() + b'\\n')\n",
    )

    async def boom(_: dict) -> None:
        raise RuntimeError("callback failure")

    result = await _run_stream(script, tmp_path, on_event=boom)
    assert result.exit_code == 0
    assert result.text == "kept"
    assert result.usage == {"input_tokens": 5}


async def test_run_agy_null_result_and_dict_error(tmp_path: Path) -> None:
    script = _json_stub(
        tmp_path, "agy-null",
        "out.write(b'{\"event\": \"result\", \"result\": null}\\n')\n"
        "out.write(b'[1, 2]\\n')\n"
        "out.write(json.dumps({'event': 'result', 'result': {'response': None, "
        "'error': {'code': 400, 'status': 'INVALID_ARGUMENT'}}}).encode() + b'\\n')\n"
        "out.flush()\n"
        "sys.exit(1)\n",
    )
    result = await _run_stream(script, tmp_path)
    assert result.exit_code == 1
    assert result.text == ""
    assert "INVALID_ARGUMENT" in result.error
    assert "INVALID_ARGUMENT" in result.stderr


async def test_run_agy_captures_finished_reason_and_denied_actions(tmp_path: Path) -> None:
    script = _json_stub(
        tmp_path, "agy-pt",
        "out.write(json.dumps({'event': 'result', 'result': {'response': 'partial', "
        "'finished_reason': 'print_timeout', 'denied_actions': ['edit .env']}})"
        ".encode() + b'\\n')\n"
        "out.flush()\n"
        "sys.stderr.write('[agy] print timeout\\n')\n"
        "sys.exit(3)\n",
    )
    result = await _run_stream(script, tmp_path)
    assert result.exit_code == 3
    assert result.finished_reason == "print_timeout"
    assert result.denied_actions == ("edit .env",)
    assert result.text == "partial"


async def test_run_agy_timeout_preserves_text_delta(tmp_path: Path) -> None:
    script = _json_stub(
        tmp_path, "agy-delta",
        "for part in ('Hello ', 'world'):\n"
        "    out.write(json.dumps({'event': 'step_update', 'step_update': "
        "{'step_type': 'agent_response', 'text_delta': part}}).encode() + b'\\n')\n"
        "out.flush()\n"
        "import time\ntime.sleep(5)\n",
    )
    result = await _run_stream(script, tmp_path, timeout=1.0)
    assert result.exit_code == 124
    assert result.text == "Hello world"


# --- BUG-RUN-05: bounded plain-text capture -----------------------------------

async def test_run_agy_caps_plain_stdout_on_utf8_boundary(tmp_path: Path) -> None:
    from src.agents.agy.print_runner import _STDOUT_CAP_BYTES

    # 3-byte chars so the byte cap falls mid-character; ~2 MiB in total.
    script = make_stub(
        tmp_path, "agy-flood",
        "import sys\nsys.stdout.buffer.write(('\\u20ac' * (700 * 1024)).encode('utf-8'))\n",
    )
    result = await run_agy(
        prompt="x", chat_dir=str(tmp_path), has_session=False, model="",
        mode="code", agy_path=str(script), timeout=60,
    )
    assert result.exit_code == 0
    body, _, banner = result.text.partition("\n\n")
    assert banner == "[output truncated at 512KiB]"
    assert "\ufffd" not in body
    assert len(body.encode("utf-8")) <= _STDOUT_CAP_BYTES
    assert set(body) == {"\u20ac"}


# --- BUG-RUN-04: cancellation & stop leave nothing behind ----------------------

def _pid_alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
        handle = kernel32.OpenProcess(0x00100000 | 0x1000, False, pid)
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _wait_dead(pid: int, timeout: float = 10.0) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if not _pid_alive(pid):
            return True
        await asyncio.sleep(0.1)
    return not _pid_alive(pid)


def _other_tasks() -> list[asyncio.Task]:
    current = asyncio.current_task()
    return [task for task in asyncio.all_tasks() if task is not current and not task.done()]


def _pid_stub(tmp_path: Path, name: str, extra: str = "") -> tuple[Path, Path]:
    pid_file = tmp_path / f"{name}.pid"
    script = make_stub(
        tmp_path, name,
        "import os, sys, time\n"
        # `extra` runs first so its output is already in the pipe once the pid is visible.
        + extra
        + f"open(r'{pid_file}.tmp', 'w').write(str(os.getpid()))\n"
        f"os.replace(r'{pid_file}.tmp', r'{pid_file}')\n"
        "time.sleep(30)\n",
    )
    return script, pid_file


async def _read_pid(pid_file: Path) -> int:
    for _ in range(600):  # generous: interpreter start-up is slow on a loaded CI box
        if pid_file.exists() and pid_file.read_text().strip():
            return int(pid_file.read_text())
        await asyncio.sleep(0.05)
    raise AssertionError("stub never wrote its pid")


async def test_run_agy_external_cancel_kills_child_and_leaks_no_tasks(tmp_path: Path) -> None:
    script, pid_file = _pid_stub(tmp_path, "agy-cancel")
    task = asyncio.create_task(run_agy(
        prompt="x", chat_dir=str(tmp_path), has_session=False, model="",
        mode="code", agy_path=str(script), stop_event=asyncio.Event(),
    ))
    pid = await _read_pid(pid_file)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=15)
    assert await _wait_dead(pid)
    await asyncio.sleep(0)
    assert _other_tasks() == []


async def test_run_agy_stop_event_drains_stderr_and_leaks_no_tasks(tmp_path: Path) -> None:
    script, pid_file = _pid_stub(
        tmp_path, "agy-stopdrain",
        "sys.stderr.write('err-before-stop\\n'); sys.stderr.flush()\n",
    )
    stop = asyncio.Event()

    async def trigger() -> None:
        await _read_pid(pid_file)
        await asyncio.sleep(0.3)
        stop.set()

    trigger_task = asyncio.create_task(trigger())
    result = await asyncio.wait_for(run_agy(
        prompt="x", chat_dir=str(tmp_path), has_session=False, model="",
        mode="code", agy_path=str(script), stop_event=stop,
    ), timeout=20)
    await trigger_task
    assert result.exit_code == 130
    assert result.finished_reason == "interrupted"
    assert "err-before-stop" in result.stderr
    assert "[stopped by user]" in result.stderr
    assert await _wait_dead(int(pid_file.read_text()))
    await asyncio.sleep(0)
    assert _other_tasks() == []


async def test_run_agy_resolves_agy_path_via_which(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.agents.agy.print_runner as runner

    seen: list[str] = []

    async def fake_exec(*args: str, **_: object) -> object:
        seen.extend(args)
        raise OSError("not spawned")

    monkeypatch.setattr(
        runner.shutil, "which", lambda p: r"C:\tools\agy.CMD" if p == "agy" else None
    )
    monkeypatch.setattr(runner.asyncio, "create_subprocess_exec", fake_exec)
    result = await run_agy(
        prompt="x", chat_dir=".", has_session=False, model="", mode="", agy_path="agy",
    )
    assert result.exit_code == -1
    assert seen[0] == r"C:\tools\agy.CMD"


# --- Subagent turns: separate the parent's interim replies --------------------

_FIXTURES = Path(__file__).parent / "fixtures"


def _replay_stub(tmp_path: Path, fixture: str) -> Path:
    """Stub that replays a captured stream-json file verbatim."""
    path = _FIXTURES / fixture
    return _json_stub(tmp_path, "agy-replay", f"out.write(open({str(path)!r}, 'rb').read())\n")


async def test_run_agy_separates_interim_replies_of_parallel_subagents(tmp_path: Path) -> None:
    result = await _run_stream(_replay_stub(tmp_path, "print_subagents_parallel.jsonl"), tmp_path)
    assert result.exit_code == 0
    parts = result.text.split("\n\n")
    assert parts[0].startswith("Spawned both subagents") and parts[0].endswith("Waiting for both to finish.")
    assert parts[1] == "Subagent A finished. Still waiting for Subagent B (`90180a98-c8c9-4963-bc21-8b8825e2d0`)."
    assert parts[2] == "Both subagents have finished. Here is what each subagent said verbatim:"
    assert "**Subagent B**" in result.text and result.text.endswith("containing 'beta'.`")


async def test_run_agy_separates_interim_reply_of_single_subagent(tmp_path: Path) -> None:
    result = await _run_stream(_replay_stub(tmp_path, "print_subagent_question.jsonl"), tmp_path)
    assert result.text == (
        "I have spawned the subagent to ask the question and create `q.txt`. Waiting for it to finish."
        "\n\nI wrote 'none' to q.txt because the ask_question tool received no answer."
    )


def _frames_stub(tmp_path: Path, frames: list[dict]) -> Path:
    """Stub that emits `frames` as stream-json lines."""
    data = tmp_path / "frames.jsonl"
    data.write_text("".join(json.dumps(f) + "\n" for f in frames), encoding="utf-8")
    return _json_stub(tmp_path, "agy-frames", f"out.write(open({str(data)!r}, 'rb').read())\n")


def _reply(index: int, delta: str) -> dict:
    return {"event": "step_update", "step_update": {
        "step_index": index, "step_type": "agent_response", "state": "ACTIVE", "text_delta": delta}}


async def test_run_agy_prefers_result_response_when_stream_disagrees(tmp_path: Path) -> None:
    frames = [_reply(1, "first\n"), _reply(3, "second\n"),
              {"event": "result", "result": {"response": "authoritative"}}]
    result = await _run_stream(_frames_stub(tmp_path, frames), tmp_path)
    assert result.text == "authoritative"


async def test_run_agy_single_reply_keeps_result_response_verbatim(tmp_path: Path) -> None:
    frames = [_reply(1, "Hello"), _reply(1, " world\n"),
              {"event": "result", "result": {"response": "Hello world\n"}}]
    result = await _run_stream(_frames_stub(tmp_path, frames), tmp_path)
    assert result.text == "Hello world\n"


async def test_run_agy_tool_step_starts_new_reply_segment(tmp_path: Path) -> None:
    # No step_index here: the intervening tool step alone marks the boundary.
    frames = [
        {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Looking.\n"}},
        {"event": "step_update", "step_update": {"step_type": "tool", "state": "DONE", "tool_name": "view_file"}},
        {"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Found it.\n"}},
        {"event": "result", "result": {"response": "Looking.\nFound it.\n"}},
    ]
    result = await _run_stream(_frames_stub(tmp_path, frames), tmp_path)
    assert result.text == "Looking.\n\nFound it."
