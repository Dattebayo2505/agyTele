"""Unit tests for src.core.commands — bridge command handlers."""
from __future__ import annotations

import dataclasses
import json
import shutil
import sqlite3

import pytest

from src.core.commands import (
    BridgeReply,
    _render_project_chats_picker,
    _render_projects_picker,
    handle_callback,
    handle_text_command,
    render_status,
)
from src.core.options import _normalize_workspace_uri, dir_hash
from src.core.config import AgyConfig, Config, LauncherConfig, TelegramConfig
from src.core.state import NO_AGENT, AgentSettings, ChatState
from src.core.telegram import CallbackQuery
from src.agents import registry
from src.agents.agy.agent import AgyAgent
from tests.fake_agent import FakeAgent


def _cfg(model: str = "", mode: str = "code") -> Config:
    return Config(
        telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]),
        agy=AgyConfig(default_workdir="/tmp", model=model, mode=mode),
    )


def _state() -> ChatState:
    return ChatState(chat_dir="/tmp/chat")


class _FakeMsg:
    def __init__(self, text: str, chat_id: int = 42, user_id: int = 42) -> None:
        self.text = text
        self.chat_id = chat_id
        self.user_id = user_id


async def test_start_command() -> None:
    reply = await handle_text_command(_FakeMsg("/start"), _state(), _cfg())
    assert reply is not None
    assert "Hi" in reply.text


async def test_help_command() -> None:
    reply = await handle_text_command(_FakeMsg("/help"), _state(), _cfg())
    assert reply is not None
    assert "Commands" in reply.text


async def test_info_shows_default_model() -> None:
    reply = await handle_text_command(_FakeMsg("/info"), _state(), _cfg(model="gemini-3.6-flash-high"))
    assert reply is not None
    assert "gemini-3.6-flash-high" in reply.text


async def test_info_no_session() -> None:
    reply = await handle_text_command(_FakeMsg("/info"), _state(), _cfg())
    assert reply is not None
    assert "clean" in reply.text.lower()


async def test_thinking_not_available() -> None:
    reply = await handle_text_command(_FakeMsg("/thinking on"), _state(), _cfg())
    assert reply is not None
    assert "available" in reply.text.lower()


async def test_model_picker() -> None:
    reply = await handle_text_command(_FakeMsg("/model"), _state(), _cfg(model="gemini-3.6-flash-high"))
    assert reply is not None
    assert reply.keyboard is not None


async def test_model_set() -> None:
    cs = _state()
    reply = await handle_text_command(_FakeMsg("/model gemini-3.6-flash-high"), cs, _cfg())
    assert reply is not None
    assert cs.model == "gemini-3.6-flash-high"


async def test_reset_clears_session() -> None:
    cs = _state()
    cs.has_session = True
    reply = await handle_text_command(_FakeMsg("/reset"), cs, _cfg())
    assert reply is not None
    assert cs.has_session is False


async def test_unknown_returns_none() -> None:
    reply = await handle_text_command(_FakeMsg("hello world"), _state(), _cfg())
    assert reply is None


async def test_callback_nav_settings() -> None:
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="nav:settings")
    reply = await handle_callback(cq, _state(), _cfg())
    assert reply.keyboard is not None


async def test_callback_model_choice() -> None:
    cs = _state()
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="m:gemini-3.6-flash-high")
    reply = await handle_callback(cq, cs, _cfg())
    assert cs.model == "gemini-3.6-flash-high"
    assert "gemini-3.6-flash-high" in reply.toast


async def test_callback_reset() -> None:
    cs = _state()
    cs.has_session = True
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="R")
    reply = await handle_callback(cq, cs, _cfg())
    assert cs.has_session is False
    assert "reset" in reply.toast.lower()


async def test_callback_mode_choice() -> None:
    cs = _state()
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="M:plan")
    reply = await handle_callback(cq, cs, _cfg())
    assert cs.mode == "plan"
    assert "plan" in reply.toast.lower()


async def test_group_command_scoping() -> None:
    group_msg_bare = _FakeMsg("/start", chat_id=-100123456)
    group_msg_other = _FakeMsg("/start@other_bot", chat_id=-100123456)
    group_msg_mybot = _FakeMsg("/start@my_bot", chat_id=-100123456)

    # 1. Bare /start in a group is ignored
    assert await handle_text_command(group_msg_bare, _state(), _cfg(), bot_username="@my_bot") is None

    # 2. Command for another bot in a group is ignored
    assert await handle_text_command(group_msg_other, _state(), _cfg(), bot_username="@my_bot") is None

    # 3. Command targeting my_bot in a group succeeds
    reply = await handle_text_command(group_msg_mybot, _state(), _cfg(), bot_username="@my_bot")
    assert reply is not None
    assert "Hi" in reply.text


async def test_private_chat_command_scoping() -> None:
    dm_msg_bare = _FakeMsg("/start", chat_id=42)
    dm_msg_other = _FakeMsg("/start@other_bot", chat_id=42)
    dm_msg_mybot = _FakeMsg("/start@my_bot", chat_id=42)

    # 1. Bare /start in DM succeeds
    reply_bare = await handle_text_command(dm_msg_bare, _state(), _cfg(), bot_username="@my_bot")
    assert reply_bare is not None

    # 2. Command targeting another bot in DM is ignored
    assert await handle_text_command(dm_msg_other, _state(), _cfg(), bot_username="@my_bot") is None

    # 3. Command targeting my_bot in DM succeeds
    reply_mybot = await handle_text_command(dm_msg_mybot, _state(), _cfg(), bot_username="@my_bot")
    assert reply_mybot is not None


@pytest.fixture
def dirs_exist(monkeypatch):
    """Fixture DB paths are Windows-style (E:/Projects/...); pretend they exist on any OS."""
    import src.core.commands
    monkeypatch.setattr(src.core.commands, "_is_existing_dir", lambda p: bool(p))


def _init_test_db(db_path: str) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.execute("""
            CREATE TABLE conversation_summaries (
                conversation_id TEXT PRIMARY KEY,
                preview TEXT,
                title TEXT,
                workspace_uris TEXT,
                last_modified_time TEXT
            )
        """)
        conn.executemany(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
            [
                ("cid-1", "Preview 1", "Title 1", json.dumps(["file:///e%3A/Projects/LinkedTrack"]), "2026-08-20T10:00:00Z"),
                ("cid-2", "Preview 2", "Title 2", json.dumps(["file:///e%3A/Projects/LinkedTrack"]), "2026-08-20T12:00:00Z"),
                ("cid-3", "Preview 3", "Title 3", json.dumps(["file:///E:/Projects/Telegrammables/agyTele"]), "2026-08-20T14:00:00Z"),
                ("cid-4", "Preview 4", "Title 4", json.dumps(["file:///e%3A/Projects/OtherRepo"]), "2026-08-19T08:00:00Z"),
            ],
        )


def test_normalize_workspace_uri() -> None:
    norm = _normalize_workspace_uri("file:///e%3A/Projects/LinkedTrack")
    assert norm.replace("\\", "/").lower() == "e:/projects/linkedtrack"
    assert _normalize_workspace_uri("file:///home/user/project").replace("\\", "/") == "/home/user/project"


def test_dir_hash() -> None:
    h1 = dir_hash("E:/Projects/LinkedTrack")
    h2 = dir_hash("e:/projects/linkedtrack")
    assert len(h1) == 8
    assert h1 == h2


async def test_render_projects_picker(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cs.chat_dir = "E:/Projects/LinkedTrack"
    reply = await _render_projects_picker(cs, offset=0, agent=registry.get("agy"))
    assert reply is not None
    assert reply.keyboard is not None
    # 3 projects from _init_test_db + 1 navigation row
    assert len(reply.keyboard) == 4
    # Check that active project has ● marker
    btn_texts = [row[0]["text"] for row in reply.keyboard[:-1]]
    assert any("● 📁 LinkedTrack" in t for t in btn_texts)
    assert any("○ 📁 agyTele" in t for t in btn_texts)
    # Check callback_data format
    btn_cbs = [row[0]["callback_data"] for row in reply.keyboard[:-1]]
    assert all(cb.startswith("proj:") for cb in btn_cbs)
    # Check back button
    assert reply.keyboard[-1][0]["callback_data"] == "nav:settings"


async def test_render_project_chats_picker(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cs.conversation_id = "cid-2"
    dir_h = dir_hash("E:/Projects/LinkedTrack")
    reply = await _render_project_chats_picker(cs, dir_hash=dir_h, agent=registry.get("agy"))
    assert reply is not None
    assert reply.keyboard is not None
    # Topmost button: "➕ New chat"
    assert reply.keyboard[0][0]["callback_data"] == f"newchat:{dir_h}"
    # Next buttons: cid-2 (●) and cid-1 (○)
    assert reply.keyboard[1][0]["callback_data"] == "P:cid-2"
    assert "● " in reply.keyboard[1][0]["text"]
    assert reply.keyboard[2][0]["callback_data"] == "P:cid-1"
    assert "○ " in reply.keyboard[2][0]["text"]
    # Bottom button: "← Back to projects"
    assert reply.keyboard[-1][0]["callback_data"] == "nav:projects"


async def test_handle_callback_nav_projects(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="nav:projects")
    reply = await handle_callback(cq, cs, _cfg())
    assert reply.keyboard is not None
    assert any("📁 LinkedTrack" in row[0]["text"] for row in reply.keyboard[:-1])


async def test_handle_callback_proj_picker(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    dir_h = dir_hash("E:/Projects/LinkedTrack")
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=f"proj:{dir_h}")
    reply = await handle_callback(cq, cs, _cfg())
    assert reply.keyboard is not None
    assert reply.keyboard[0][0]["callback_data"] == f"newchat:{dir_h}"


async def test_handle_callback_new_chat(tmp_path, monkeypatch, dirs_exist) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cs.conversation_id = "old-cid"
    cs.has_session = True
    dir_h = dir_hash("E:/Projects/LinkedTrack")
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=f"newchat:{dir_h}")
    reply = await handle_callback(cq, cs, _cfg())
    assert cs.conversation_id == ""
    assert cs.has_session is False
    assert cs.chat_dir.replace("\\", "/").lower() == "e:/projects/linkedtrack"
    assert "LinkedTrack" in reply.toast


async def test_handle_callback_select_conversation(tmp_path, monkeypatch, dirs_exist) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cs.conversation_id = ""
    cs.has_session = False
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="P:cid-1")
    reply = await handle_callback(cq, cs, _cfg())
    assert cs.conversation_id == "cid-1"
    assert cs.has_session is True
    assert cs.chat_dir.replace("\\", "/").lower() == "e:/projects/linkedtrack"
    assert "selected" in reply.toast.lower()


async def test_settings_projects_full_navigation_cycle(tmp_path, monkeypatch, dirs_exist) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cfg = _cfg()

    # 1. /settings
    settings_reply = await handle_text_command(_FakeMsg("/settings"), cs, cfg)
    assert settings_reply is not None
    assert settings_reply.keyboard is not None
    # Find Projects button in settings
    projects_btn = None
    for row in settings_reply.keyboard:
        for btn in row:
            if btn["callback_data"] == "nav:projects":
                projects_btn = btn
                break
    assert projects_btn is not None
    assert "Projects" in projects_btn["text"]

    # 2. Click Projects button (nav:projects)
    cq_proj = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=projects_btn["callback_data"])
    picker_reply = await handle_callback(cq_proj, cs, cfg)
    assert picker_reply.keyboard is not None
    linked_track_btn = next(btn for row in picker_reply.keyboard for btn in row if "LinkedTrack" in btn["text"])
    assert linked_track_btn["callback_data"].startswith("proj:")

    # 3. Click LinkedTrack project button (proj:<hash>)
    cq_lt = CallbackQuery(update_id=2, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=linked_track_btn["callback_data"])
    chats_reply = await handle_callback(cq_lt, cs, cfg)
    assert chats_reply.keyboard is not None
    assert chats_reply.keyboard[0][0]["text"] == "➕ New chat"
    assert chats_reply.keyboard[0][0]["callback_data"].startswith("newchat:")
    assert chats_reply.keyboard[1][0]["callback_data"] == "P:cid-2"

    # 4. Click New Chat button (newchat:<hash>)
    cq_newchat = CallbackQuery(update_id=3, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=chats_reply.keyboard[0][0]["callback_data"])
    newchat_reply = await handle_callback(cq_newchat, cs, cfg)
    assert cs.conversation_id == ""
    assert cs.has_session is False
    assert cs.chat_dir.replace("\\", "/").lower() == "e:/projects/linkedtrack"
    assert "LinkedTrack" in newchat_reply.toast
    # Navigates back to settings keyboard
    assert any(btn["callback_data"] == "nav:projects" for row in newchat_reply.keyboard for btn in row)


async def test_effort_command_validation() -> None:
    cs = _state()
    cfg = _cfg()

    # Valid choices
    reply = await handle_text_command(_FakeMsg("/effort low"), cs, cfg)
    assert reply is not None
    assert cs.effort == "low"
    assert "low" in reply.text

    reply = await handle_text_command(_FakeMsg("/effort HIGH"), cs, cfg)
    assert reply is not None
    assert cs.effort == "high"

    reply = await handle_text_command(_FakeMsg("/effort default"), cs, cfg)
    assert reply is not None
    assert cs.effort == ""

    # Invalid choices
    reply = await handle_text_command(_FakeMsg("/effort maximum"), cs, cfg)
    assert reply is not None
    assert "Usage" in reply.text
    assert cs.effort == ""

    reply = await handle_text_command(_FakeMsg("/effort"), cs, cfg)
    assert reply is not None
    assert "Usage" in reply.text


async def test_timeout_command_validation() -> None:
    cs = _state()
    cfg = _cfg()

    # Valid timeouts
    for val in ["30s", "15m", "2h", "100"]:
        reply = await handle_text_command(_FakeMsg(f"/timeout {val}"), cs, cfg)
        assert reply is not None
        assert cs.print_timeout == val

    # Invalid timeouts
    reply = await handle_text_command(_FakeMsg("/timeout 10x"), cs, cfg)
    assert reply is not None
    assert "Usage" in reply.text
    assert cs.print_timeout == "100"  # unchanged

    reply = await handle_text_command(_FakeMsg("/timeout"), cs, cfg)
    assert reply is not None
    assert "Usage" in reply.text


async def test_files_command_uses_chat_dir(tmp_path) -> None:
    cfg_dir = tmp_path / "cfg_dir"
    cfg_dir.mkdir()
    chat_dir = tmp_path / "chat_dir"
    chat_dir.mkdir()

    # Place an inbox file in chat_dir/.bridge-inbox
    chat_inbox = chat_dir / ".bridge-inbox"
    chat_inbox.mkdir(parents=True)
    (chat_inbox / "report.pdf").write_bytes(b"pdf data")

    cfg = Config(
        telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]),
        agy=AgyConfig(default_workdir=str(cfg_dir)),
    )
    cs = ChatState(chat_dir=str(chat_dir))

    reply = await handle_text_command(_FakeMsg("/files"), cs, cfg)
    assert reply is not None
    assert "report.pdf" in reply.text


async def test_model_keyboard_and_callback_long_identifier(monkeypatch) -> None:
    import src.core.commands

    long_model_id = "gemini-ultra-extended-preview-specialized-reasoning-benchmark-edition-v2-test"
    assert len(f"m:{long_model_id}") > 64

    keyboard = src.core.commands._model_keyboard("", models=[(long_model_id, "Long Model")])
    btn = keyboard[0][0]
    cb_data = btn["callback_data"]

    # Must be <= 64 bytes
    assert len(cb_data.encode("utf-8")) <= 64
    assert cb_data.startswith("mh:")

    # Click callback
    cs = _state()
    cfg = _cfg()
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=cb_data)
    reply = await handle_callback(cq, cs, cfg)
    assert cs.model == long_model_id
    assert "toast" in dir(reply)







# ── agy 1.5.25 schema, validation & new commands (BUG-CMD-01/02, RUN-01, TURN-02) ──

def _cq(data: str, chat_id: int = 42) -> CallbackQuery:
    return CallbackQuery(update_id=1, callback_query_id="q", chat_id=chat_id, user_id=42, message_id=1, data=data)


def _use_db(monkeypatch, db_file) -> None:
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)


@pytest.mark.parametrize("data", ["nav:projects:", "nav:projects:bad", "nav:projects:-5", "nav:projects:1:2"])
async def test_nav_projects_bad_offset(tmp_path, monkeypatch, data) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    _use_db(monkeypatch, db_file)
    reply = await handle_callback(_cq(data), _state(), _cfg())
    assert reply.keyboard is not None
    assert any("LinkedTrack" in row[0]["text"] for row in reply.keyboard[:-1])


async def test_newchat_missing_dir_keeps_session(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    gone = tmp_path / "gone"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, preview TEXT, title TEXT, "
                     "workspace_uris TEXT, last_modified_time TEXT)")
        conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
                     ("g-1", "p", "t", json.dumps([gone.as_uri()]), "2026-12-01T00:00:00Z"))
    conn.close()
    _use_db(monkeypatch, db_file)
    cs = _state()
    cs.conversation_id, cs.has_session = "keep-me", True
    reply = await handle_callback(_cq(f"newchat:{dir_hash(str(gone))}"), cs, _cfg())
    assert (cs.chat_dir, cs.conversation_id, cs.has_session) == ("/tmp/chat", "keep-me", True)
    assert reply.toast


async def test_newchat_unknown_hash_keeps_session(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    _use_db(monkeypatch, db_file)
    cs = _state()
    cs.conversation_id, cs.has_session = "keep-me", True
    reply = await handle_callback(_cq("newchat:deadbeef"), cs, _cfg())
    assert (cs.conversation_id, cs.has_session) == ("keep-me", True)
    assert "unknown" in reply.toast.lower()


async def test_select_conversation_missing_dir_rejected(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    gone = tmp_path / "gone"
    with sqlite3.connect(db_file) as conn:
        conn.execute("CREATE TABLE conversation_summaries (conversation_id TEXT, preview TEXT, title TEXT, "
                     "workspace_uris TEXT, last_modified_time TEXT)")
        conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
                     ("g-1", "p", "t", json.dumps([gone.as_uri()]), "2026-12-01T00:00:00Z"))
    conn.close()
    _use_db(monkeypatch, db_file)
    cs = _state()
    await handle_callback(_cq("P:g-1"), cs, _cfg())
    assert (cs.chat_dir, cs.conversation_id, cs.has_session) == ("/tmp/chat", "", False)


@pytest.mark.parametrize("data", ["P:-flag", "P:--conversation=x", "P:", "P:unknown-cid", "Ph:0000000000000000"])
async def test_select_conversation_invalid_rejected(tmp_path, monkeypatch, dirs_exist, data) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    _use_db(monkeypatch, db_file)
    cs = _state()
    reply = await handle_callback(_cq(data), cs, _cfg())
    assert cs.conversation_id == "" and cs.has_session is False
    assert "unknown" in reply.toast.lower()


async def test_long_conversation_id_callback_is_hashed(tmp_path, monkeypatch, dirs_exist) -> None:
    import src.core.commands

    long_cid = "c" * 90
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    with sqlite3.connect(db_file) as conn:
        conn.execute("INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?)",
                     (long_cid, "L", "Long", json.dumps(["file:///e%3A/Projects/LinkedTrack"]), "2026-08-21T10:00:00Z"))
    conn.close()
    _use_db(monkeypatch, db_file)
    reply = await _render_project_chats_picker(_state(), dir_hash("E:/Projects/LinkedTrack"), agent=registry.get("agy"))
    cbs = [row[0]["callback_data"] for row in reply.keyboard]
    assert all(len(cb.encode("utf-8")) <= 64 for cb in cbs)
    hashed = next(cb for cb in cbs if cb.startswith("Ph:"))
    # Survives a restart: the in-memory map is gone, the DB lookup re-derives it.
    src.core.commands._CONV_HASHES.clear()
    cs = _state()
    await handle_callback(_cq(hashed), cs, _cfg())
    assert cs.conversation_id == long_cid and cs.has_session is True


async def test_start_for_other_bot_ignored_when_username_unknown() -> None:
    assert await handle_text_command(_FakeMsg("/start@other_bot"), _state(), _cfg(), bot_username="?") is None
    assert await handle_text_command(_FakeMsg("/start@other_bot"), _state(), _cfg(), bot_username="") is None
    assert await handle_text_command(_FakeMsg("/start"), _state(), _cfg(), bot_username="?") is not None


@pytest.mark.parametrize("arg,expected", [
    ("Plan", "plan"), ("  PLAN ", "plan"), ("code", "auto"), ("auto", "auto"),
    ("accept-edits", "accept-edits"), ("default", ""),
])
async def test_mode_command_normalizes(arg, expected) -> None:
    cs = _state()
    cs.mode = "plan" if expected == "" else ""
    reply = await handle_text_command(_FakeMsg(f"/mode {arg}"), cs, _cfg())
    assert reply is not None
    assert cs.mode == expected


async def test_mode_command_rejects_unknown() -> None:
    cs = _state()
    reply = await handle_text_command(_FakeMsg("/mode yolo"), cs, _cfg())
    assert cs.mode == "" and "yolo" in reply.text


async def test_mode_callback_accept_edits_and_choices() -> None:
    from src.core.commands import MODE_CHOICES

    assert [v for v, _ in MODE_CHOICES] == ["auto", "accept-edits", "plan", "ask"]
    cs = _state()
    reply = await handle_callback(_cq("M:accept-edits"), cs, _cfg())
    assert cs.mode == "accept-edits" and "accept-edits" in reply.toast
    await handle_callback(_cq("M:code"), cs, _cfg())
    assert cs.mode == "accept-edits"  # legacy alias is not a button value


async def test_status_shows_canonical_config_mode() -> None:
    reply = await handle_text_command(_FakeMsg("/status"), _state(), _cfg(mode="code"))
    assert "auto" in reply.text


def test_normalize_workspace_uri_variants() -> None:
    norm = lambda u: _normalize_workspace_uri(u).replace("\\", "/")
    assert norm("file://localhost/E:/foo").lower() == "e:/foo"
    assert norm("file://LOCALHOST/home/user/p") == "/home/user/p"
    assert norm("file://E:/foo").lower() == "e:/foo"
    assert norm("file://server/share/path") == "//server/share/path"
    assert _normalize_workspace_uri("C:foo") == ""
    assert _normalize_workspace_uri("file:///C:foo") == ""
    assert _normalize_workspace_uri("") == ""


async def test_files_clean(tmp_path) -> None:
    inbox = tmp_path / ".bridge-inbox"
    inbox.mkdir()
    (inbox / "a.txt").write_text("a")
    (inbox / "b.txt").write_text("b")
    import os, time
    old = time.time() - 5
    for f in inbox.iterdir():
        os.utime(f, (old, old))
    cs = ChatState(chat_dir=str(tmp_path))
    reply = await handle_text_command(_FakeMsg("/files clean"), cs, _cfg())
    assert "2" in reply.text
    assert list(inbox.iterdir()) == []


async def test_files_names_wrapped_in_code(tmp_path) -> None:
    inbox = tmp_path / ".bridge-inbox"
    inbox.mkdir()
    (inbox / "__foo_.py").write_text("x")
    reply = await handle_text_command(_FakeMsg("/files"), ChatState(chat_dir=str(tmp_path)), _cfg())
    assert "`__foo_.py" in reply.text


async def test_files_without_workdir() -> None:
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig(default_workdir=""))
    reply = await handle_text_command(_FakeMsg("/files"), ChatState(chat_dir=""), cfg)
    assert reply is not None and "folder" in reply.text.lower()


async def test_tree_sends_the_work_folder_as_an_html_document(tmp_path) -> None:
    proj = tmp_path / "proj"
    (proj / "src").mkdir(parents=True)
    (proj / "src" / "a.py").write_text("abc")
    # No agent picked yet: /tree only reads the folder, so it must still work.
    cs = ChatState(chat_dir=str(proj), agent=NO_AGENT)

    reply = await handle_text_command(_FakeMsg("/tree"), cs, _cfg())

    assert reply is not None and reply.document is not None
    try:
        assert reply.document.suffix == ".html"
        assert reply.document.name.startswith("proj-tree-")
        assert "a.py" in reply.document.read_text(encoding="utf-8")
        assert "`proj`" in reply.text and "1 files" in reply.text and "3 B" in reply.text
    finally:
        shutil.rmtree(reply.document.parent)


async def test_tree_without_workdir() -> None:
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig(default_workdir=""))
    reply = await handle_text_command(_FakeMsg("/tree"), ChatState(chat_dir=""), cfg)
    assert reply is not None and reply.document is None
    assert "folder" in reply.text.lower()


async def test_tree_with_missing_workdir(tmp_path) -> None:
    reply = await handle_text_command(_FakeMsg("/tree"), ChatState(chat_dir=str(tmp_path / "gone")), _cfg())
    assert reply is not None and reply.document is None
    assert "gone" in reply.text


async def test_queue_command_uses_daemon_queue(monkeypatch) -> None:
    import src.core.daemon

    class _Q:
        def status(self) -> list[str]:
            return ["Active: yes", "Queue: empty"]

    monkeypatch.setattr(src.core.daemon, "_QUEUE", _Q())
    reply = await handle_text_command(_FakeMsg("/queue"), _state(), _cfg())
    assert "Active: yes" in reply.text and "Queue: empty" in reply.text


async def test_reset_clears_conversation_id() -> None:
    cs = _state()
    cs.has_session, cs.conversation_id = True, "cid-9"
    await handle_text_command(_FakeMsg("/reset"), cs, _cfg())
    assert cs.conversation_id == "" and cs.has_session is False


async def test_stop_uses_stop_chat(monkeypatch) -> None:
    import src.core.turn

    calls: list[int] = []
    monkeypatch.setattr(src.core.turn, "stop_chat", lambda cid: calls.append(cid) or True)
    reply = await handle_text_command(_FakeMsg("/stop", chat_id=7), _state(), _cfg())
    assert calls == [7] and "Stopping" in reply.text

    reply = await handle_callback(_cq("stop_turn", chat_id=8), _state(), _cfg())
    assert calls == [7, 8]
    assert reply.edit_message is False and reply.toast

    monkeypatch.setattr(src.core.turn, "stop_chat", lambda cid: False)
    reply = await handle_callback(_cq("stop_turn"), _state(), _cfg())
    assert reply.edit_message is False


async def test_usage_command_renders_buckets(monkeypatch) -> None:
    import src.agents.agy.usage
    from src.agents.agy.usage import UsageBucket

    seen: list[str] = []

    async def fake_fetch(agy_path: str = "agy", **kw):
        seen.append(agy_path)
        return [
            UsageBucket("Gemini Models", "", "gemini-weekly", "Weekly Limit Remaining", "weekly", 0.551, "2999-01-01T00:00:00Z"),
            UsageBucket("Gemini Models", "", "gemini-5h", "Five Hour Limit Remaining", "5h", 0.0, "bad-time"),
            UsageBucket("Other", "", "x", "", "", None, ""),
        ]

    monkeypatch.setattr(src.agents.agy.usage, "fetch_usage", fake_fetch)
    registry.install({"agy": AgyAgent("/opt/agy")})
    reply = await handle_text_command(_FakeMsg("/usage"), _state(), _cfg())
    assert seen == ["/opt/agy"]
    assert "Gemini Models" in reply.text and "Other" in reply.text
    assert "Weekly Limit Remaining: 55% remaining (resets in" in reply.text
    assert "Five Hour Limit Remaining: 0% remaining\n" in reply.text
    assert "x: ? remaining" in reply.text


async def test_usage_command_unavailable(monkeypatch) -> None:
    import src.agents.agy.usage

    async def fake_fetch(agy_path: str = "agy", **kw):
        return None

    monkeypatch.setattr(src.agents.agy.usage, "fetch_usage", fake_fetch)
    reply = await handle_text_command(_FakeMsg("/usage"), _state(), _cfg())
    assert "unavailable" in reply.text.lower()


def test_format_countdown() -> None:
    from datetime import datetime, timezone
    from src.core.commands import _format_countdown

    now = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    assert _format_countdown("2026-12-08T12:55:30Z", now) == "3d 0h"
    assert _format_countdown("2026-12-05T15:52:13Z", now) == "3h 52m"
    assert _format_countdown("2026-12-05T12:07:00Z", now) == "7m"
    assert _format_countdown("2026-12-01T00:00:00Z", now) == "0m"
    assert _format_countdown("garbage", now) == ""


class _FakeProc:
    def __init__(self, returncode: int = 0, hang: bool = False) -> None:
        self.returncode = returncode
        self.hang = hang
        self.killed = False

    async def communicate(self):
        if self.hang:
            import asyncio
            await asyncio.sleep(3600)
        return b"", b"some stderr"

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return -9


async def test_compact_runs_agy_with_valid_conversation(monkeypatch) -> None:
    import asyncio
    import src.core.commands

    seen: dict = {}

    async def fake_exec(*args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        return _FakeProc(0)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(src.agents.agy.agent.shutil, "which", lambda p: None)
    cs = _state()
    cs.conversation_id = "0b7e2c3a-1111-4c2d-9e8f-123456789abc"
    registry.install({"agy": AgyAgent("/opt/agy")})
    reply = await handle_text_command(_FakeMsg("/compact"), cs, _cfg())
    assert seen["args"] == ("/opt/agy", "conversations", "compact", "--yes", cs.conversation_id)
    assert seen["kwargs"]["stdin"] == asyncio.subprocess.DEVNULL
    assert "compacted" in reply.text.lower()


async def test_compact_failure_and_timeout(monkeypatch) -> None:
    import asyncio
    import src.core.commands

    cs = _state()
    cs.conversation_id = "cid-1"
    procs: list[_FakeProc] = []

    async def fail_exec(*args, **kwargs):
        procs.append(_FakeProc(4))
        return procs[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_exec)
    reply = await handle_text_command(_FakeMsg("/compact"), cs, _cfg())
    assert "4" in reply.text

    async def hang_exec(*args, **kwargs):
        procs.append(_FakeProc(hang=True))
        return procs[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", hang_exec)
    monkeypatch.setattr(src.agents.agy.agent, "_COMPACT_TIMEOUT_S", 0.05)
    reply = await handle_text_command(_FakeMsg("/compact"), cs, _cfg())
    assert procs[-1].killed is True
    assert "timed out" in reply.text.lower()


async def test_compact_without_conversation_does_not_spawn(monkeypatch) -> None:
    import asyncio

    async def boom(*a, **k):
        raise AssertionError("must not spawn agy")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", boom)
    for cid in ("", "-rf"):
        cs = _state()
        cs.conversation_id = cid
        reply = await handle_text_command(_FakeMsg("/compact"), cs, _cfg())
        assert "no active conversation" in reply.text.lower()


async def test_effort_new_levels() -> None:
    from src.core.options import EFFORT_LEVELS
    from src.core.commands import EFFORT_CHOICES

    assert EFFORT_CHOICES == EFFORT_LEVELS == ("low", "medium", "high", "xhigh", "max")
    cs = _state()
    for level in ("xhigh", "MAX"):
        await handle_text_command(_FakeMsg(f"/effort {level}"), cs, _cfg())
        assert cs.effort == level.lower()
    await handle_callback(_cq("e:xhigh"), cs, _cfg())
    assert cs.effort == "xhigh"


async def test_timeout_accepts_unlimited_and_hours_rejects_flags() -> None:
    cs = _state()
    for val in ("1h", "0", "1h30m"):
        await handle_text_command(_FakeMsg(f"/timeout {val}"), cs, _cfg())
        assert cs.print_timeout == val
    for bad in ("-5", "--print-timeout", "1d", "9" * 40):
        await handle_text_command(_FakeMsg(f"/timeout {bad}"), cs, _cfg())
        assert cs.print_timeout == "1h30m"


async def test_model_picker_uses_agy_path(monkeypatch) -> None:
    import src.core.commands

    seen: list[str] = []

    async def fake_models(agy_path: str = "agy", force_refresh: bool = False):
        seen.append(agy_path)
        return [("gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)")]

    monkeypatch.setattr(src.agents.agy.agent, "get_available_models_async", fake_models)
    registry.install({"agy": AgyAgent("/opt/agy")})
    reply = await handle_callback(_cq("nav:model"), _state(), _cfg())
    assert "Gemini 4 Hydrogen" in reply.keyboard[0][0]["text"]
    registry.install({"agy": AgyAgent("/opt/agy2")})
    await handle_text_command(_FakeMsg("/model"), _state(), _cfg())
    assert seen == ["/opt/agy", "/opt/agy2"]


async def test_mh_callback_survives_restart(monkeypatch) -> None:
    import src.core.commands

    long_id = "gemini-4-hydrogen-extended-preview-specialized-reasoning-benchmark-xhigh"

    async def fake_models(agy_path: str = "agy", force_refresh: bool = False):
        return [(long_id, "Long")]

    monkeypatch.setattr(src.agents.agy.agent, "get_available_models_async", fake_models)
    src.core.commands._MODEL_HASHES.clear()
    cs = _state()
    await handle_callback(_cq(f"mh:{src.core.commands._model_hash(long_id)}"), cs, _cfg())
    assert cs.model == long_id


def test_default_model_is_gemini_4_hydrogen() -> None:
    assert registry.get("agy").default_model == "gemini-4-hydrogen"


def test_display_path_home_collapsing(monkeypatch) -> None:
    import os
    from pathlib import Path
    from src.core.commands import _display_path

    home = Path.home()
    monkeypatch.setattr(os.path, "expanduser", lambda p: str(home) if p == "~" else p)
    assert _display_path(str(home / "proj")).replace("\\", "/") == "~/proj"
    sibling = str(home) + "2" + os.sep + "proj"
    assert _display_path(sibling) == sibling
    if os.name == "nt":
        assert _display_path(str(home / "proj").upper()).replace("\\", "/").lower() == "~/proj"


# ── Agent picker (Phase 2) ─────────────────────────────────────────────

def _install_claude(**kw: object) -> FakeAgent:
    fake = FakeAgent("claude", "Claude", **kw)  # type: ignore[arg-type]
    registry.install({"claude": fake})
    return fake


def _agent_cq(data: str) -> CallbackQuery:
    return CallbackQuery(update_id=1, callback_query_id="q", user_id=42, chat_id=42, data=data, message_id=1)


async def test_settings_keyboard_has_agent_button() -> None:
    reply = await handle_text_command(_FakeMsg("/settings"), _state(), _cfg())
    assert reply.keyboard[0] == [{"text": "🤖 Agent: agy", "callback_data": "nav:agent"}]


async def test_agent_picker_marks_current_and_unavailable() -> None:
    _install_claude(ok=False, reason="adapter not found")
    reply = await handle_callback(_agent_cq("nav:agent"), _state(), _cfg())
    buttons = [b for row in reply.keyboard for b in row]
    assert {"text": "✅ agy", "callback_data": "A:agy"} in buttons
    assert {"text": "🚫 Claude", "callback_data": "A:claude"} in buttons
    assert buttons[-1]["callback_data"] == "nav:settings"
    assert "agy" in reply.text


async def test_switch_agent_clears_only_target_session() -> None:
    _install_claude()
    cs = _state()
    cs.conversation_id, cs.has_session = "a1", True
    cs.agents["claude"] = AgentSettings(conversation_id="c1", has_session=True)
    reply = await handle_callback(_agent_cq("A:claude"), cs, _cfg())
    assert cs.agent == "claude"
    assert cs.conversation_id == "" and cs.has_session is False
    assert cs.agents["agy"].conversation_id == "a1" and cs.agents["agy"].has_session is True
    assert "Claude" in reply.toast


async def test_switch_agent_refused_during_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_claude()
    monkeypatch.setattr("src.core.turn.is_turn_active", lambda chat_id: True)
    cs = _state()
    reply = await handle_callback(_agent_cq("A:claude"), cs, _cfg())
    assert cs.agent == "agy"
    assert reply.toast == "Finish or stop the current turn before switching agents."


async def test_switch_to_unavailable_agent_shows_reason() -> None:
    _install_claude(ok=False, reason="adapter not found")
    cs = _state()
    reply = await handle_callback(_agent_cq("A:claude"), cs, _cfg())
    assert cs.agent == "agy"
    assert reply.toast == "Claude is unavailable: adapter not found"


async def test_status_names_agent() -> None:
    _install_claude()
    cs = _state()
    assert "Agent:      agy" in render_status(cs, _cfg())
    await handle_callback(_agent_cq("A:claude"), cs, _cfg())
    assert "Agent:      Claude" in render_status(cs, _cfg())


# ── Session release (Phase 2) ──────────────────────────────────────────


def _claude_state(cid: str = "c1") -> ChatState:
    cs = ChatState(chat_dir="/tmp/chat", agent="claude")
    cs.conversation_id, cs.has_session = cid, True
    return cs


async def test_reset_releases_session() -> None:
    fake = _install_claude()
    cs = _claude_state()
    await handle_text_command(_FakeMsg("/reset"), cs, _cfg())
    assert fake.released == ["c1"] and cs.conversation_id == "" and cs.has_session is False
    fake.released.clear()
    cs = _claude_state()
    await handle_callback(_agent_cq("R"), cs, _cfg())
    assert fake.released == ["c1"] and cs.conversation_id == ""


async def test_selecting_other_conversation_releases_previous() -> None:
    fake = _install_claude()
    cs = _claude_state()
    await handle_callback(_agent_cq("P:c2"), cs, _cfg())
    assert cs.conversation_id == "c2"
    assert fake.released == ["c1"]
    await handle_callback(_agent_cq("P:c2"), cs, _cfg())
    assert fake.released == ["c1"]  # re-picking the open session keeps it


async def test_agent_switch_releases_old_session_keeps_id() -> None:
    agy = FakeAgent("agy", "agy")
    registry.install({"agy": agy})
    _install_claude()
    cs = _state()
    cs.conversation_id, cs.has_session = "a1", True
    await handle_callback(_agent_cq("A:claude"), cs, _cfg())
    assert cs.agent == "claude"
    assert agy.released == ["a1"]
    assert cs.agents["agy"].conversation_id == "a1"


async def test_no_release_during_active_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _install_claude()
    monkeypatch.setattr("src.core.turn.is_turn_active", lambda chat_id: True)
    cs = _claude_state()
    await handle_text_command(_FakeMsg("/reset"), cs, _cfg())
    assert cs.conversation_id == "" and cs.has_session is False
    assert fake.released == []


# ── Claude usage and phone link (Phase 2) ──────────────────────────────


async def test_usage_command_without_snapshot_says_send_first() -> None:
    fake = _install_claude()
    fake.usage_unavailable_key = "usage_claude_not_seen"
    reply = await handle_text_command(_FakeMsg("/usage"), ChatState(chat_dir="/tmp/chat", agent="claude"), _cfg())
    assert reply.text == "📊 No Claude quota seen yet. Send a message first, then try /usage again."


async def test_settings_shows_phone_button_while_session_open() -> None:
    fake = _install_claude()
    fake.remote = "https://claude.ai/code/session_01ABC"
    reply = await handle_text_command(_FakeMsg("/settings"), _claude_state(), _cfg())
    assert reply.keyboard[-1] == [{"text": "📱 Continue on phone", "url": fake.remote}]
    plain = await handle_text_command(_FakeMsg("/settings"), ChatState(chat_dir="/tmp/chat", agent="claude"), _cfg())
    assert all("url" not in b for row in plain.keyboard for b in row)


async def test_settings_has_sessions_button() -> None:
    reply = await handle_text_command(_FakeMsg("/settings"), _state(), _cfg())
    assert any(b["callback_data"] == "L:list" for row in reply.keyboard for b in row)


async def test_settings_hides_sessions_when_disabled() -> None:
    cfg = dataclasses.replace(_cfg(), launcher=LauncherConfig(enabled=False))
    reply = await handle_text_command(_FakeMsg("/settings"), _state(), cfg)
    assert not any(b.get("callback_data") == "L:list" for row in reply.keyboard for b in row)


async def test_sessions_command_routes_to_launcher(monkeypatch) -> None:
    async def fake_render(cfg, **kw):
        return BridgeReply("SESSIONS")

    monkeypatch.setattr("src.launcher.menu.render_sessions", fake_render)
    assert (await handle_text_command(_FakeMsg("/sessions"), _state(), _cfg())).text == "SESSIONS"


async def test_sessions_disabled_reply() -> None:
    from src.core.strings import t

    cfg = dataclasses.replace(_cfg(), launcher=LauncherConfig(enabled=False))
    reply = await handle_text_command(_FakeMsg("/sessions"), _state(), cfg)
    assert reply.text == t("launcher_disabled")


async def test_launcher_callback_routes(monkeypatch) -> None:
    seen: list[str] = []

    async def fake_cb(data, cs, cfg, **kw):
        seen.append(data)
        return BridgeReply("X")

    monkeypatch.setattr("src.launcher.menu.handle_launcher_callback", fake_cb)
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="L:list")
    assert (await handle_callback(cq, _state(), _cfg())).text == "X"
    assert seen == ["L:list"]


async def test_launcher_callback_disabled() -> None:
    from src.core.strings import t

    cfg = dataclasses.replace(_cfg(), launcher=LauncherConfig(enabled=False))
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="L:stop:62f34698")
    reply = await handle_callback(cq, _state(), cfg)
    assert reply.text == reply.toast == t("launcher_disabled")
