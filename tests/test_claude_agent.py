"""ClaudeAgent against tests/fake_acp_agent.py in its `--profile claude` mode."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from src.agents.base import TurnHooks, TurnRequest
from src.agents.claude.agent import ClaudeAgent
from src.agents.claude.sessions import _short_hash
from src.core.config import AgyConfig, Config, TelegramConfig

FAKE_AGENT = str(Path(__file__).with_name("fake_acp_agent.py"))


@pytest.fixture
def cfg() -> Config:
    return Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())


@pytest.fixture
def method_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "methods.log"
    monkeypatch.setenv("FAKE_ACP_LOG", str(path))
    monkeypatch.setenv("FAKE_ACP_REMOTE", "1")
    monkeypatch.delenv("CLAUDE_ACP_BIN", raising=False)
    return path


@pytest.fixture
async def claude_agent(tmp_path: Path, method_log: Path, cfg: Config):
    agent = ClaudeAgent(sys.executable, chats_root=tmp_path,
                        adapter_args=(FAKE_AGENT, "--profile", "claude"))
    await agent.start(cfg)
    yield agent
    await agent.close()


@pytest.fixture
def hooks() -> TurnHooks:
    return TurnHooks(stop_event=asyncio.Event())


def _req(cfg: Config, chat_dir: Path, *, prompt: str = "hello", session_id: str = "", model: str = "") -> TurnRequest:
    return TurnRequest(prompt=prompt, chat_dir=str(chat_dir), has_session=bool(session_id),
                       session_id=session_id, model=model, mode="auto", effort="", timeout="", cfg=cfg)


def _methods(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").split() if path.exists() else []


async def _turn(agent: ClaudeAgent, cfg: Config, chat_dir: Path, hooks: TurnHooks, **kw: str) -> tuple[str, str]:
    """(session id, reply text) of one turn."""
    sids: list[str] = []

    async def on_event(ev: dict) -> None:
        if ev.get("event") == "init":
            sids.append(ev["conversation_id"])

    hooks.on_event = on_event
    result = await agent.run_turn(_req(cfg, chat_dir, **kw), hooks)
    assert result.exit_code == 0, result.stderr
    return sids[0], result.text


async def test_turn_round_trip_records_remote_url_and_rate_limits(claude_agent, cfg, tmp_path, hooks) -> None:
    sid, text = await _turn(claude_agent, cfg, tmp_path, hooks)
    assert text == "hi"
    assert claude_agent.remote_url(sid).startswith("https://claude.ai/code/session_")
    assert claude_agent._rate is not None
    assert claude_agent._rate[1] == {"five_hour": (0.95, 1796493000), "seven_day": (0.72, 1796706000)}
    assert claude_agent.version() == "0.0.1"


async def test_turn_usage_carries_context_size(claude_agent, cfg, tmp_path, hooks) -> None:
    result = await claude_agent.run_turn(_req(cfg, tmp_path), hooks)
    assert result.usage is not None
    assert result.usage["context_tokens"] == 100 and result.usage["context_window"] == 1_000_000


async def test_freshness_reopens_session_changed_elsewhere(claude_agent, cfg, tmp_path, hooks, method_log) -> None:
    sid, _ = await _turn(claude_agent, cfg, tmp_path, hooks)
    await claude_agent._client.request("_fake/bump", {"sessionId": sid})  # a turn from a terminal
    before = len(_methods(method_log))
    await _turn(claude_agent, cfg, tmp_path, hooks, session_id=sid)
    turn2 = _methods(method_log)[before:]
    assert "session/close" in turn2 and "session/resume" in turn2
    assert turn2.index("session/close") < turn2.index("session/resume") < turn2.index("session/prompt")


async def _phone_turn(agent: ClaudeAgent, sid: str) -> None:
    """A Remote Control turn in the bridge's own adapter, then let the agent catch up."""
    before = agent._seen.get(sid)
    await agent._client.request("_fake/phone_turn", {"sessionId": sid})
    for _ in range(100):
        if agent._seen.get(sid) != before:
            return
        await asyncio.sleep(0.02)


async def test_phone_turn_keeps_session_open(claude_agent, cfg, tmp_path, hooks, method_log) -> None:
    # The phone turn ran in our own adapter, so the open session is current; closing it would end Remote Control.
    sid, _ = await _turn(claude_agent, cfg, tmp_path, hooks)
    await _phone_turn(claude_agent, sid)
    before = len(_methods(method_log))
    await _turn(claude_agent, cfg, tmp_path, hooks, session_id=sid)
    turn2 = _methods(method_log)[before:]
    assert "session/close" not in turn2 and "session/resume" not in turn2


async def test_terminal_turn_after_phone_turn_still_reopens(claude_agent, cfg, tmp_path, hooks, method_log) -> None:
    sid, _ = await _turn(claude_agent, cfg, tmp_path, hooks)
    await _phone_turn(claude_agent, sid)
    await claude_agent._client.request("_fake/bump", {"sessionId": sid})
    before = len(_methods(method_log))
    await _turn(claude_agent, cfg, tmp_path, hooks, session_id=sid)
    turn2 = _methods(method_log)[before:]
    assert turn2.index("session/close") < turn2.index("session/resume") < turn2.index("session/prompt")


async def test_no_reopen_when_unchanged(claude_agent, cfg, tmp_path, hooks, method_log) -> None:
    sid, _ = await _turn(claude_agent, cfg, tmp_path, hooks)
    before = len(_methods(method_log))
    await _turn(claude_agent, cfg, tmp_path, hooks, session_id=sid)
    turn2 = _methods(method_log)[before:]
    assert "session/close" not in turn2 and "session/resume" not in turn2
    assert "session/prompt" in turn2


async def test_model_set_via_config_option(claude_agent, cfg, tmp_path, hooks, method_log) -> None:
    _, text = await _turn(claude_agent, cfg, tmp_path, hooks, prompt="settings", model="haiku")
    assert "model=haiku" in text
    assert "session/set_config_option" in _methods(method_log)
    assert "session/set_model" not in _methods(method_log)
    assert ("haiku", "Haiku") in await claude_agent.list_models()


async def test_unavailable_when_adapter_missing(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("CLAUDE_ACP_BIN", raising=False)
    a = ClaudeAgent(str(tmp_path / "nope"))
    ok, reason = a.available()
    assert not ok and "not found" in reason


async def test_start_failure_turn_is_readable(tmp_path, cfg, hooks, monkeypatch) -> None:
    monkeypatch.delenv("CLAUDE_ACP_BIN", raising=False)
    a = ClaudeAgent(str(tmp_path / "nope"), chats_root=tmp_path)
    await a.start(cfg)
    result = await a.run_turn(_req(cfg, tmp_path), hooks)
    assert result.exit_code == 1 and result.stderr.startswith("claude unavailable:")
    assert a.classify(result) == "retryable"
    await a.close()


async def test_recent_projects_groups_by_cwd_skipping_temp(claude_agent, tmp_path, monkeypatch) -> None:
    # pytest's tmp_path is itself under the OS temp dir, so stand in a temp root beside the projects.
    monkeypatch.setattr("src.agents.claude.sessions._temp_root", lambda: str(tmp_path / "ostemp"))
    proj_a, proj_b = tmp_path / "alpha", tmp_path / "beta"
    scratch = str(tmp_path / "ostemp" / "scratch-run")
    await claude_agent._ensure()
    for sid, cwd, when in [("s-old", str(proj_a), "2026-12-01T10:00:00.000Z"),
                           ("s-new", str(proj_b), "2026-12-03T10:00:00.000Z"),
                           ("s-a2", str(proj_a), "2026-12-02T10:00:00.000Z"),
                           ("s-tmp", scratch, "2026-12-04T10:00:00.000Z")]:
        await claude_agent._client.request("_fake/add_session", {
            "sessionId": sid, "cwd": cwd, "title": f"title {sid}", "updatedAt": when})
    projects = await claude_agent.list_projects()
    assert [p["folder_name"] for p in projects] == ["beta", "alpha"]
    assert projects[1]["last_modified_time"] == "2026-12-02T10:00:00.000Z"
    chats = await claude_agent.list_sessions(str(proj_a))
    assert [c["conversation_id"] for c in chats] == ["s-a2", "s-old"]
    assert chats[0]["snippet"].endswith("] title s-a2") and chats[0]["workspace_uris"] == [str(proj_a)]
    assert await claude_agent.session_workspace("s-new") == (True, [str(proj_b)])
    assert await claude_agent.find_session_by_hash(_short_hash("s-old")) == "s-old"


async def test_release_session_closes_and_forgets(claude_agent, cfg, tmp_path, hooks, method_log) -> None:
    sid, _ = await _turn(claude_agent, cfg, tmp_path, hooks)
    assert claude_agent.remote_url(sid)
    before = len(_methods(method_log))
    await claude_agent.release_session(sid)
    assert "session/close" in _methods(method_log)[before:]
    assert claude_agent.remote_url(sid) == ""
    assert sid not in claude_agent._seen


async def test_holds_session_until_released(claude_agent, cfg, tmp_path, hooks) -> None:
    sid, _ = await _turn(claude_agent, cfg, tmp_path, hooks)
    assert claude_agent.holds_session(sid)
    assert not claude_agent.holds_session("other")
    await claude_agent.release_session(sid)
    assert not claude_agent.holds_session(sid)


async def test_last_activity_reads_the_transcript(claude_agent, tmp_path, monkeypatch) -> None:
    import os

    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    f = tmp_path / "home" / "projects" / "p" / "abc-123.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text("{}\n")
    os.utime(f, (1_700_000_000.0, 1_700_000_000.0))
    assert await claude_agent.last_activity("abc-123") == 1_700_000_000.0
    assert await claude_agent.last_activity("missing") is None


# ── Quota footer, /usage and /compact ──────────────────────────────────


def _with_snapshot(age_s: float) -> ClaudeAgent:
    import time

    now = time.time()
    agent = ClaudeAgent("claude-agent-acp")
    agent._rate = (now - age_s, {"five_hour": (0.95, int(now + 2 * 3600 + 10 * 60)),
                                 "seven_day": (0.72, int(now + 3 * 86400))})
    return agent


async def test_claude_footer_uses_most_used_window() -> None:
    assert await _with_snapshot(0).footer_quota("opus") == "Claude 5-hour quota: 95% used (resets in 2h10m)"


async def test_claude_footer_empty_when_snapshot_stale() -> None:
    assert await _with_snapshot(31 * 60).footer_quota("opus") == ""
    assert await ClaudeAgent("claude-agent-acp").footer_quota("opus") == ""


async def test_claude_usage_report_windows() -> None:
    assert await ClaudeAgent("claude-agent-acp").usage_report() is None
    windows = await _with_snapshot(12 * 60 + 5).usage_report()
    assert [w.name for w in windows] == ["5-hour limit", "Weekly limit"]
    assert [round(w.remaining_fraction, 2) for w in windows] == [0.05, 0.28]
    assert {w.group for w in windows} == {"Claude (seen 12m ago)"}
    assert all(w.reset_time.endswith("Z") for w in windows)


async def test_compact_sends_slash_compact(claude_agent, cfg, tmp_path, hooks, method_log) -> None:
    sid, _ = await _turn(claude_agent, cfg, tmp_path, hooks)
    assert await claude_agent.compact(sid, str(tmp_path)) == ("ok", 0)
    assert "prompt:/compact" in _methods(method_log)


async def test_prompt_waits_for_remote_control_to_start(claude_agent, cfg, tmp_path, hooks, method_log) -> None:
    # The adapter skips Remote Control on a busy session, so the first prompt must follow the notice.
    sid, _ = await _turn(claude_agent, cfg, tmp_path, hooks)
    assert "rc:busy" not in _methods(method_log)
    assert claude_agent.remote_url(sid).startswith("https://claude.ai/code/session_")


async def test_no_wait_once_remote_control_is_known_off(claude_agent, cfg, tmp_path, hooks, monkeypatch) -> None:
    import time

    monkeypatch.delenv("FAKE_ACP_REMOTE")  # read when the lazy adapter spawns, at the first turn
    claude_agent.remote_wait_s = 0.3
    await _turn(claude_agent, cfg, tmp_path, hooks)
    assert claude_agent._rc_expected is False
    started = time.monotonic()
    await _turn(claude_agent, cfg, tmp_path, hooks)  # another fresh session: no wait now
    assert time.monotonic() - started < 0.3


async def test_session_titled_like_its_folder_uses_transcript_title(claude_agent, tmp_path, monkeypatch) -> None:
    titles = {"s-launch": "Add a tree command"}
    monkeypatch.setattr("src.agents.claude.transcripts.session_title", lambda sid: titles.get(sid))
    proj = tmp_path / "myproj"
    await claude_agent._ensure()
    for sid, title, when in [("s-launch", "myproj", "2026-12-03T10:00:00.000Z"),
                             ("s-own", "Own title", "2026-12-02T10:00:00.000Z"),
                             ("s-none", "myproj", "2026-12-01T10:00:00.000Z")]:
        await claude_agent._client.request("_fake/add_session", {
            "sessionId": sid, "cwd": str(proj), "title": title, "updatedAt": when})
    chats = await claude_agent.list_sessions(str(proj))
    assert [c["title"] for c in chats] == ["Add a tree command", "Own title", "myproj"]
    assert chats[0]["snippet"].endswith("] Add a tree command")


async def test_failing_transcript_title_keeps_listed_title(claude_agent, tmp_path, monkeypatch) -> None:
    def boom(sid: str) -> str:
        raise OSError("locked")
    monkeypatch.setattr("src.agents.claude.transcripts.session_title", boom)
    proj = tmp_path / "myproj"
    await claude_agent._ensure()
    await claude_agent._client.request("_fake/add_session", {
        "sessionId": "s1", "cwd": str(proj), "title": "myproj", "updatedAt": "2026-12-03T10:00:00.000Z"})
    assert [c["title"] for c in await claude_agent.list_sessions(str(proj))] == ["myproj"]
