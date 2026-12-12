"""Tests for idle notices: the trackers, the notice messages, I:leave and the daemon check."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

import src.core.daemon as daemon
from src.agents import registry
from src.core import idle
from src.core.commands import handle_callback
from src.core.config import AgyConfig, Config, ConfigError, IdleConfig, TelegramConfig, load_config
from src.core.state import NO_AGENT, ChatState, State, scratch_dir
from src.core.telegram import CallbackQuery
from src.launcher import menu
from src.launcher.cli import LauncherError, LaunchedSession
from tests.fake_agent import FakeAgent

AFTER = 30 * 60.0


def _cfg(after: int = 30, launcher: bool = True) -> Config:
    from src.core.config import LauncherConfig

    return Config(
        telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]),
        agy=AgyConfig(default_workdir="/tmp"),
        launcher=LauncherConfig(enabled=launcher),
        idle=IdleConfig(after_minutes=after),
    )


def _session(short_id: str = "62f34698", state: str = "done", status: str = "idle",
             kind: str = "background", name: str = "agyTele") -> LaunchedSession:
    return LaunchedSession(pid=1, short_id=short_id, session_id=short_id + "-x", name=name, cwd="/tmp/x",
                           kind=kind, status=status, state=state, started_at=datetime.now(timezone.utc))


def _callbacks(keyboard: Any) -> list[str]:
    return [b.get("callback_data") or b.get("url") for row in keyboard for b in row]


# ── Trackers ─────────────────────────────────────────────────────────


def test_chat_without_a_turn_is_never_due() -> None:
    tr = idle.ChatIdleTracker()
    assert tr.due([1], AFTER, 10_000.0) == []


def test_chat_is_due_once_per_quiet_stretch() -> None:
    tr = idle.ChatIdleTracker()
    tr.touch(1, 0.0)
    assert tr.due([1], AFTER, AFTER - 1) == []
    assert tr.due([1], AFTER, AFTER) == [1]
    assert tr.due([1], AFTER, AFTER * 5) == []
    tr.touch(1, AFTER * 5)
    assert tr.due([1], AFTER, AFTER * 6) == [1]


def test_ineligible_chat_is_not_marked_told() -> None:
    tr = idle.ChatIdleTracker()
    tr.touch(1, 0.0)
    assert tr.due([], AFTER, AFTER) == []
    assert tr.due([1], AFTER, AFTER + 1) == [1]


def test_session_due_once_after_threshold_and_rearmed_by_work() -> None:
    tr = idle.SessionIdleTracker()
    s = _session()
    assert tr.due([s], AFTER, 0.0) == []
    assert tr.due([s], AFTER, AFTER) == [s]
    assert tr.due([s], AFTER, AFTER * 3) == []
    assert tr.due([_session(state="working", status="busy")], AFTER, AFTER * 3) == []
    assert tr.due([s], AFTER, AFTER * 4) == []
    assert tr.due([s], AFTER, AFTER * 5) == [s]


def test_waiting_session_counts_as_idle_and_interactive_is_ignored() -> None:
    tr = idle.SessionIdleTracker()
    blocked = _session(state="blocked")
    term = _session(short_id="", kind="interactive")
    tr.due([blocked, term], AFTER, 0.0)
    assert tr.due([blocked, term], AFTER, AFTER) == [blocked]


def test_stopped_session_is_forgotten() -> None:
    tr = idle.SessionIdleTracker()
    s = _session()
    tr.due([s], AFTER, 0.0)
    tr.due([], AFTER, 10.0)
    assert tr.due([s], AFTER, AFTER) == []  # its clock restarted at AFTER when it came back
    assert tr.due([s], AFTER, AFTER * 2) == [s]


@pytest.mark.parametrize(("minutes", "text"), [(30, "30 min"), (60, "1 h"), (90, "90 min"), (120, "2 h")])
def test_format_minutes(minutes: int, text: str) -> None:
    assert idle.format_minutes(minutes) == text


# ── Notices ──────────────────────────────────────────────────────────


def test_chat_notice_buttons(tmp_path: Path) -> None:
    cs = ChatState(chat_dir=str(tmp_path / "myproj"), agent="agy")
    reply = idle.chat_notice(cs, _cfg())
    assert "myproj" in reply.text and "30 min" in reply.text
    assert _callbacks(reply.keyboard) == ["R", "I:leave", "nav:settings"]


def test_chat_notice_offers_phone_link_when_the_agent_has_one(tmp_path: Path) -> None:
    claude = FakeAgent("claude", "Claude")
    claude.remote = "https://claude.ai/code/session_abc"
    registry.install({"claude": claude})
    cs = ChatState(chat_dir=str(tmp_path / "p"), agent="claude", conversation_id="s1")
    reply = idle.chat_notice(cs, _cfg())
    assert _callbacks(reply.keyboard)[0] == claude.remote


def test_session_notice_uses_launcher_callbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(menu.platform_compat, "terminal_supported", lambda: True)
    reply = menu.idle_notice(_session(), "30 min")
    assert "idle" in reply.text and "agyTele" in reply.text
    assert _callbacks(reply.keyboard) == ["L:rc:62f34698", "L:open:62f34698", "L:stop:62f34698", "L:list"]


def test_waiting_session_notice_says_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(menu.platform_compat, "terminal_supported", lambda: False)
    reply = menu.idle_notice(_session(state="blocked"), "30 min")
    assert "waiting" in reply.text
    assert "L:open:62f34698" not in _callbacks(reply.keyboard)


# ── I:leave ──────────────────────────────────────────────────────────


def _leave_cq() -> CallbackQuery:
    return CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="I:leave")


def _root_cfg(root: Path) -> Config:
    from dataclasses import replace

    return replace(_cfg(), agy=AgyConfig(chats_root=str(root)))


async def test_leave_moves_chat_to_its_scratch_folder(tmp_path: Path) -> None:
    root, proj = tmp_path / "chats", tmp_path / "proj"
    root.mkdir()
    proj.mkdir()
    agy = FakeAgent("agy", "agy")
    registry.install({"agy": agy})
    cs = ChatState(chat_dir=str(proj), agent="agy", conversation_id="s1", has_session=True)
    reply = await handle_callback(_leave_cq(), cs, _root_cfg(root))
    assert cs.chat_dir == scratch_dir(root, 42)
    assert cs.conversation_id == "" and not cs.has_session
    assert agy.released == ["s1"]
    assert "proj" in reply.toast


async def test_leave_in_scratch_folder_changes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "chats"
    (root / "42").mkdir(parents=True)
    cs = ChatState(chat_dir=scratch_dir(root, 42), agent="agy", conversation_id="s1")
    reply = await handle_callback(_leave_cq(), cs, _root_cfg(root))
    assert cs.conversation_id == "s1"
    assert reply.toast == idle.t("toast_idle_no_project")


async def test_leave_refused_while_a_turn_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, proj = tmp_path / "chats", tmp_path / "proj"
    root.mkdir()
    proj.mkdir()
    monkeypatch.setattr("src.core.commands._turn_active", lambda chat_id: True)
    cs = ChatState(chat_dir=str(proj), agent="agy", conversation_id="s1")
    reply = await handle_callback(_leave_cq(), cs, _root_cfg(root))
    assert cs.chat_dir == str(proj)
    assert reply.toast == idle.t("toast_idle_busy")


# ── Daemon check ─────────────────────────────────────────────────────


class _Tg:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str, Any]] = []

    async def send_message(self, chat_id: int, text: str, *, keyboard: Any = None, **_: Any) -> None:
        self.sent.append((chat_id, text, keyboard))


class _Cli:
    def __init__(self, sessions: list[LaunchedSession] | None = None, error: Exception | None = None) -> None:
        self.sessions = sessions or []
        self.error = error

    async def list_sessions(self) -> list[LaunchedSession]:
        if self.error:
            raise self.error
        return self.sessions


@pytest.fixture
def fresh_trackers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(daemon, "_IDLE_CHATS", idle.ChatIdleTracker())
    monkeypatch.setattr(daemon, "_IDLE_SESSIONS", idle.SessionIdleTracker())
    monkeypatch.setattr(daemon, "_CHAT_LOCKS", {})


def _chats(tmp_path: Path) -> tuple[Path, State]:
    root, proj = tmp_path / "chats", tmp_path / "proj"
    (root / "2").mkdir(parents=True)
    proj.mkdir()
    state = State(chats={
        1: ChatState(chat_dir=str(proj), agent="agy"),          # project chat → notified
        2: ChatState(chat_dir=scratch_dir(root, 2), agent="agy"),  # default folder → skipped
        3: ChatState(chat_dir=str(proj), agent=NO_AGENT),        # no agent → skipped
    })
    for chat_id in state.chats:
        daemon._IDLE_CHATS.touch(chat_id, -AFTER)
    return root, state


async def test_check_notifies_only_idle_project_chats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh_trackers: None,
) -> None:
    root, state = _chats(tmp_path)
    tg = _Tg()
    await daemon._check_idle(tg, state, root, _cfg(launcher=False))
    assert [s[0] for s in tg.sent] == [1]
    await daemon._check_idle(tg, state, root, _cfg(launcher=False))
    assert len(tg.sent) == 1


async def test_check_skips_a_chat_with_a_running_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh_trackers: None,
) -> None:
    root, state = _chats(tmp_path)
    daemon._CHAT_LOCKS[1] = daemon._LockSlot()
    tg = _Tg()
    await daemon._check_idle(tg, state, root, _cfg(launcher=False))
    assert tg.sent == []


async def test_check_reports_idle_background_sessions_to_the_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh_trackers: None,
) -> None:
    idle_s, busy = _session(), _session("aaaaaaaa", state="working", status="busy")
    monkeypatch.setattr(menu, "make_cli", lambda cfg: _Cli([idle_s, busy]))
    tg = _Tg()
    await daemon._check_idle(tg, State(), tmp_path, _cfg())
    assert tg.sent == []  # first sighting starts the clock
    daemon._IDLE_SESSIONS = idle.SessionIdleTracker()
    daemon._IDLE_SESSIONS.due([idle_s, busy], AFTER, -AFTER)  # first seen long ago
    await daemon._check_idle(tg, State(), tmp_path, _cfg())
    await daemon._check_idle(tg, State(), tmp_path, _cfg())
    assert len(tg.sent) == 1
    chat_id, text, keyboard = tg.sent[0]
    assert chat_id == 42 and "agyTele" in text
    assert "L:stop:62f34698" in _callbacks(keyboard)


async def test_check_survives_a_failing_claude_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh_trackers: None,
) -> None:
    monkeypatch.setattr(menu, "make_cli", lambda cfg: _Cli(error=LauncherError("boom")))
    tg = _Tg()
    await daemon._check_idle(tg, State(), tmp_path, _cfg())
    assert tg.sent == []


async def test_turn_touches_the_chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh_trackers: None) -> None:
    from src.core.telegram import InboundMessage

    async def fake_turn(*args: Any, **kwargs: Any) -> None:
        return None

    monkeypatch.setattr(daemon, "_do_turn", fake_turn)
    msg = InboundMessage(update_id=1, chat_id=7, user_id=42, message_id=1, text="hi")
    await daemon._run_turn_locked(msg, _Tg(), _cfg(), State(), tmp_path / "s.json", tmp_path / "chats")
    assert daemon._IDLE_CHATS.due([7], 0.0, 1e12) == [7]


# ── Config ───────────────────────────────────────────────────────────


def test_idle_defaults_when_section_absent(tmp_path: Path, sample_config_dict: dict) -> None:
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    assert load_config(p).idle == IdleConfig(after_minutes=30)


@pytest.mark.parametrize("value", [0, 5, 1440])
def test_idle_after_minutes_accepted(tmp_path: Path, sample_config_dict: dict, value: int) -> None:
    sample_config_dict["idle"] = {"after_minutes": value}
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    assert load_config(p).idle.after_minutes == value


@pytest.mark.parametrize("bad", [-1, 1441, True, "30", 2.5])
def test_idle_after_minutes_validated(tmp_path: Path, sample_config_dict: dict, bad: object) -> None:
    sample_config_dict["idle"] = {"after_minutes": bad}
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    with pytest.raises(ConfigError, match="idle.after_minutes"):
        load_config(p)
