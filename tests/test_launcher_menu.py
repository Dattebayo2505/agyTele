"""Tests for the Telegram Sessions screen and its L: callbacks."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.agents import registry
from src.core.config import AgyConfig, Config, LauncherConfig, TelegramConfig
from src.core.options import dir_hash
from src.core.state import ChatState
from src.core.strings import t
from src.launcher import menu
from src.launcher.cli import LauncherError, LaunchedSession, NotTrustedError
from tests.fake_agent import FakeAgent

URL = "https://claude.ai/code/session_abc123"
NOW = datetime.now(timezone.utc)


def _session(short_id: str, name: str = "probe1", kind: str = "background", state: str = "done",
             status: str = "idle", age_min: int = 14, pid: int | None = 1,
             cwd: str = "/tmp/x") -> LaunchedSession:
    return LaunchedSession(
        pid=pid, short_id=short_id, session_id=(short_id or "22222222") + "-aaaa-bbbb",
        name=name, cwd=cwd, kind=kind, status=status, state=state,
        started_at=NOW - timedelta(minutes=age_min),
    )


BG_IDLE = _session("62f34698")
INTERACTIVE = _session("", name="agyTele", kind="interactive")


def _stopped(short_id: str, name: str = "old", age_min: int = 600, cwd: str = "/tmp/x") -> LaunchedSession:
    return _session(short_id, name=name, state="stopped", status="", age_min=age_min, pid=None, cwd=cwd)


class FakeCli:
    def __init__(self, sessions=None, list_error=None, start_error=None, stop_result=True,
                 url=URL, open_error=None, activity=None, resume_id=None, resume_error=None,
                 titles=None, prompts=None, title_error=None) -> None:
        self.sessions = sessions if sessions is not None else []
        self.list_error = list_error
        self.start_error = start_error
        self.stop_result = stop_result
        self.url = url
        self.open_error = open_error
        self.started: list[tuple[str, str]] = []
        self.stopped: list[str] = []
        self.opened: list[str] = []
        self.activity = activity or {}
        self.resume_id = resume_id
        self.resume_error = resume_error
        self.resumed: list[tuple[str, str]] = []
        self.titles = titles or {}  # session id -> ai-title
        self.prompts = prompts or {}  # session id -> first prompt
        self.title_error = title_error
        self.title_calls: list[str] = []
        self.url_calls: list[str] = []

    async def list_sessions(self, include_stopped: bool = False):
        if self.list_error:
            raise self.list_error
        return [s for s in self.sessions if include_stopped or s.pid is not None]

    async def last_activity(self, session_id):
        return self.activity.get(session_id)

    async def session_title(self, session_id, *, prompt_fallback=True):
        self.title_calls.append(session_id)
        if self.title_error:
            raise self.title_error
        return self.titles.get(session_id) or (self.prompts.get(session_id) if prompt_fallback else None)

    async def resume(self, session_id, cwd, name=None):
        if self.resume_error:
            raise self.resume_error
        self.resumed.append((session_id, cwd) if name is None else (session_id, cwd, name))
        return self.resume_id or session_id[:8]

    async def start(self, cwd, name):
        if self.start_error:
            raise self.start_error
        self.started.append((cwd, name))
        return "aaaaaaaa"

    async def stop(self, short_id):
        self.stopped.append(short_id)
        return self.stop_result

    async def remote_url(self, short_id):
        self.url_calls.append(short_id)
        return self.url

    def open_on_laptop(self, session):
        if self.open_error:
            raise self.open_error
        self.opened.append(session.short_id)


def _cfg(max_sessions: int = 5) -> Config:
    return Config(
        telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]),
        agy=AgyConfig(default_workdir="/tmp"),
        launcher=LauncherConfig(max_sessions=max_sessions),
    )


class _ProjAgent(FakeAgent):
    def __init__(self, projects) -> None:
        super().__init__()
        self.projects = projects

    async def list_projects(self):
        return self.projects


def _install(projects) -> None:
    registry.install({"claude": _ProjAgent(projects)})


def _proj(path) -> dict:
    return {"dir_path": str(path), "folder_name": path.name, "dir_hash": dir_hash(str(path)),
            "last_modified_time": ""}


def _datas(reply) -> list[str]:
    return [b["callback_data"] for row in reply.keyboard for b in row if "callback_data" in b]


async def test_render_lists_background_with_buttons_and_interactive_read_only(monkeypatch):
    monkeypatch.setattr(menu.platform_compat, "terminal_supported", lambda: True)
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[BG_IDLE, INTERACTIVE]))
    assert "(1 in background)" in reply.text and "👁" in reply.text
    datas = _datas(reply)
    assert datas[:4] == ["L:rc:62f34698", "L:open:62f34698", "L:stop:62f34698", "L:tree:62f34698"]
    assert not any(INTERACTIVE.session_id[:8] in d for d in datas)
    assert "1. 🟢 `probe1` · idle · 14m" in reply.text


async def test_open_button_hidden_without_terminal_support(monkeypatch):
    monkeypatch.setattr(menu.platform_compat, "terminal_supported", lambda: False)
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[BG_IDLE]))
    assert not any(d.startswith("L:open:") for d in _datas(reply))


async def test_no_sessions_shows_none_and_footer():
    reply = await menu.render_sessions(_cfg(), cli=FakeCli())
    assert reply.text == t("launcher_none")
    assert _datas(reply) == ["L:new", "L:list", "nav:settings"]


async def test_state_labels_and_more_line():
    working = _session("11111111", state="working", status="busy")
    blocked = _session("22222222", state="blocked")
    many = [_session(f"{i:08x}", name=f"s{i}", age_min=i) for i in range(12)]
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[working, blocked]))
    assert "🟡" in reply.text and "⏸" in reply.text and "waiting" in reply.text
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=many))
    assert t("launcher_more", count=2) in reply.text
    assert sum(d.startswith("L:stop:") for d in _datas(reply)) == 10


async def test_unavailable_when_list_fails():
    cli = FakeCli(list_error=LauncherError("unknown command 'agents'"))
    reply = await menu.render_sessions(_cfg(), cli=cli)
    assert "unknown command 'agents'" in reply.text
    assert reply.keyboard == [[
        {"text": t("btn_refresh"), "callback_data": "L:list"},
        {"text": t("btn_back_to_settings"), "callback_data": "nav:settings"},
    ]]


async def test_unavailable_when_claude_missing(monkeypatch):
    monkeypatch.setattr(menu, "make_cli", lambda cfg: None)
    reply = await menu.render_sessions(_cfg())
    assert "claude not found" in reply.text


def test_make_cli_none_when_unresolved(monkeypatch):
    monkeypatch.setattr(menu, "resolve_claude", lambda p: None)
    assert menu.make_cli(_cfg()) is None


async def test_backtick_folder_name_is_code_safe():
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[_session("62f34698", name="a`b")]))
    assert "`a'b`" in reply.text


async def test_stop_calls_cli_and_toasts():
    cli = FakeCli(sessions=[BG_IDLE])
    reply = await menu.handle_launcher_callback("L:stop:62f34698", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert cli.stopped == ["62f34698"]
    assert reply.toast.startswith("Stopped probe1")


async def test_stop_already_gone_toasts():
    cli = FakeCli(sessions=[BG_IDLE], stop_result=False)
    reply = await menu.handle_launcher_callback("L:stop:62f34698", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_already_stopped")


async def test_stop_stale_id_toasts_gone_and_does_not_stop():
    cli = FakeCli(sessions=[BG_IDLE])
    reply = await menu.handle_launcher_callback("L:stop:deadbeef", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_gone")
    assert cli.stopped == []


async def test_stop_interactive_id_refused():
    cli = FakeCli(sessions=[BG_IDLE, INTERACTIVE])
    reply = await menu.handle_launcher_callback("L:stop:22222222", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_gone")
    assert cli.stopped == []


@pytest.mark.parametrize("data", ["L:stop:XYZ", "L:start:../../", "L:rc:62F34698", "L:bogus",
                                  "L:resume:XYZ", "L:resume:", "L:resume:62F34698"])
async def test_invalid_callback_data(data):
    reply = await menu.handle_launcher_callback(data, ChatState(chat_dir=""), _cfg(), cli=FakeCli())
    assert reply.toast == t("toast_unknown_choice")


async def test_start_in_project_from_picker(tmp_path):
    proj = tmp_path / "myproj"
    proj.mkdir()
    _install([_proj(proj)])
    cli = FakeCli()
    reply = await menu.handle_launcher_callback(f"L:start:{dir_hash(str(proj))}", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert cli.started == [(str(proj), "myproj")]
    assert reply.toast == t("toast_launch_started", name="myproj")


async def test_start_falls_back_to_chat_dir_when_adapter_fails(tmp_path):
    class Boom(_ProjAgent):
        async def list_projects(self):
            raise RuntimeError("adapter down")

    registry.install({"claude": Boom([])})
    cs = ChatState(chat_dir=str(tmp_path))
    cli = FakeCli()
    await menu.handle_launcher_callback(f"L:start:{dir_hash(str(tmp_path))}", cs, _cfg(), cli=cli)
    assert cli.started == [(str(tmp_path), tmp_path.name)]


async def test_start_unknown_hash(tmp_path):
    _install([])
    cli = FakeCli()
    reply = await menu.handle_launcher_callback("L:start:0123abcd", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_unknown_choice") and cli.started == []


async def test_start_refused_at_cap(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    _install([_proj(proj)])
    cli = FakeCli(sessions=[_session(f"{i:08x}") for i in range(5)])
    reply = await menu.handle_launcher_callback(f"L:start:{dir_hash(str(proj))}", ChatState(chat_dir=""), _cfg(5), cli=cli)
    assert reply.toast == t("toast_launch_cap", max=5)
    assert cli.started == []


async def test_start_untrusted_message(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    _install([_proj(proj)])
    cli = FakeCli(start_error=NotTrustedError("workspace not trusted"))
    reply = await menu.handle_launcher_callback(f"L:start:{dir_hash(str(proj))}", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.text == t("launcher_not_trusted", folder="p")
    assert _datas(reply) == ["L:list"]


async def test_start_failure_toast_fits_telegram_limit(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    _install([_proj(proj)])
    cli = FakeCli(start_error=LauncherError("x" * 500))
    reply = await menu.handle_launcher_callback(f"L:start:{dir_hash(str(proj))}", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast.startswith("Couldn't do that") and len(reply.toast) <= 200


async def test_start_missing_folder(tmp_path):
    proj = tmp_path / "gone"
    _install([_proj(proj)])
    cli = FakeCli()
    reply = await menu.handle_launcher_callback(f"L:start:{dir_hash(str(proj))}", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_project_missing") and cli.started == []


async def test_rc_found_shows_url_button():
    cli = FakeCli(sessions=[BG_IDLE])
    reply = await menu.handle_launcher_callback("L:rc:62f34698", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.keyboard[0][0]["url"] == URL
    assert reply.keyboard[-1][0]["callback_data"] == "L:list"
    assert "probe1" in reply.text


async def test_rc_missing_toasts():
    cli = FakeCli(sessions=[BG_IDLE], url=None)
    reply = await menu.handle_launcher_callback("L:rc:62f34698", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_no_url")


async def test_open_calls_cli():
    cli = FakeCli(sessions=[BG_IDLE])
    reply = await menu.handle_launcher_callback("L:open:62f34698", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert cli.opened == ["62f34698"]
    assert reply.toast == t("toast_launch_opened")


async def test_open_error_is_toasted():
    cli = FakeCli(sessions=[BG_IDLE], open_error=LauncherError("no terminal"))
    reply = await menu.handle_launcher_callback("L:open:62f34698", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert "no terminal" in reply.toast


async def test_picker_pages_by_ten(tmp_path):
    projects = []
    for i in range(12):
        d = tmp_path / f"p{i:02d}"
        d.mkdir()
        projects.append(_proj(d))
    _install(projects)
    reply = await menu.handle_launcher_callback("L:new", ChatState(chat_dir=""), _cfg(), cli=FakeCli())
    datas = _datas(reply)
    assert sum(d.startswith("L:start:") for d in datas) == 10
    assert "L:new:10" in datas and "L:list" in datas
    reply2 = await menu.handle_launcher_callback("L:new:10", ChatState(chat_dir=""), _cfg(), cli=FakeCli())
    datas2 = _datas(reply2)
    assert sum(d.startswith("L:start:") for d in datas2) == 2
    assert "L:new:0" in datas2


async def test_picker_empty_shows_none():
    _install([])
    reply = await menu.handle_launcher_callback("L:new", ChatState(chat_dir="/nonexistent-zz"), _cfg(), cli=FakeCli())
    assert reply.text == t("launcher_no_projects")


async def test_picker_includes_chat_dir(tmp_path):
    _install([])
    reply = await menu.handle_launcher_callback("L:new", ChatState(chat_dir=str(tmp_path)), _cfg(), cli=FakeCli())
    assert f"L:start:{dir_hash(str(tmp_path))}" in _datas(reply)


async def test_start_passes_sanitised_label(tmp_path):
    proj = tmp_path / "R&D"
    proj.mkdir()
    _install([_proj(proj)])
    cli = FakeCli()
    reply = await menu.handle_launcher_callback(f"L:start:{dir_hash(str(proj))}", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert cli.started == [(str(proj), "R_D")]
    assert reply.toast == t("toast_launch_started", name="R&D")


async def test_start_failure_reason_in_message_body(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    _install([_proj(proj)])
    cli = FakeCli(start_error=LauncherError("claude timed out"))
    reply = await menu.handle_launcher_callback(f"L:start:{dir_hash(str(proj))}", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.text.startswith(t("toast_launch_failed", reason="claude timed out"))
    assert reply.keyboard


async def test_concurrent_starts_respect_cap(tmp_path):
    import asyncio

    proj = tmp_path / "p"
    proj.mkdir()
    _install([_proj(proj)])

    class Slow(FakeCli):
        async def list_sessions(self, include_stopped: bool = False):
            await asyncio.sleep(0)
            return [s for s in self.sessions if include_stopped or s.pid is not None]

        async def start(self, cwd, name):
            await asyncio.sleep(0.01)
            self.sessions.append(_session("aaaaaaaa"))
            return await super().start(cwd, name)

    cli = Slow()
    h = dir_hash(str(proj))
    await asyncio.gather(*(
        menu.handle_launcher_callback(f"L:start:{h}", ChatState(chat_dir=""), _cfg(1), cli=cli)
        for _ in range(2)
    ))
    assert len(cli.started) == 1


async def test_open_refused_without_terminal_support(monkeypatch):
    monkeypatch.setattr(menu.platform_compat, "terminal_supported", lambda: False)
    cli = FakeCli(sessions=[BG_IDLE])
    reply = await menu.handle_launcher_callback("L:open:62f34698", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_unknown_choice") and cli.opened == []


async def test_long_names_keep_toasts_within_limit():
    long = _session("62f34698", name="n" * 300)
    cli = FakeCli(sessions=[long])
    reply = await menu.handle_launcher_callback("L:stop:62f34698", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert len(reply.toast) <= 200


async def test_non_ascii_digit_offset_rejected():
    reply = await menu.handle_launcher_callback("L:new:\u0663", ChatState(chat_dir=""), _cfg(), cli=FakeCli())
    assert reply.toast == t("toast_unknown_choice")


async def test_tree_button_sends_session_folder_without_editing_menu(tmp_path):
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "a.py").write_text("abc")
    sess = LaunchedSession(pid=1, short_id="62f34698", session_id="x", name="proj", cwd=str(tmp_path / "proj"),
                           kind="background", status="idle", state="done", started_at=NOW)
    reply = await menu.handle_launcher_callback("L:tree:62f34698", ChatState(chat_dir=""), _cfg(),
                                                cli=FakeCli(sessions=[sess]))
    assert reply.document is not None and reply.edit_message is False
    try:
        assert "a.py" in reply.document.read_text(encoding="utf-8")
        assert "`proj`" in reply.text
    finally:
        import shutil
        shutil.rmtree(reply.document.parent)


async def test_tree_button_missing_folder_toasts(tmp_path):
    sess = LaunchedSession(pid=1, short_id="62f34698", session_id="x", name="p", cwd=str(tmp_path / "gone"),
                           kind="background", status="idle", state="done", started_at=NOW)
    reply = await menu.handle_launcher_callback("L:tree:62f34698", ChatState(chat_dir=""), _cfg(),
                                                cli=FakeCli(sessions=[sess]))
    assert reply.document is None and "gone" in reply.toast


async def test_tree_button_stale_id_toasts_gone():
    reply = await menu.handle_launcher_callback("L:tree:deadbeef", ChatState(chat_dir=""), _cfg(),
                                                cli=FakeCli(sessions=[BG_IDLE]))
    assert reply.document is None and reply.toast == t("toast_launch_gone")


async def test_stopped_section_newest_five_by_activity_with_started_at_fallback(monkeypatch):
    monkeypatch.setattr(menu.platform_compat, "terminal_supported", lambda: True)
    ts = NOW.timestamp()
    stopped = [_stopped(f"a{i:07x}", name=f"s{i}", age_min=10_000 + i) for i in range(7)]
    activity = {s.session_id: ts - 60 * (10 * i + 5) for i, s in enumerate(stopped[:5])}
    fresh = _stopped("cccccccc", name="fresh", age_min=2)  # no transcript: falls back to started_at (2m ago)
    cli = FakeCli(sessions=[BG_IDLE, *stopped, fresh], activity=activity)
    reply = await menu.render_sessions(_cfg(), cli=cli)
    assert reply.text.splitlines()[0] == t("launcher_title", count=1)
    assert "Stopped" not in reply.text
    resumes = [d for d in _datas(reply) if d.startswith("L:resume:")]
    assert resumes == ["L:resume:cccccccc"] + [f"L:resume:{s.short_id}" for s in stopped[:4]]
    assert "2. ⏹ `fresh` · " + t("launcher_ago", age="2m") in reply.text
    assert "3. ⏹ `s0` · " + t("launcher_ago", age="5m") in reply.text
    assert "s5" not in reply.text and "s6" not in reply.text
    labels = [b["text"] for row in reply.keyboard for b in row if b["callback_data"].startswith("L:resume:")]
    assert labels == [t("btn_launch_resume", n=n) for n in range(2, 7)]


async def test_stopped_interactive_entries_ignored():
    gone = _session("dddddddd", kind="interactive", pid=None)
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[gone]))
    assert reply.text == t("launcher_none")


async def test_nothing_running_shows_stopped_section():
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[_stopped("abcdef12", name="old")]))
    lines = reply.text.splitlines()
    assert lines[:3] == [t("launcher_none"), "", "📁 `x`"]
    assert lines[3].startswith("1. ⏹ `old` · ")
    assert "L:resume:abcdef12" in _datas(reply)
    assert _datas(reply)[-3:] == ["L:new", "L:list", "nav:settings"]


async def test_other_screens_list_running_only():
    cli = FakeCli(sessions=[_stopped("abcdef12")])
    reply = await menu.handle_launcher_callback("L:stop:abcdef12", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_gone") and cli.stopped == []


async def test_resume_wakes_session(tmp_path):
    s = _stopped("abcdef12", name="proj", cwd=str(tmp_path))
    cli = FakeCli(sessions=[s])
    reply = await menu.handle_launcher_callback("L:resume:abcdef12", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert cli.resumed == [(s.session_id, str(tmp_path))]
    assert reply.toast == t("toast_launch_resumed", name="proj")


async def test_resume_copy_detected(tmp_path):
    cli = FakeCli(sessions=[_stopped("abcdef12", cwd=str(tmp_path))], resume_id="99999999")
    reply = await menu.handle_launcher_callback("L:resume:abcdef12", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_resume_copy", id="99999999")


async def test_resume_refused_while_still_running(tmp_path):
    cli = FakeCli(sessions=[_session("abcdef12", cwd=str(tmp_path))])
    reply = await menu.handle_launcher_callback("L:resume:abcdef12", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_already_running") and cli.resumed == []


async def test_resume_refused_at_cap(tmp_path):
    running = [_session(f"{i:08x}") for i in range(2)]
    cli = FakeCli(sessions=[*running, _stopped("abcdef12", cwd=str(tmp_path))])
    reply = await menu.handle_launcher_callback("L:resume:abcdef12", ChatState(chat_dir=""), _cfg(2), cli=cli)
    assert reply.toast == t("toast_launch_cap", max=2) and cli.resumed == []


async def test_resume_unknown_id():
    cli = FakeCli(sessions=[_stopped("abcdef12")])
    reply = await menu.handle_launcher_callback("L:resume:deadbeef", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_not_found") and cli.resumed == []


async def test_resume_missing_folder(tmp_path):
    cli = FakeCli(sessions=[_stopped("abcdef12", cwd=str(tmp_path / "gone"))])
    reply = await menu.handle_launcher_callback("L:resume:abcdef12", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_project_missing") and cli.resumed == []


async def test_resume_untrusted_message(tmp_path):
    proj = tmp_path / "p"
    proj.mkdir()
    cli = FakeCli(sessions=[_stopped("abcdef12", cwd=str(proj))],
                  resume_error=NotTrustedError("workspace not trusted"))
    reply = await menu.handle_launcher_callback("L:resume:abcdef12", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.text == t("launcher_not_trusted", folder="p")
    assert _datas(reply) == ["L:list"]


async def test_resume_failure_reason_toasted_and_in_body(tmp_path):
    cli = FakeCli(sessions=[_stopped("abcdef12", cwd=str(tmp_path))],
                  resume_error=LauncherError("No conversation found"))
    reply = await menu.handle_launcher_callback("L:resume:abcdef12", ChatState(chat_dir=""), _cfg(), cli=cli)
    failed = t("toast_launch_failed", reason="No conversation found")
    assert reply.toast == failed and reply.text.startswith(failed)


async def test_resume_list_failure_is_unavailable():
    cli = FakeCli(list_error=LauncherError("boom"))
    reply = await menu.handle_launcher_callback("L:resume:abcdef12", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert "boom" in reply.text


# ── Titles and project groups ────────────────────────────────────────

def _texts(reply, prefix: str) -> list[tuple[str, str]]:
    return [(b["text"], b["callback_data"]) for row in reply.keyboard for b in row
            if b.get("callback_data", "").startswith(prefix)]


async def test_grouped_by_project_newest_activity_first_and_numbered_top_down(monkeypatch):
    monkeypatch.setattr(menu.platform_compat, "terminal_supported", lambda: True)
    ts = NOW.timestamp()
    e = _session("eeeeeeee", name="delta", age_min=5, cwd="/p/delta")
    a = _session("aaaaaaaa", name="alpha", age_min=14, cwd="/p/alpha")
    b = _stopped("bbbbbbbb", name="beta", cwd="/p/beta")
    c = _stopped("cccccccc", name="alpha", cwd="/p/alpha")
    d = _stopped("dddddddd", name="gamma", cwd="/p/gamma")
    activity = {b.session_id: ts - 60, c.session_id: ts - 600, d.session_id: ts - 300}
    titles = {s.session_id: f"T-{s.short_id[0]}" for s in (e, a, b, c, d)}
    cli = FakeCli(sessions=[a, b, c, d, e], activity=activity, titles=titles)
    reply = await menu.render_sessions(_cfg(), cli=cli)
    lines = reply.text.splitlines()
    assert lines[0] == t("launcher_title", count=2)
    assert lines[1:] == [
        "", "📁 `delta`", "1. 🟢 `T-e` · idle · 5m",
        "", "📁 `alpha`", "2. 🟢 `T-a` · idle · 14m",
        "3. ⏹ `T-c` · " + t("launcher_ago", age="10m"),
        "", "📁 `beta`", "4. ⏹ `T-b` · " + t("launcher_ago", age="1m"),
        "", "📁 `gamma`", "5. ⏹ `T-d` · " + t("launcher_ago", age="5m"),
    ]
    assert reply.keyboard[0][0] == {"text": t("btn_launch_phone", n=1), "callback_data": "L:rc:eeeeeeee"}
    assert reply.keyboard[1][0] == {"text": t("btn_launch_phone", n=2), "callback_data": "L:rc:aaaaaaaa"}
    assert _texts(reply, "L:resume:") == [
        (t("btn_launch_resume", n=3), "L:resume:cccccccc"),
        (t("btn_launch_resume", n=4), "L:resume:bbbbbbbb"),
        (t("btn_launch_resume", n=5), "L:resume:dddddddd"),
    ]
    assert _datas(reply)[-3:] == ["L:new", "L:list", "nav:settings"]
    assert "Stopped" not in reply.text


async def test_cwd_variants_share_a_group():
    a = _session("aaaaaaaa", name="alpha", cwd="/p/alpha")
    c = _stopped("cccccccc", name="alpha", cwd="/p/alpha/")
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[a, c]))
    assert reply.text.count("📁") == 1


async def test_first_prompt_shown_and_truncated():
    s = _session("aaaaaaaa", name="alpha", cwd="/p/alpha")
    prompt = "Add a new feature, accompanied with a telegram command, that generates html"
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[s], prompts={s.session_id: prompt}))
    assert f"1. 🟢 `{prompt[:39]}…` · idle" in reply.text


async def test_title_backticks_made_code_safe():
    s = _session("aaaaaaaa", name="alpha", cwd="/p/alpha")
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[s], titles={s.session_id: "a`b"}))
    assert "`a'b`" in reply.text


async def test_falls_back_to_name_then_short_id():
    named = _session("aaaaaaaa", name="alpha", cwd="/p/alpha")
    nameless = _stopped("bbbbbbbb", name="", cwd="/p/alpha")
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[named, nameless]))
    assert "1. 🟢 `alpha` · idle" in reply.text
    assert "2. ⏹ `bbbbbbbb`" in reply.text


async def test_descriptive_name_beats_prompt_but_not_ai_title():
    s = _session("aaaaaaaa", name="Remove non-English text from repo", cwd="/p/alpha")
    cli = FakeCli(sessions=[s], prompts={s.session_id: "please do the thing"})
    reply = await menu.render_sessions(_cfg(), cli=cli)
    assert "`Remove non-English text from repo`" in reply.text
    cli = FakeCli(sessions=[s], titles={s.session_id: "Strip non-English text"})
    reply = await menu.render_sessions(_cfg(), cli=cli)
    assert "`Strip non-English text`" in reply.text


async def test_interactive_sessions_grouped_with_marker():
    bg = _session("aaaaaaaa", name="beta", age_min=1, cwd="/p/beta")
    inter = _session("", name="alpha", kind="interactive", age_min=30, cwd="/p/alpha")
    cli = FakeCli(sessions=[bg, inter], titles={inter.session_id: "Probe ACP"})
    reply = await menu.render_sessions(_cfg(), cli=cli)
    lines = reply.text.splitlines()
    i = lines.index("📁 `alpha`")
    assert lines[i + 1] == f"2. 👁 `Probe ACP` {t('launcher_terminal')} · idle"


async def test_failing_title_lookup_does_not_break_screen():
    s = _session("aaaaaaaa", name="alpha", cwd="/p/alpha")
    old = _stopped("bbbbbbbb", name="alpha", cwd="/p/alpha")
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[s, old], title_error=OSError("boom")))
    assert "1. 🟢 `alpha` · idle" in reply.text and "2. ⏹ `alpha`" in reply.text


async def test_titles_fetched_only_for_shown_sessions():
    running = [_session(f"{i:08x}", name=f"s{i}", age_min=i) for i in range(12)]
    stopped = [_stopped(f"a{i:07x}", name=f"o{i}", age_min=1000 + i) for i in range(7)]
    cli = FakeCli(sessions=[*running, *stopped])
    await menu.render_sessions(_cfg(), cli=cli)
    assert sorted(cli.title_calls) == sorted(
        [s.session_id for s in running[:10]] + [s.session_id for s in stopped[:5]])


async def test_resume_toast_uses_title(tmp_path):
    s = _stopped("abcdef12", name=tmp_path.name, cwd=str(tmp_path))
    cli = FakeCli(sessions=[s], titles={s.session_id: "Discord card format"})
    reply = await menu.handle_launcher_callback("L:resume:abcdef12", ChatState(chat_dir=""), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_resumed", name="Discord card format")


# ── resume_on_phone: continue any Claude conversation with Remote Control ──

PLAIN_SID = "c0ffee00-1111-2222-3333-444444444444"


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(menu, "_URL_WAITS", (0, 0))


def _phone_url(reply) -> str | None:
    return next((b.get("url") for row in reply.keyboard for b in row if "url" in b), None)


async def test_phone_running_session_shows_link_without_starting(no_wait):
    cli = FakeCli(sessions=[BG_IDLE])
    reply = await menu.resume_on_phone(BG_IDLE.session_id, "/tmp/x", _cfg(), cli=cli)
    assert cli.resumed == [] and cli.started == []
    assert cli.url_calls == ["62f34698"]
    assert reply.text == t("launcher_phone_title", name="probe1")
    assert _phone_url(reply) == URL
    assert "L:list" in _datas(reply)


async def test_phone_running_session_ignores_cap(no_wait):
    cli = FakeCli(sessions=[BG_IDLE])
    reply = await menu.resume_on_phone(BG_IDLE.session_id, "/tmp/x", _cfg(1), cli=cli)
    assert _phone_url(reply) == URL


async def test_phone_stopped_session_is_woken_bare(tmp_path, no_wait):
    s = _stopped("abcdef12", name="proj", cwd=str(tmp_path))
    cli = FakeCli(sessions=[s])
    reply = await menu.resume_on_phone(s.session_id, "/elsewhere", _cfg(), cli=cli)
    assert cli.resumed == [(s.session_id, str(tmp_path))]
    assert cli.url_calls == ["abcdef12"]
    assert reply.text == t("launcher_phone_title", name="proj")
    assert _phone_url(reply) == URL


async def test_phone_plain_conversation_gets_name_and_remote_control(tmp_path, no_wait):
    proj = tmp_path / "my&proj"
    proj.mkdir()
    cli = FakeCli(sessions=[BG_IDLE])
    reply = await menu.resume_on_phone(PLAIN_SID, str(proj), _cfg(), cli=cli)
    assert cli.resumed == [(PLAIN_SID, str(proj), "my_proj")]
    assert cli.url_calls == ["c0ffee00"]
    assert reply.text == t("launcher_phone_title", name="my_proj")
    assert _phone_url(reply) == URL


async def test_phone_copy_is_reported(tmp_path, no_wait):
    cli = FakeCli(resume_id="99999999")
    reply = await menu.resume_on_phone(PLAIN_SID, str(tmp_path), _cfg(), cli=cli)
    assert cli.url_calls == ["99999999"]
    assert reply.toast == t("toast_launch_resume_copy", id="99999999")
    assert _phone_url(reply) == URL


@pytest.mark.parametrize("stopped", [True, False])
async def test_phone_refused_at_cap(tmp_path, no_wait, stopped):
    running = [_session(f"{i:08x}") for i in range(2)]
    extra = [_stopped("abcdef12", cwd=str(tmp_path))] if stopped else []
    sid = extra[0].session_id if stopped else PLAIN_SID
    cli = FakeCli(sessions=running + extra)
    reply = await menu.resume_on_phone(sid, str(tmp_path), _cfg(2), cli=cli)
    assert reply.toast == t("toast_launch_cap", max=2)
    assert cli.resumed == [] and cli.url_calls == []


async def test_phone_missing_folder(tmp_path, no_wait):
    cli = FakeCli()
    reply = await menu.resume_on_phone(PLAIN_SID, str(tmp_path / "gone"), _cfg(), cli=cli)
    assert reply.toast == t("toast_project_missing") and cli.resumed == []


async def test_phone_not_trusted(tmp_path, no_wait):
    cli = FakeCli(resume_error=NotTrustedError("workspace not trusted"))
    reply = await menu.resume_on_phone(PLAIN_SID, str(tmp_path), _cfg(), cli=cli)
    assert reply.text == t("launcher_not_trusted", folder=tmp_path.name)
    assert _datas(reply) == ["L:list"]


async def test_phone_launcher_error(tmp_path, no_wait):
    cli = FakeCli(resume_error=LauncherError("boom"))
    reply = await menu.resume_on_phone(PLAIN_SID, str(tmp_path), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_failed", reason="boom")
    assert reply.text.startswith(t("toast_launch_failed", reason="boom"))


async def test_phone_list_error_is_unavailable(no_wait):
    cli = FakeCli(list_error=LauncherError("agents broke"))
    reply = await menu.resume_on_phone(PLAIN_SID, "/tmp", _cfg(), cli=cli)
    assert "agents broke" in reply.text and cli.resumed == []


async def test_phone_no_url_yet_asks_to_retry(tmp_path, no_wait):
    cli = FakeCli(url=None)
    reply = await menu.resume_on_phone(PLAIN_SID, str(tmp_path), _cfg(), cli=cli)
    assert reply.toast == t("toast_launch_no_url")
    assert len(cli.url_calls) == 3  # first try plus one per wait


async def test_phone_bad_session_id_is_refused(no_wait):
    cli = FakeCli()
    reply = await menu.resume_on_phone("--name", "/tmp", _cfg(), cli=cli)
    assert reply.toast == t("toast_unknown_choice") and cli.resumed == []
