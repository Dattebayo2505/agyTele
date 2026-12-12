"""Opt-in live check of the launcher against the real `claude` CLI.

Set AGYTELE_LIVE_CLAUDE_BG=1 and AGYTELE_LIVE_CLAUDE_BG_DIR to an existing folder
that Claude Code already trusts. The test starts a real background session in a
fresh subfolder, then stops and removes it.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import uuid
from pathlib import Path

import pytest

from src.launcher.cli import ClaudeCli, resolve_claude, run_cli

_PARENT = os.environ.get("AGYTELE_LIVE_CLAUDE_BG_DIR", "")

pytestmark = pytest.mark.skipif(
    os.environ.get("AGYTELE_LIVE_CLAUDE_BG") != "1" or not os.path.isdir(_PARENT),
    reason="live claude --bg test: set AGYTELE_LIVE_CLAUDE_BG=1 and AGYTELE_LIVE_CLAUDE_BG_DIR",
)


async def test_start_list_url_stop_live():
    claude = resolve_claude("")
    assert claude, "claude not on PATH"
    cli = ClaudeCli(claude)
    folder = Path(_PARENT) / f"zz-agytele-live-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    short_id = ""
    try:
        short_id = await cli.start(str(folder), folder.name)
        sessions = {s.short_id: s for s in await cli.list_sessions()}
        assert sessions[short_id].kind == "background"

        url = None
        for _ in range(15):
            url = await cli.remote_url(short_id)
            if url:
                break
            await asyncio.sleep(2)
        assert url and url.startswith("https://claude.ai/code/session_")

        assert await cli.stop(short_id) is True
    finally:
        if short_id:
            await run_cli([claude, "rm", short_id], timeout=15)
        shutil.rmtree(folder, ignore_errors=True)


async def test_stop_then_resume_wakes_same_session_live():
    claude = resolve_claude("")
    assert claude, "claude not on PATH"
    cli = ClaudeCli(claude)
    folder = Path(_PARENT) / f"zz-agytele-live-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    short_id = ""
    try:
        short_id = await cli.start(str(folder), folder.name)
        session = {s.short_id: s for s in await cli.list_sessions()}[short_id]
        assert await cli.stop(short_id) is True

        # Resuming while the pid lingers starts a copy, so wait for the stop to land.
        stopped = None
        for _ in range(15):
            found = {s.short_id: s for s in await cli.list_sessions(include_stopped=True)}
            if short_id in found and found[short_id].pid is None:
                stopped = found[short_id]
                break
            await asyncio.sleep(1)
        assert stopped is not None, "session never showed as stopped"

        assert await cli.resume(session.session_id, str(folder)) == short_id
        running = {s.short_id: s for s in await cli.list_sessions()}
        assert running[short_id].pid is not None
    finally:
        if short_id:
            await run_cli([claude, "stop", short_id], timeout=15)
            await run_cli([claude, "rm", short_id], timeout=15)
        shutil.rmtree(folder, ignore_errors=True)
