"""Tests for src.agents.registry — installed agents and per-chat resolution."""
from __future__ import annotations

import pytest

from src.agents import registry
from src.agents.agy.agent import AgyAgent
from src.agents.base import Agent
from src.core.config import AgyConfig, Config, TelegramConfig
from src.core.state import ChatState
from tests.fake_agent import FakeAgent


@pytest.fixture
def cs() -> ChatState:
    return ChatState(chat_dir="/tmp/chat")


@pytest.fixture
def cfg() -> Config:
    return Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())


def test_agent_for_returns_installed_agy(cs: ChatState, cfg: Config) -> None:
    a = AgyAgent("agy")
    registry.install({"agy": a})
    assert registry.agent_for(cs, cfg) is a


def test_get_unknown_raises() -> None:
    registry.reset()
    with pytest.raises(KeyError):
        registry.get("claude")


def test_agy_agent_satisfies_protocol() -> None:
    assert isinstance(AgyAgent("agy"), Agent)


def test_agent_for_uses_chat_agent(cs: ChatState, cfg: Config) -> None:
    fake = FakeAgent("claude")
    registry.install({"agy": AgyAgent("agy"), "claude": fake})
    cs.agent = "claude"
    assert registry.agent_for(cs, cfg) is fake


def test_agent_for_falls_back_to_agy(cs: ChatState, cfg: Config) -> None:
    a = AgyAgent("agy")
    registry.reset()
    registry.install({"agy": a})
    cs.agent = "claude"
    assert registry.agent_for(cs, cfg) is a
