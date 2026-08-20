"""Tests for src.agy_runner — subprocess spawn and argv construction."""
from __future__ import annotations

import asyncio
import stat
import sys
from pathlib import Path

import pytest

from src.agy_runner import AgyResult, run_agy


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
    assert isinstance(result, AgyResult)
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
    assert "--dangerously-skip-permissions" in args
    # NOTE: `plan` mode no longer wraps agy in a bwrap sandbox (removed
    # because it hung under the daemon's asyncio subprocess pipes — see
    # docs/design.md). It only changes the agent's instructions, so the
    # argv is identical to `code` mode aside from prompt/session flags.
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
    from src.agy_runner import _build_args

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


