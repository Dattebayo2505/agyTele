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
             status: str = "idle", age_min: int = 14) -> LaunchedSession:
    return LaunchedSession(
        pid=1, short_id=short_id, session_id=(short_id or "22222222") + "-aaaa-bbbb",
        name=name, cwd="/tmp/x", kind=kind, status=status, state=state,
        started_at=NOW - timedelta(minutes=age_min),
    )


BG_IDLE = _session("62f34698")
INTERACTIVE = _session("", name="agyTele", kind="interactive")


class FakeCli:
    def __init__(self, sessions=None, list_error=None, start_error=None, stop_result=True,
                 url=URL, open_error=None) -> None:
        self.sessions = sessions if sessions is not None else []
        self.list_error = list_error
        self.start_error = start_error
        self.stop_result = stop_result
        self.url = url
        self.open_error = open_error
        self.started: list[tuple[str, str]] = []
        self.stopped: list[str] = []
        self.opened: list[str] = []

    async def list_sessions(self):
        if self.list_error:
            raise self.list_error
        return list(self.sessions)

    async def start(self, cwd, name):
        if self.start_error:
            raise self.start_error
        self.started.append((cwd, name))
        return "aaaaaaaa"

    async def stop(self, short_id):
        self.stopped.append(short_id)
        return self.stop_result

    async def remote_url(self, short_id):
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


@pytest.mark.parametrize("data", ["L:stop:XYZ", "L:start:../../", "L:rc:62F34698", "L:bogus"])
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
        async def list_sessions(self):
            await asyncio.sleep(0)
            return list(self.sessions)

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
