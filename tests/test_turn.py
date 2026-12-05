"""Tests for src.turn — agy turn execution."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from src.agy_runner import AgyResult
from src.config import AgyConfig, Config, TelegramConfig
from src.state import ChatState
from src.turn import (
    _format_reset_countdown,
    _format_tokens,
    execute_agy,
    format_usage_footer,
    get_context_window_size,
)


@dataclass(frozen=True)
class _FakeMsg:
    chat_id: int = 42
    text: str = "hello"
    message_thread_id: int | None = None


class _FakeTG:
    def __init__(self) -> None:
        self.actions: list[tuple[int, str]] = []

    async def send_chat_action(self, chat_id: int, action: str = "typing", **kwargs: Any) -> None:
        self.actions.append((chat_id, action))
        
    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> int | None:
        return 1
        
    async def edit_message_text(self, chat_id: int, message_id: int, text: str, **kwargs: Any) -> None:
        pass
        
    async def delete_message(self, chat_id: int, message_id: int) -> None:
        pass


async def test_execute_agy_returns_reply_and_records_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    async def fake_run_agy(prompt: str, **kwargs: Any) -> AgyResult:
        calls.append({"prompt": prompt, **kwargs})
        await asyncio.sleep(0.01)
        return AgyResult(text="reply text", exit_code=0, stderr="")

    monkeypatch.setattr("src.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "hello", _FakeMsg(text="hello"), cs, cfg, "/usr/bin/agy")

    assert code == 0
    assert text == "reply text"
    assert tg.actions
    assert calls[0]["prompt"].endswith("hello")
    assert "Skills are OFF for this turn" in calls[0]["prompt"]
    assert calls[0]["chat_dir"] == "/tmp/chat"


async def test_execute_agy_returns_timeout_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_run_agy(**_: Any) -> AgyResult:
        return AgyResult(text="", exit_code=124, stderr="timeout")

    monkeypatch.setattr("src.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "", _FakeMsg(), cs, cfg, "/usr/bin/agy")
    assert code == 124
    assert text == ""


async def test_execute_agy_retries_on_servers_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def fake_run_agy(**_: Any) -> AgyResult:
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            return AgyResult(text="", exit_code=1, stderr="The model API is currently overloaded and servers are busy")
        return AgyResult(text="recovered reply", exit_code=0, stderr="")

    monkeypatch.setattr("src.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "test", _FakeMsg(), cs, cfg, "/usr/bin/agy")
    assert code == 0
    assert text == "recovered reply"
    assert attempts == 4


async def test_execute_agy_does_not_retry_on_quota_error(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def fake_run_agy(**_: Any) -> AgyResult:
        nonlocal attempts
        attempts += 1
        return AgyResult(text="", exit_code=1, stderr="Resource has been exhausted: quota exceeded")

    monkeypatch.setattr("src.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "test", _FakeMsg(), cs, cfg, "/usr/bin/agy")
    assert code == 1
    assert attempts == 1  # No retries on quota exceeded


async def test_execute_agy_gives_up_after_max_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def fake_run_agy(**_: Any) -> AgyResult:
        nonlocal attempts
        attempts += 1
        return AgyResult(text="", exit_code=1, stderr="server is busy")

    monkeypatch.setattr("src.turn.run_agy", fake_run_agy)
    monkeypatch.setattr("src.turn._RETRY_DELAY_S", 0.001)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "test", _FakeMsg(), cs, cfg, "/usr/bin/agy")
    assert code == 1
    assert attempts == 11  # 1 initial + 10 retries = 11 total attempts


def test_format_tokens() -> None:
    assert _format_tokens(0) == "0"
    assert _format_tokens(500) == "500"
    assert _format_tokens(1000) == "1k"
    assert _format_tokens(1500) == "1.5k"
    assert _format_tokens(129900) == "129.9k"
    assert _format_tokens(1000000) == "1M"
    assert _format_tokens(1048576) == "1M"
    assert _format_tokens(1500000) == "1.5M"
    assert _format_tokens(200000) == "200k"


def test_format_reset_countdown() -> None:
    assert _format_reset_countdown("", "4h 33m") == "4h33m"
    assert _format_reset_countdown("", "50m") == "50m"
    assert _format_reset_countdown("", "") == ""


def test_get_context_window_size() -> None:
    assert get_context_window_size("gemini-3.7-flash-high") == 1_048_576
    assert get_context_window_size("Claude Sonnet 4.6 (Thinking)") == 200_000
    assert get_context_window_size("gpt-oss-120b-medium") == 128_000
    assert get_context_window_size("") == 1_048_576


def test_format_usage_footer(tmp_path: Path) -> None:
    # Empty usage
    assert format_usage_footer(None) == ""
    assert format_usage_footer({}) == ""

    # Single round trip: billed total equals per-call context.
    usage = {"input_tokens": 129900, "output_tokens": 1500, "total_tokens": 131400}
    footer_no_cache = format_usage_footer(usage, "gemini-3.7-flash-high", quota_cache_path=tmp_path / "missing.json")
    assert footer_no_cache == "📊 `Billed: 129.9k • Ctx: ~129.9k/1M`"

    # Usage with cache
    cache_file = tmp_path / "quota.json"
    cache_file.write_text(
        '{"models": {"gemini37flashhigh": {"remaining_percentage": 86.0, "refreshes_in": "4h 33m"}}}',
        encoding="utf-8",
    )
    footer = format_usage_footer(usage, "gemini-3.7-flash-high", quota_cache_path=cache_file)
    assert footer == "📊 `Billed: 129.9k • Ctx: ~129.9k/1M` • `14% used (Reset in 4h33m)`"

    # Usage with Claude model
    footer_claude = format_usage_footer(usage, "claude-sonnet-4-6", quota_cache_path=cache_file)
    assert footer_claude == "📊 `Billed: 129.9k • Ctx: ~129.9k/200k` • `14% used (Reset in 4h33m)`"


def test_format_usage_footer_multi_call_divides_context(tmp_path: Path) -> None:
    """Billed input is cumulative across round trips; context is per-call."""
    usage = {"input_tokens": 42000, "cache_read_tokens": 10000, "output_tokens": 500}
    footer = format_usage_footer(
        usage, "gemini-3.7-flash-high",
        quota_cache_path=tmp_path / "missing.json", llm_calls=2,
    )
    # 42k + 10k cached = 52k billed over 2 calls -> ~26k real context.
    assert footer == "📊 `Billed: 52k • Ctx: ~26k/1M × 2`"


def test_format_usage_footer_counts_cached_input(tmp_path: Path) -> None:
    usage = {"input_tokens": 20000, "cache_read_tokens": 16000}
    footer = format_usage_footer(
        usage, "gemini-3.7-flash-high", quota_cache_path=tmp_path / "missing.json"
    )
    assert "Billed: 36k" in footer


async def test_execute_agy_appends_usage_footer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cache_file = tmp_path / "quota.json"
    cache_file.write_text(
        '{"models": {"gemini37flashhigh": {"remaining_percentage": 86.0, "refreshes_in": "4h 33m"}}}',
        encoding="utf-8",
    )

    async def fake_run_agy(prompt: str, **kwargs: Any) -> AgyResult:
        return AgyResult(
            text="Here is your answer.",
            exit_code=0,
            stderr="",
            usage={"input_tokens": 129900, "output_tokens": 100, "total_tokens": 130000},
        )

    monkeypatch.setattr("src.turn.run_agy", fake_run_agy)

    # Monkeypatch home directory or default quota cache path
    import src.turn
    original_format_usage_footer = src.turn.format_usage_footer
    monkeypatch.setattr(
        "src.turn.format_usage_footer",
        lambda usage, model_name, **kw: original_format_usage_footer(
            usage, model_name, quota_cache_path=cache_file, **kw
        ),
    )

    tg = _FakeTG()
    cs = ChatState(chat_dir=str(tmp_path), model="gemini-3.7-flash-high")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "hello", _FakeMsg(text="hello"), cs, cfg, "/usr/bin/agy")

    assert code == 0
    assert text == "Here is your answer.\n\n📊 `Billed: 129.9k • Ctx: ~129.9k/1M` • `14% used (Reset in 4h33m)`"


def test_okf_export_and_extract_preserves_directed_relations(tmp_path: Path) -> None:
    import json
    from src.okf_exporter import export_to_okf_bundle, extract_okf_bundle_to_graph

    graph_data = {
        "directed": True,
        "multigraph": False,
        "graph": {},
        "nodes": [
            {"id": "node_a", "label": "NodeA", "file_type": "code", "source_file": "a.py", "source_location": "L1", "community": 0, "community_name": "Core"},
            {"id": "node_b", "label": "NodeB", "file_type": "code", "source_file": "b.py", "source_location": "L10", "community": 0, "community_name": "Core"},
        ],
        "links": [
            {"source": "node_a", "target": "node_b", "relation": "calls", "confidence": "EXTRACTED", "weight": 1.0}
        ]
    }

    graph_json_path = tmp_path / "graph.json"
    graph_json_path.write_text(json.dumps(graph_data), encoding="utf-8")

    bundle_dir = tmp_path / "okf_bundle"
    export_to_okf_bundle(graph_json_path, bundle_dir)

    reconstructed_json = tmp_path / "reconstructed_graph.json"
    extract_okf_bundle_to_graph(bundle_dir, reconstructed_json)

    reconstructed_data = json.loads(reconstructed_json.read_text(encoding="utf-8"))
    
    # Check that extracted links have only 1 directed link from node_a -> node_b
    extracted_links = reconstructed_data.get("links", [])
    assert len(extracted_links) == 1
    link = extracted_links[0]
    assert link["source"] == "node_a"
    assert link["target"] == "node_b"
    assert link["relation"] == "calls"


def test_is_retryable_failure() -> None:
    from src.turn import _is_retryable_failure

    # Exit code 0 is never retryable, even with empty response
    assert _is_retryable_failure(AgyResult(text="", exit_code=0, stderr="")) is False
    assert _is_retryable_failure(AgyResult(text="hello", exit_code=0, stderr="")) is False

    # Stop / timeout / quota errors are not retryable
    assert _is_retryable_failure(AgyResult(text="", exit_code=130, stderr="")) is False
    assert _is_retryable_failure(AgyResult(text="", exit_code=124, stderr="")) is False
    assert _is_retryable_failure(AgyResult(text="", exit_code=1, stderr="quota exceeded")) is False

    # Other non-zero exit codes are retryable
    assert _is_retryable_failure(AgyResult(text="", exit_code=1, stderr="server busy")) is True
    assert _is_retryable_failure(AgyResult(text="", exit_code=2, stderr="temporary network glitch")) is True


async def test_execute_agy_does_not_retry_on_empty_text_exit_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def fake_run_agy(**_: Any) -> AgyResult:
        nonlocal attempts
        attempts += 1
        return AgyResult(text="", exit_code=0, stderr="")

    monkeypatch.setattr("src.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "silent command", _FakeMsg(), cs, cfg, "/usr/bin/agy")
    assert code == 0
    assert text == ""
    assert attempts == 1  # Exactly 1 attempt, no 10 prompt retries!


async def test_concurrent_turns_active_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.turn import ACTIVE_STOPS, stop_chat

    started_events = [asyncio.Event(), asyncio.Event()]

    async def fake_run_agy(prompt: str, stop_event: asyncio.Event | None = None, **kwargs: Any) -> AgyResult:
        idx = int(prompt)
        started_events[idx].set()
        if stop_event:
            await stop_event.wait()
            return AgyResult(text="stopped", exit_code=130, stderr="[stopped by user]")
        return AgyResult(text="done", exit_code=0, stderr="")

    monkeypatch.setattr("src.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())

    chat_id = 999
    task0 = asyncio.create_task(execute_agy(tg, chat_id, "0", _FakeMsg(), cs, cfg, "/usr/bin/agy"))
    task1 = asyncio.create_task(execute_agy(tg, chat_id, "1", _FakeMsg(), cs, cfg, "/usr/bin/agy"))

    await asyncio.gather(started_events[0].wait(), started_events[1].wait())

    assert chat_id in ACTIVE_STOPS
    assert len(ACTIVE_STOPS[chat_id]) == 2

    # Stop all turns for this chat
    stopped = stop_chat(chat_id)
    assert stopped is True

    res0, code0 = await task0
    res1, code1 = await task1

    assert code0 == 130
    assert code1 == 130
    assert chat_id not in ACTIVE_STOPS



