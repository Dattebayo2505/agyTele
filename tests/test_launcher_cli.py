"""Tests for src.launcher.cli: parsers, argv builder and the async CLI wrapper."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.launcher.cli import (
    LauncherError,
    build_start_argv,
    clean_env,
    extract_remote_url,
    parse_agents_json,
    parse_backgrounded,
)

FIXTURES = Path(__file__).parent / "fixtures"


def test_parse_agents_json_fixture():
    sessions = parse_agents_json(FIXTURES.joinpath("claude_agents.json").read_text(encoding="utf-8"))
    assert [s.kind for s in sessions] == ["background", "interactive", "background"]
    bg = sessions[0]
    assert (bg.short_id, bg.session_id, bg.name, bg.status, bg.state, bg.pid) == (
        "62f34698", "62f34698-fa2a-41c1-b5a2-a0cadaf4baa0", "probe1", "idle", "done", 67760)
    assert bg.started_at == datetime.fromtimestamp(1796695426410 / 1000, tz=timezone.utc)
    assert sessions[1].short_id == "" and sessions[1].state == ""


@pytest.mark.parametrize("text", ["", "Usage: claude agents", '{"a":1}'])
def test_parse_agents_json_rejects_non_array(text):
    with pytest.raises(LauncherError):
        parse_agents_json(text)


def test_parse_agents_json_skips_non_objects():
    assert parse_agents_json("[1, 2]") == []


def test_parse_backgrounded_with_hints():
    out = "backgrounded · be7d6990 · probe3 (idle — send a prompt to start)\n  claude attach be7d6990\n"
    assert parse_backgrounded(out) == "be7d6990"
    assert parse_backgrounded("Starting background service…\n") is None


def test_extract_remote_url_strips_ansi_and_takes_last():
    text = FIXTURES.joinpath("claude_logs_rc.txt").read_text(encoding="utf-8")
    assert extract_remote_url(text) == "https://claude.ai/code/session_01EpbkAbc_d-9"
    assert extract_remote_url("\x1b[2Kno link here") is None


def test_clean_env_strips_claude_vars():
    env = clean_env({"PATH": "p", "CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "x",
                     "AI_AGENT": "claude-code_1", "HOME": "h"})
    assert env == {"PATH": "p", "HOME": "h"}


def test_build_start_argv_names_remote_control():
    assert build_start_argv("claude", "my proj;x") == [
        "claude", "--bg", "--name", "my proj;x", "--remote-control", "my proj;x"]
