"""Unit tests for src.commands — bridge command handlers."""
from __future__ import annotations

import json
import sqlite3

from src.commands import (
    _dir_hash,
    _get_project_conversations_from_db,
    _get_recent_projects_from_db,
    _normalize_workspace_uri,
    _render_project_chats_picker,
    _render_projects_picker,
    handle_callback,
    handle_text_command,
)
from src.config import AgyConfig, Config, TelegramConfig
from src.state import ChatState
from src.telegram import CallbackQuery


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
    reply = handle_callback(cq, _state(), _cfg())
    assert reply.keyboard is not None


async def test_callback_model_choice() -> None:
    cs = _state()
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="m:gemini-3.6-flash-high")
    reply = handle_callback(cq, cs, _cfg())
    assert cs.model == "gemini-3.6-flash-high"
    assert "gemini-3.6-flash-high" in reply.toast


async def test_callback_reset() -> None:
    cs = _state()
    cs.has_session = True
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="R")
    reply = handle_callback(cq, cs, _cfg())
    assert cs.has_session is False
    assert "reset" in reply.toast.lower()


async def test_callback_mode_choice() -> None:
    cs = _state()
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="M:plan")
    reply = handle_callback(cq, cs, _cfg())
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
    h1 = _dir_hash("E:/Projects/LinkedTrack")
    h2 = _dir_hash("e:/projects/linkedtrack")
    assert len(h1) == 8
    assert h1 == h2


def test_get_recent_projects_from_db(tmp_path) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    projects = _get_recent_projects_from_db(str(db_file))
    assert len(projects) == 3
    # Top project should be agyTele (14:00), then LinkedTrack (12:00), then OtherRepo (yesterday)
    assert "agyTele" in projects[0]["folder_name"]
    assert "LinkedTrack" in projects[1]["folder_name"]
    assert "OtherRepo" in projects[2]["folder_name"]
    for p in projects:
        assert "dir_path" in p
        assert "folder_name" in p
        assert "dir_hash" in p
        assert "last_modified_time" in p


def test_get_project_conversations_from_db(tmp_path) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    chats = _get_project_conversations_from_db("E:/Projects/LinkedTrack", str(db_file), limit=5)
    assert len(chats) == 2
    # Should be sorted newest first: cid-2, then cid-1
    assert chats[0]["conversation_id"] == "cid-2"
    assert chats[1]["conversation_id"] == "cid-1"
    assert "Title 2" in chats[0]["snippet"]


def test_render_projects_picker(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cs.chat_dir = "E:/Projects/LinkedTrack"
    reply = _render_projects_picker(cs, offset=0)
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


def test_render_project_chats_picker(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cs.conversation_id = "cid-2"
    dir_h = _dir_hash("E:/Projects/LinkedTrack")
    reply = _render_project_chats_picker(cs, dir_hash=dir_h)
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


def test_handle_callback_nav_projects(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="nav:projects")
    reply = handle_callback(cq, cs, _cfg())
    assert reply.keyboard is not None
    assert any("📁 LinkedTrack" in row[0]["text"] for row in reply.keyboard[:-1])


def test_handle_callback_proj_picker(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    dir_h = _dir_hash("E:/Projects/LinkedTrack")
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=f"proj:{dir_h}")
    reply = handle_callback(cq, cs, _cfg())
    assert reply.keyboard is not None
    assert reply.keyboard[0][0]["callback_data"] == f"newchat:{dir_h}"


def test_handle_callback_new_chat(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cs.conversation_id = "old-cid"
    cs.has_session = True
    dir_h = _dir_hash("E:/Projects/LinkedTrack")
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=f"newchat:{dir_h}")
    reply = handle_callback(cq, cs, _cfg())
    assert cs.conversation_id == ""
    assert cs.has_session is False
    assert cs.chat_dir.replace("\\", "/").lower() == "e:/projects/linkedtrack"
    assert "LinkedTrack" in reply.toast


def test_handle_callback_select_conversation(tmp_path, monkeypatch) -> None:
    db_file = tmp_path / "conversation_summaries.db"
    _init_test_db(str(db_file))
    monkeypatch.setattr("os.path.expanduser", lambda p: str(db_file) if "conversation_summaries.db" in p else p)

    cs = _state()
    cs.conversation_id = ""
    cs.has_session = False
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data="P:cid-1")
    reply = handle_callback(cq, cs, _cfg())
    assert cs.conversation_id == "cid-1"
    assert cs.has_session is True
    assert cs.chat_dir.replace("\\", "/").lower() == "e:/projects/linkedtrack"
    assert "selected" in reply.toast.lower() or "выбран" in reply.toast.lower()


async def test_settings_projects_full_navigation_cycle(tmp_path, monkeypatch) -> None:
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
    assert "Projects" in projects_btn["text"] or "Проекты" in projects_btn["text"]

    # 2. Click Projects button (nav:projects)
    cq_proj = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=projects_btn["callback_data"])
    picker_reply = handle_callback(cq_proj, cs, cfg)
    assert picker_reply.keyboard is not None
    linked_track_btn = next(btn for row in picker_reply.keyboard for btn in row if "LinkedTrack" in btn["text"])
    assert linked_track_btn["callback_data"].startswith("proj:")

    # 3. Click LinkedTrack project button (proj:<hash>)
    cq_lt = CallbackQuery(update_id=2, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=linked_track_btn["callback_data"])
    chats_reply = handle_callback(cq_lt, cs, cfg)
    assert chats_reply.keyboard is not None
    assert chats_reply.keyboard[0][0]["text"] == "➕ New chat"
    assert chats_reply.keyboard[0][0]["callback_data"].startswith("newchat:")
    assert chats_reply.keyboard[1][0]["callback_data"] == "P:cid-2"

    # 4. Click New Chat button (newchat:<hash>)
    cq_newchat = CallbackQuery(update_id=3, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=chats_reply.keyboard[0][0]["callback_data"])
    newchat_reply = handle_callback(cq_newchat, cs, cfg)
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
    assert "Usage" in reply.text or "Используйте" in reply.text
    assert cs.effort == ""

    reply = await handle_text_command(_FakeMsg("/effort"), cs, cfg)
    assert reply is not None
    assert "Usage" in reply.text or "Используйте" in reply.text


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
    assert "Usage" in reply.text or "Используйте" in reply.text
    assert cs.print_timeout == "100"  # unchanged

    reply = await handle_text_command(_FakeMsg("/timeout"), cs, cfg)
    assert reply is not None
    assert "Usage" in reply.text or "Используйте" in reply.text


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


def test_model_keyboard_and_callback_long_identifier(monkeypatch) -> None:
    import src.commands

    long_model_id = "gemini-ultra-extended-preview-specialized-reasoning-benchmark-edition-v2-test"
    assert len(f"m:{long_model_id}") > 64

    monkeypatch.setattr(src.commands, "get_available_models", lambda: [(long_model_id, "Long Model")])

    keyboard = src.commands._model_keyboard("")
    btn = keyboard[0][0]
    cb_data = btn["callback_data"]

    # Must be <= 64 bytes
    assert len(cb_data.encode("utf-8")) <= 64
    assert cb_data.startswith("mh:")

    # Click callback
    cs = _state()
    cfg = _cfg()
    cq = CallbackQuery(update_id=1, callback_query_id="q", chat_id=42, user_id=42, message_id=1, data=cb_data)
    reply = handle_callback(cq, cs, cfg)
    assert cs.model == long_model_id
    assert "toast" in dir(reply)





