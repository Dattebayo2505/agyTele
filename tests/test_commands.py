"""Unit tests for src.commands — bridge command handlers."""
from __future__ import annotations

from src.commands import handle_callback, handle_text_command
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

