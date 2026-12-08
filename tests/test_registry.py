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


def test_default_agents_include_claude(tmp_path, cfg: Config, monkeypatch) -> None:
    from src.agents.claude.agent import ClaudeAgent

    monkeypatch.delenv("CLAUDE_ACP_BIN", raising=False)
    agents = registry.default_agents("agy", chats_root=tmp_path, cfg=cfg)
    assert set(agents) == {"agy", "claude"}
    assert isinstance(agents["claude"], ClaudeAgent)
    assert agents["claude"].adapter_path == "claude-agent-acp"
    assert agents["claude"].chats_root == tmp_path


def test_claude_adapter_path_env_overrides_config(monkeypatch, cfg: Config) -> None:
    from dataclasses import replace

    from src.core.config import ClaudeConfig

    monkeypatch.delenv("CLAUDE_ACP_BIN", raising=False)
    cfg = replace(cfg, claude=ClaudeConfig(adapter_path="C:/cfg/claude-agent-acp.cmd"))
    assert registry.default_agents("agy", cfg=cfg)["claude"].adapter_path == "C:/cfg/claude-agent-acp.cmd"
    monkeypatch.setenv("CLAUDE_ACP_BIN", "C:/env/claude-agent-acp.cmd")
    assert registry.default_agents("agy", cfg=cfg)["claude"].adapter_path == "C:/env/claude-agent-acp.cmd"


def test_unchosen_chat_falls_back_to_config_agent() -> None:
    from types import SimpleNamespace

    from src.core.state import NO_AGENT, ChatState
    from tests.fake_agent import FakeAgent

    registry.install({"claude": FakeAgent()})
    cs = ChatState("d", agent=NO_AGENT)
    assert registry.agent_for(cs, SimpleNamespace(agent="claude")).name == "claude"
    assert registry.agent_for(cs, SimpleNamespace(agent="agy")).name == "agy"
