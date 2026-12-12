"""Tests for src.launcher.cli: parsers, argv builder and the async CLI wrapper."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.launcher.cli import (
    ClaudeCli,
    CliResult,
    LauncherError,
    NotTrustedError,
    build_resume_argv,
    build_start_argv,
    clean_env,
    extract_remote_url,
    parse_agents_json,
    parse_backgrounded,
    run_cli,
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


class FakeRunner:
    def __init__(self, results):
        self.results = list(results)
        self.calls = []

    async def __call__(self, argv, *, cwd=None, timeout):
        self.calls.append((argv, cwd, timeout))
        return self.results.pop(0)


async def test_start_runs_bg_in_folder_and_returns_id():
    fake = FakeRunner([CliResult(0, "backgrounded · 62f34698 · my proj\n", "Starting background service…\n")])
    cli = ClaudeCli("claude", runner=fake)
    assert await cli.start("E:/p/my proj", "my proj") == "62f34698"
    assert fake.calls == [(["claude", "--bg", "--name", "my proj", "--remote-control", "my proj"], "E:/p/my proj", 30)]


async def test_start_untrusted_raises():
    fake = FakeRunner([CliResult(1, "", "Workspace not trusted. Run claude in E:/p once and accept the trust prompt\n")])
    with pytest.raises(NotTrustedError):
        await ClaudeCli("claude", runner=fake).start("E:/p", "p")


async def test_start_error_skips_service_banner():
    fake = FakeRunner([CliResult(1, "", "Starting background service…\nboom happened\n")])
    with pytest.raises(LauncherError, match="boom happened"):
        await ClaudeCli("claude", runner=fake).start("E:/p", "p")


async def test_start_error_falls_back_to_stdout_then_default():
    fake = FakeRunner([CliResult(1, "\nstdout reason\n", "Starting background service…\n"),
                       CliResult(1, "", "Starting background service…\n")])
    cli = ClaudeCli("claude", runner=fake)
    with pytest.raises(LauncherError, match="stdout reason"):
        await cli.start("E:/p", "p")
    with pytest.raises(LauncherError, match="claude --bg failed"):
        await cli.start("E:/p", "p")


async def test_list_sessions_non_zero_is_launcher_error():
    fake = FakeRunner([CliResult(1, "", "error: unknown command 'agents'\n")])
    with pytest.raises(LauncherError, match="unknown command"):
        await ClaudeCli("claude", runner=fake).list_sessions()


async def test_list_sessions_parses_and_uses_argv():
    text = FIXTURES.joinpath("claude_agents.json").read_text(encoding="utf-8")
    fake = FakeRunner([CliResult(0, text, "")])
    sessions = await ClaudeCli("claude", runner=fake).list_sessions()
    assert len(sessions) == 3
    assert fake.calls == [(["claude", "agents", "--json"], None, 15)]


async def test_list_sessions_include_stopped_passes_all():
    fake = FakeRunner([CliResult(0, "[]", "")])
    assert await ClaudeCli("claude", runner=fake).list_sessions(include_stopped=True) == []
    assert fake.calls == [(["claude", "agents", "--json", "--all"], None, 15)]


def test_parse_agents_json_stopped_entry_has_no_pid_or_status():
    text = ('[{"id": "1a2b3c4d", "cwd": "E:/p/SchoolNotes", "kind": "background", "startedAt": 1796695426410,'
            ' "sessionId": "1a2b3c4d-0000-4000-8000-000000000001", "name": "SchoolNotes", "state": "stopped"}]')
    [s] = parse_agents_json(text)
    assert (s.pid, s.status, s.state, s.short_id, s.cwd) == (None, "", "stopped", "1a2b3c4d", "E:/p/SchoolNotes")


SID = "1a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d"
WOKE_OUT = (f"note: woke session {SID} with its saved options (--name, --remote-control, --model).\n"
            "backgrounded · 1a2b3c4d · SchoolNotes (idle — send a prompt to start)\n")
COPY_OUT = (f"note: session {SID} is already running in the background, so this started a copy as 9f8e7d6c\n"
            "backgrounded · 9f8e7d6c\n")


def test_build_resume_argv_has_no_other_flags():
    assert build_resume_argv("claude", SID) == ["claude", "--bg", "--resume", SID]


@pytest.mark.parametrize("bad", ["", "-rf", "a b", "x;y", "a" * 200])
def test_build_resume_argv_rejects_bad_ids(bad):
    with pytest.raises(LauncherError):
        build_resume_argv("claude", bad)


async def test_resume_invalid_id_never_runs_claude():
    fake = FakeRunner([])
    with pytest.raises(LauncherError):
        await ClaudeCli("claude", runner=fake).resume("--name", "E:/p")
    assert fake.calls == []


async def test_resume_wakes_same_session_in_its_folder():
    fake = FakeRunner([CliResult(0, WOKE_OUT, "Starting background service…\n")])
    assert await ClaudeCli("claude", runner=fake).resume(SID, "E:/p/SchoolNotes") == "1a2b3c4d"
    assert fake.calls == [(["claude", "--bg", "--resume", SID], "E:/p/SchoolNotes", 30)]


async def test_resume_copy_returns_the_new_short_id():
    fake = FakeRunner([CliResult(0, COPY_OUT, "")])
    assert await ClaudeCli("claude", runner=fake).resume(SID, "E:/p") == "9f8e7d6c"


async def test_resume_untrusted_raises():
    fake = FakeRunner([CliResult(1, "", "Workspace not trusted. Run claude in E:/p once and accept the trust prompt\n")])
    with pytest.raises(NotTrustedError):
        await ClaudeCli("claude", runner=fake).resume(SID, "E:/p")


async def test_resume_failure_surfaces_first_error_line():
    fake = FakeRunner([CliResult(1, "", "Starting background service…\nNo conversation found with session ID\n"),
                       CliResult(1, "\nstdout reason\n", ""),
                       CliResult(1, "", "Starting background service…\n"),
                       CliResult(0, "nothing useful\n", "")])
    cli = ClaudeCli("claude", runner=fake)
    with pytest.raises(LauncherError, match="No conversation found"):
        await cli.resume(SID, "E:/p")
    with pytest.raises(LauncherError, match="stdout reason"):
        await cli.resume(SID, "E:/p")
    with pytest.raises(LauncherError, match="claude --bg --resume failed"):
        await cli.resume(SID, "E:/p")
    with pytest.raises(LauncherError, match="nothing useful"):
        await cli.resume(SID, "E:/p")


async def test_stop_ok_and_already_gone_and_failure():
    fake = FakeRunner([CliResult(0, "stopped 62f34698\n", ""),
                       CliResult(1, "", "No session matching 62f34698\n"),
                       CliResult(2, "", "weird\n")])
    cli = ClaudeCli("claude", runner=fake)
    assert await cli.stop("62f34698") is True
    assert await cli.stop("62f34698") is False
    with pytest.raises(LauncherError):
        await cli.stop("62f34698")
    assert fake.calls[0] == (["claude", "stop", "62f34698"], None, 15)


async def test_last_activity_reads_the_transcript_without_running_claude(tmp_path, monkeypatch):
    import os

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    f = tmp_path / "projects" / "p" / "abc-123.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text("{}\n")
    os.utime(f, (1_700_000_000.0, 1_700_000_000.0))
    fake = FakeRunner([])
    cli = ClaudeCli("claude", runner=fake)
    assert await cli.last_activity("abc-123") == 1_700_000_000.0
    assert await cli.last_activity("gone") is None
    assert fake.calls == []


async def test_session_title_reads_the_transcript_without_running_claude(tmp_path, monkeypatch):
    from src.agents.claude import transcripts

    transcripts._TITLE_CACHE.clear()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    f = tmp_path / "projects" / "p" / "abc-123.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text('{"type":"user","message":{"role":"user","content":"Fix it"}}\n', encoding="utf-8")
    fake = FakeRunner([])
    cli = ClaudeCli("claude", runner=fake)
    assert await cli.session_title("abc-123") == "Fix it"
    assert await cli.session_title("abc-123", prompt_fallback=False) is None
    assert await cli.session_title("gone") is None
    assert fake.calls == []


async def test_remote_url_none_on_failure():
    fake = FakeRunner([CliResult(1, "", "boom")])
    assert await ClaudeCli("claude", runner=fake).remote_url("62f34698") is None


async def test_remote_url_extracted():
    text = FIXTURES.joinpath("claude_logs_rc.txt").read_text(encoding="utf-8")
    fake = FakeRunner([CliResult(0, text, "")])
    assert await ClaudeCli("claude", runner=fake).remote_url("62f34698") == "https://claude.ai/code/session_01EpbkAbc_d-9"
    assert fake.calls[0] == (["claude", "logs", "62f34698"], None, 15)


async def test_run_cli_cleans_env_and_decodes_utf8(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    script = "import os,sys; sys.stdout.buffer.write(('·' + str('CLAUDECODE' in os.environ)).encode('utf-8'))"
    res = await run_cli([sys.executable, "-c", script], timeout=15)
    assert res.stdout == "·False"


async def test_run_cli_timeout_raises():
    with pytest.raises(LauncherError, match="timed out"):
        await run_cli([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)


async def test_run_cli_missing_binary():
    with pytest.raises(LauncherError, match="not found"):
        await run_cli(["definitely-not-a-real-binary-xyz"], timeout=5)


def test_resolve_claude(tmp_path, monkeypatch):
    from src.launcher.cli import resolve_claude
    exe = tmp_path / "claude.exe"
    exe.write_text("")
    assert resolve_claude(str(exe)) == str(exe)
    monkeypatch.setattr("src.launcher.cli.shutil.which", lambda name: "/usr/bin/claude")
    assert resolve_claude("") == "/usr/bin/claude"
    assert resolve_claude(str(tmp_path / "missing")) == "/usr/bin/claude"


def _session():
    from src.launcher.cli import LaunchedSession
    return LaunchedSession(1, "62f34698", "62f34698-x", "proj", "E:/p", "background", "idle", "done", None)


def test_open_on_laptop_spawns_attach_with_clean_env(monkeypatch):
    import src.launcher.cli as cli_mod
    monkeypatch.setenv("CLAUDECODE", "1")
    calls = []
    monkeypatch.setattr(cli_mod.platform_compat, "spawn_terminal", lambda *a: calls.append(a))
    ClaudeCli("claude").open_on_laptop(_session())
    cwd, title, argv, env = calls[0]
    assert (cwd, title, argv) == ("E:/p", "proj", ["claude", "attach", "62f34698"])
    assert "CLAUDECODE" not in env


def test_open_on_laptop_wraps_oserror(monkeypatch):
    import src.launcher.cli as cli_mod

    def boom(*a):
        raise OSError("x")
    monkeypatch.setattr(cli_mod.platform_compat, "spawn_terminal", boom)
    with pytest.raises(LauncherError, match="x"):
        ClaudeCli("claude").open_on_laptop(_session())


@pytest.mark.parametrize("raw,want", [
    ("R&D", "R_D"),
    ("-foo", "foo"),
    ("  --x ", "x"),
    ("a`b;c", "a_b_c"),
    ("café", "café"),
    ("a" * 60, "a" * 40),
    ("---", "session"),
    ("", "session"),
])
def test_session_label(raw, want):
    from src.launcher.cli import session_label

    assert session_label(raw) == want


async def test_run_cli_missing_cwd_reports_folder(tmp_path):
    from src.launcher.cli import LauncherError, run_cli

    with pytest.raises(LauncherError, match="folder not found"):
        await run_cli([sys.executable, "-c", "pass"], cwd=str(tmp_path / "gone"), timeout=5)


def test_resolve_claude_warns_on_bad_path(tmp_path, monkeypatch, caplog):
    from src.launcher.cli import resolve_claude

    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/claude")
    with caplog.at_level("WARNING"):
        assert resolve_claude(str(tmp_path / "nope")) == "/usr/bin/claude"
    assert "claude_path" in caplog.text


def test_open_on_laptop_not_implemented_becomes_launcher_error(monkeypatch):
    from src.launcher.cli import ClaudeCli, LauncherError, LaunchedSession

    def boom(*a, **k):
        raise NotImplementedError

    monkeypatch.setattr("src.launcher.cli.platform_compat.spawn_terminal", boom)
    s = LaunchedSession(1, "62f34698", "sid", "n", "/tmp", "background", "", "", None)
    with pytest.raises(LauncherError):
        ClaudeCli("claude").open_on_laptop(s)


def test_build_resume_argv_with_name_adds_remote_control():
    assert build_resume_argv("claude", SID, name="proj") == [
        "claude", "--bg", "--resume", SID, "--name", "proj", "--remote-control", "proj"]


async def test_resume_with_name_turns_a_plain_conversation_into_an_rc_session():
    fake = FakeRunner([CliResult(0, WOKE_OUT, "")])
    assert await ClaudeCli("claude", runner=fake).resume(SID, "E:/p", name="p") == "1a2b3c4d"
    assert fake.calls == [(["claude", "--bg", "--resume", SID, "--name", "p", "--remote-control", "p"], "E:/p", 30)]
