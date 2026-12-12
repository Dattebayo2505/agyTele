"""Tests for src.agents.agy.agent — AgyAgent backend selection and usage."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from src.acp import client as acp_client
from src.acp.client import AcpStartError
from src.agents.agy.agent import AgyAgent
from src.agents.base import TurnHooks, TurnRequest, TurnResult
from src.core.config import AgyConfig, Config, TelegramConfig


def _cfg(backend: str) -> Config:
    return Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig(backend=backend))


@pytest.fixture
def cfg_acp() -> Config:
    return _cfg("acp")


@pytest.fixture
def cfg_print() -> Config:
    return _cfg("print")


@pytest.fixture
def req(cfg_acp: Config) -> TurnRequest:
    return TurnRequest(prompt="hi", chat_dir="/tmp/c", has_session=False, session_id="", model="",
                       mode="auto", effort="", timeout="", cfg=cfg_acp)


@pytest.fixture
def hooks() -> TurnHooks:
    return TurnHooks(stop_event=asyncio.Event())


async def test_run_turn_falls_back_to_print_when_acp_start_fails(
    monkeypatch: pytest.MonkeyPatch, cfg_acp: Config, req: TurnRequest, hooks: TurnHooks,
) -> None:
    monkeypatch.setattr(acp_client, "get_active_client", lambda: object())

    async def boom(*a: Any, **k: Any) -> TurnResult:
        raise AcpStartError("down")

    printed = TurnResult("from print", 0, stderr="")

    async def fake_print(**k: Any) -> TurnResult:
        return printed

    monkeypatch.setattr("src.agents.agy.agent.run_agy_acp", boom)
    monkeypatch.setattr("src.agents.agy.agent.run_agy", fake_print)
    assert await AgyAgent("agy").run_turn(req, hooks) is printed


async def test_start_with_print_backend_spawns_nothing(monkeypatch: pytest.MonkeyPatch, cfg_print: Config) -> None:
    monkeypatch.setattr("src.agents.agy.agent.AcpClient", lambda *a, **k: pytest.fail("ACP started"))
    agent = AgyAgent("agy")
    await agent.start(cfg_print)
    await agent.close()
    assert acp_client.get_active_client() is None


async def test_usage_report_none_when_agy_usage_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    async def none(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr("src.agents.agy.usage.fetch_usage", none)
    assert await AgyAgent("agy").usage_report() is None


async def test_agy_session_methods_are_async() -> None:
    import inspect

    for name in ("list_projects", "list_sessions", "session_workspace", "find_session_by_hash",
                 "release_session", "last_activity"):
        assert inspect.iscoroutinefunction(getattr(AgyAgent, name)), name
    assert AgyAgent("agy").remote_url("x") == ""
    assert AgyAgent("agy").holds_session("x") is False
    assert await AgyAgent("agy").last_activity("x") is None
