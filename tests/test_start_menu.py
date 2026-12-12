"""Tests for the start menu shown after a fresh start, and its S: callbacks."""
from __future__ import annotations

from pathlib import Path

import pytest

from src.agents import registry
from src.core import start_menu
from src.core.commands import handle_callback, handle_text_command
from src.core.config import AgyConfig, Config, LauncherConfig, TelegramConfig
from src.core.options import dir_hash
from src.core.state import NO_AGENT, AgentSettings, ChatState
from src.core.strings import t
from src.core.telegram import CallbackQuery
from tests.fake_agent import FakeAgent


_MENU = ["S:agent", "S:proj", "S:resume"]


class _ProjAgent(FakeAgent):
    def __init__(self, name: str, label: str, projects: list[dict], ok: bool = True,
                 sessions: list[dict] | None = None, fail: bool = False) -> None:
        super().__init__(name=name, label=label, ok=ok, reason="" if ok else "missing")
        self.projects = projects
        self.sessions = sessions or []
        self.fail = fail
        self.limits: list[int] = []

    async def list_projects(self):
        return self.projects

    async def list_sessions(self, cwd: str, limit: int = 5):
        self.limits.append(limit)
        if self.fail:
            raise RuntimeError("boom")
        return self.sessions[:limit]


def _proj(path: Path) -> dict:
    return {"dir_path": str(path), "folder_name": path.name, "dir_hash": dir_hash(str(path)),
            "last_modified_time": ""}


@pytest.fixture
def chats_root(tmp_path: Path) -> Path:
    root = tmp_path / "chats"
    (root / "42").mkdir(parents=True)
    return root


def _cfg(chats_root: Path, launcher: bool = True) -> Config:
    return Config(
        telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]),
        agy=AgyConfig(default_workdir="/tmp", chats_root=str(chats_root)),
        launcher=LauncherConfig(enabled=launcher),
    )


def _fresh(chats_root: Path) -> ChatState:
    return ChatState(chat_dir=str(chats_root / "42"), agent=NO_AGENT)


def _install(agy_projects=(), claude_projects=(), claude_ok: bool = True,
             agy_sessions=(), claude_sessions=(), claude_fail: bool = False) -> None:
    registry.install({
        "agy": _ProjAgent("agy", "Antigravity", list(agy_projects), sessions=list(agy_sessions)),
        "claude": _ProjAgent("claude", "Claude", list(claude_projects), ok=claude_ok,
                             sessions=list(claude_sessions), fail=claude_fail),
    })


def _cq(data: str) -> CallbackQuery:
    return CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42,
                         message_id=7, data=data)


def _buttons(reply) -> list[str]:
    return [b["callback_data"] for row in reply.keyboard for b in row if "callback_data" in b]


def test_menu_shows_nothing_chosen_and_its_buttons(chats_root: Path) -> None:
    reply = start_menu.render_start_menu(_fresh(chats_root), _cfg(chats_root), header="started")
    assert t("start_menu_started") in reply.text
    assert reply.text.count(t("start_menu_not_chosen")) == 2
    assert _buttons(reply) == _MENU
    assert reply.keyboard[0] == [
        {"text": t("btn_start_choose_agent"), "callback_data": "S:agent"},
        {"text": t("btn_start_choose_project"), "callback_data": "S:proj"},
    ]
    assert reply.keyboard[1] == [{"text": t("btn_start_resume"), "callback_data": "S:resume"}]


def test_menu_shows_chosen_project(chats_root: Path, tmp_path: Path) -> None:
    proj = tmp_path / "myproj"
    proj.mkdir()
    cs = ChatState(chat_dir=str(proj), agent=NO_AGENT)
    reply = start_menu.render_start_menu(cs, _cfg(chats_root))
    assert "myproj" in reply.text
    assert reply.text.count(t("start_menu_not_chosen")) == 1


async def test_agent_picker_lists_installed_agents(chats_root: Path) -> None:
    _install(claude_ok=False)
    reply = await handle_callback(_cq("S:agent"), _fresh(chats_root), _cfg(chats_root))
    assert _buttons(reply) == ["S:a:agy", "S:a:claude", "S:menu"]
    assert "🚫 Claude" in [b["text"] for row in reply.keyboard for b in row]


async def test_picking_agy_opens_control_panel(chats_root: Path) -> None:
    _install()
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq("S:a:agy"), cs, _cfg(chats_root))
    assert cs.agent == "agy"
    assert "nav:model" in _buttons(reply)
    assert reply.toast == t("toast_agent_switched", agent="Antigravity")


async def test_picking_claude_asks_bridge_or_rc(chats_root: Path) -> None:
    _install()
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq("S:a:claude"), cs, _cfg(chats_root))
    assert cs.agent == NO_AGENT
    assert _buttons(reply) == ["S:claude:chat", "S:claude:rc", "S:agent"]


async def test_claude_without_launcher_goes_straight_to_bridge(chats_root: Path) -> None:
    _install()
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq("S:a:claude"), cs, _cfg(chats_root, launcher=False))
    assert cs.agent == "claude"
    assert "nav:model" in _buttons(reply)


async def test_claude_bridge_chat_opens_control_panel(chats_root: Path) -> None:
    _install()
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq("S:claude:chat"), cs, _cfg(chats_root))
    assert cs.agent == "claude"
    assert "nav:model" in _buttons(reply)


async def test_unavailable_agent_stays_on_menu(chats_root: Path) -> None:
    _install(claude_ok=False)
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq("S:claude:chat"), cs, _cfg(chats_root))
    assert cs.agent == NO_AGENT
    assert _buttons(reply) == _MENU
    assert "unavailable" in reply.toast


async def test_claude_rc_without_project_opens_launcher_picker(chats_root: Path, monkeypatch) -> None:
    _install()
    calls: list[str] = []

    async def fake(data, cs, cfg, *, cli=None):
        calls.append(data)
        return start_menu.BridgeReply("launcher")

    from src.launcher import menu
    monkeypatch.setattr(menu, "handle_launcher_callback", fake)
    cs = _fresh(chats_root)
    await handle_callback(_cq("S:claude:rc"), cs, _cfg(chats_root))
    assert calls == ["L:new"]
    assert cs.agent == NO_AGENT


async def test_claude_rc_with_project_starts_there(chats_root: Path, tmp_path: Path, monkeypatch) -> None:
    _install()
    proj = tmp_path / "myproj"
    proj.mkdir()
    calls: list[str] = []

    async def fake(data, cs, cfg, *, cli=None):
        calls.append(data)
        return start_menu.BridgeReply("launcher")

    from src.launcher import menu
    monkeypatch.setattr(menu, "handle_launcher_callback", fake)
    cs = ChatState(chat_dir=str(proj), agent=NO_AGENT)
    await handle_callback(_cq("S:claude:rc"), cs, _cfg(chats_root))
    assert calls == [f"L:start:{dir_hash(str(proj))}"]


async def test_project_picker_merges_agents_without_duplicates(chats_root: Path, tmp_path: Path) -> None:
    a, b, c = (tmp_path / n for n in ("a", "b", "c"))
    _install(agy_projects=[_proj(a), _proj(b)], claude_projects=[_proj(b), _proj(c)])
    reply = await handle_callback(_cq("S:proj"), _fresh(chats_root), _cfg(chats_root))
    assert _buttons(reply) == [f"S:p:{dir_hash(str(p))}" for p in (a, b, c)] + ["S:menu"]


async def test_project_picker_skips_unavailable_agents(chats_root: Path, tmp_path: Path) -> None:
    _install(agy_projects=[_proj(tmp_path / "a")], claude_projects=[_proj(tmp_path / "c")], claude_ok=False)
    reply = await handle_callback(_cq("S:proj"), _fresh(chats_root), _cfg(chats_root))
    assert _buttons(reply) == [f"S:p:{dir_hash(str(tmp_path / 'a'))}", "S:menu"]


async def test_project_picker_pages(chats_root: Path, tmp_path: Path) -> None:
    _install(agy_projects=[_proj(tmp_path / f"p{i:02}") for i in range(12)])
    first = await handle_callback(_cq("S:proj"), _fresh(chats_root), _cfg(chats_root))
    assert "S:proj:10" in _buttons(first)
    second = await handle_callback(_cq("S:proj:10"), _fresh(chats_root), _cfg(chats_root))
    assert _buttons(second) == [f"S:p:{dir_hash(str(tmp_path / f'p{i:02}'))}" for i in (10, 11)] + [
        "S:menu", "S:proj:0"]


async def test_choosing_project_sets_folder_and_returns_to_menu(chats_root: Path, tmp_path: Path) -> None:
    proj = tmp_path / "myproj"
    proj.mkdir()
    _install(agy_projects=[_proj(proj)])
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq(f"S:p:{dir_hash(str(proj))}"), cs, _cfg(chats_root))
    assert cs.chat_dir == str(proj)
    assert cs.agent == NO_AGENT
    assert _buttons(reply) == _MENU
    assert reply.toast == t("toast_start_project", project="myproj")


async def test_choosing_project_after_agent_drops_session_and_shows_panel(chats_root: Path, tmp_path: Path) -> None:
    proj = tmp_path / "myproj"
    proj.mkdir()
    _install(agy_projects=[_proj(proj)])
    cs = ChatState(chat_dir=str(chats_root / "42"), agent="agy",
                   agents={"agy": AgentSettings(conversation_id="old", has_session=True)})
    reply = await handle_callback(_cq(f"S:p:{dir_hash(str(proj))}"), cs, _cfg(chats_root))
    assert cs.chat_dir == str(proj)
    assert cs.conversation_id == "" and not cs.has_session
    assert "nav:model" in _buttons(reply)


async def test_missing_project_folder_is_refused(chats_root: Path, tmp_path: Path) -> None:
    _install(agy_projects=[_proj(tmp_path / "gone")])
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq(f"S:p:{dir_hash(str(tmp_path / 'gone'))}"), cs, _cfg(chats_root))
    assert cs.chat_dir == str(chats_root / "42")
    assert reply.toast == t("toast_project_missing")


@pytest.mark.parametrize("data", ["S:p:nothex!!", "S:p:deadbeef", "S:bogus", "S:proj:-1x"])
async def test_bad_callback_data_is_harmless(chats_root: Path, data: str) -> None:
    _install()
    cs = _fresh(chats_root)
    reply = await handle_callback(_cq(data), cs, _cfg(chats_root))
    assert cs.agent == NO_AGENT and cs.chat_dir == str(chats_root / "42")
    assert reply.keyboard


async def test_settings_without_agent_shows_start_menu(chats_root: Path) -> None:
    reply = await handle_callback(_cq("nav:settings"), _fresh(chats_root), _cfg(chats_root))
    assert _buttons(reply) == _MENU


class _Msg:
    def __init__(self, text: str) -> None:
        self.text = text
        self.chat_id = 42
        self.user_id = 42


@pytest.mark.parametrize("cmd", ["/settings", "/status", "/model", "/effort", "/usage", "/compact"])
async def test_agent_commands_without_agent_show_start_menu(chats_root: Path, cmd: str) -> None:
    reply = await handle_text_command(_Msg(cmd), _fresh(chats_root), _cfg(chats_root))
    assert t("start_menu_pick_first") in reply.text
    assert _buttons(reply) == _MENU


async def test_start_without_agent_shows_menu(chats_root: Path) -> None:
    reply = await handle_text_command(_Msg("/start"), _fresh(chats_root), _cfg(chats_root))
    assert _buttons(reply) == _MENU


async def test_chat_level_commands_still_work_without_agent(chats_root: Path) -> None:
    reply = await handle_text_command(_Msg("/timeout 30m"), _fresh(chats_root), _cfg(chats_root))
    assert reply.text == t("timeout_set", value="30m")
