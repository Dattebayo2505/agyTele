"""Tests for src.core.turn — agy turn execution."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from src.agents.base import TurnResult
from src.agents.agy.usage import UsageBucket
from src.core.config import AgyConfig, Config, TelegramConfig
from src.core.state import ChatState
from src.core.turn import (
    _format_reset_countdown,
    _format_tokens,
    execute_agy,
    format_usage_footer,
    get_context_window_size,
)


@pytest.fixture(autouse=True)
def _no_real_agy_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    """execute_agy fetches `agy usage --json` for the footer; never spawn real agy."""
    async def fake_fetch_usage(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr("src.agents.agy.usage.fetch_usage", fake_fetch_usage)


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

    async def fake_run_agy(prompt: str, **kwargs: Any) -> TurnResult:
        calls.append({"prompt": prompt, **kwargs})
        await asyncio.sleep(0.01)
        return TurnResult(text="reply text", exit_code=0, stderr="")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)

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
    async def fake_run_agy(**_: Any) -> TurnResult:
        return TurnResult(text="", exit_code=124, stderr="timeout")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "", _FakeMsg(), cs, cfg, "/usr/bin/agy")
    assert code == 124
    assert text == ""


async def test_execute_agy_retries_on_servers_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def fake_run_agy(**_: Any) -> TurnResult:
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            return TurnResult(text="", exit_code=1, stderr="The model API is currently overloaded and servers are busy")
        return TurnResult(text="recovered reply", exit_code=0, stderr="")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "test", _FakeMsg(), cs, cfg, "/usr/bin/agy")
    assert code == 0
    assert text == "recovered reply"
    assert attempts == 4


async def test_execute_agy_does_not_retry_on_quota_error(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def fake_run_agy(**_: Any) -> TurnResult:
        nonlocal attempts
        attempts += 1
        return TurnResult(text="", exit_code=1, stderr="Resource has been exhausted: quota exceeded")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "test", _FakeMsg(), cs, cfg, "/usr/bin/agy")
    assert code == 1
    assert attempts == 1  # No retries on quota exceeded


async def test_execute_agy_gives_up_after_max_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def fake_run_agy(**_: Any) -> TurnResult:
        nonlocal attempts
        attempts += 1
        return TurnResult(text="", exit_code=1, stderr="server is busy")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    monkeypatch.setattr("src.core.turn._RETRY_DELAY_S", 0.001)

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

    # BUG-TURN-06: raw counters instead of a derived "context" estimate.
    usage = {"input_tokens": 129900, "output_tokens": 1500, "total_tokens": 131400}
    footer_no_cache = format_usage_footer(usage, "gemini-3.7-flash-high", quota_cache_path=tmp_path / "missing.json")
    assert footer_no_cache == "📊 `In: 129.9k • Out: 1.5k`"

    # Usage with cache
    cache_file = tmp_path / "quota.json"
    cache_file.write_text(
        '{"models": {"gemini37flashhigh": {"remaining_percentage": 86.0, "refreshes_in": "4h 33m"}}}',
        encoding="utf-8",
    )
    footer = format_usage_footer(usage, "gemini-3.7-flash-high", quota_cache_path=cache_file)
    assert footer == "📊 `In: 129.9k • Out: 1.5k` • `14% used (Reset in 4h33m)`"

    # BUG-TURN-06: a Claude model must not borrow a Gemini entry's quota.
    footer_claude = format_usage_footer(usage, "claude-sonnet-4-6", quota_cache_path=cache_file)
    assert footer_claude == "📊 `In: 129.9k • Out: 1.5k`"
    cache_file.write_text(
        '{"models": {"gemini37flashhigh": {"remaining_percentage": 86.0},'
        ' "claudesonnet46": {"remaining_percentage": 40.0, "refreshes_in": "1h"}}}',
        encoding="utf-8",
    )
    footer_claude = format_usage_footer(usage, "claude-sonnet-4-6", quota_cache_path=cache_file)
    assert footer_claude == "📊 `In: 129.9k • Out: 1.5k` • `60% used (Reset in 1h)`"


def test_format_usage_footer_breaks_out_token_kinds(tmp_path: Path) -> None:
    """Input is cumulative across round trips, so it is never divided per call."""
    usage = {
        "input_tokens": 42000, "cache_read_tokens": 10000,
        "output_tokens": 500, "thinking_tokens": 300,
    }
    footer = format_usage_footer(
        usage, "gemini-3.7-flash-high",
        quota_cache_path=tmp_path / "missing.json", llm_calls=2,
    )
    assert footer == "📊 `In: 42k • Cache: 10k • Out: 500 • Think: 300 • Calls: 2`"


def test_format_usage_footer_counts_cached_input(tmp_path: Path) -> None:
    usage = {"input_tokens": 20000, "cache_read_tokens": 16000}
    footer = format_usage_footer(
        usage, "gemini-3.7-flash-high", quota_cache_path=tmp_path / "missing.json"
    )
    assert "In: 20k" in footer
    assert "Cache: 16k" in footer


def test_format_usage_footer_total_only(tmp_path: Path) -> None:
    footer = format_usage_footer(
        {"total_tokens": 5000}, "", quota_cache_path=tmp_path / "missing.json"
    )
    assert footer == "📊 `Total: 5k`"


def test_format_usage_footer_tolerates_null_quota_entries(tmp_path: Path) -> None:
    cache_file = tmp_path / "quota.json"
    cache_file.write_text(
        '{"models": {"gemini4hydrogen": {"remaining_percentage": null},'
        ' "gemini38flash": "garbage", "gemini4neon": {"remaining_percentage": 75}}}',
        encoding="utf-8",
    )
    usage = {"input_tokens": 1000, "output_tokens": 10}
    footer = format_usage_footer(usage, "gemini-4-hydrogen", quota_cache_path=cache_file)
    assert footer == "📊 `In: 1k • Out: 10` • `25% used`"
    # Unset model follows agy's Gemini default instead of any stale entry.
    footer = format_usage_footer(usage, "", quota_cache_path=cache_file)
    assert footer == "📊 `In: 1k • Out: 10` • `25% used`"


def test_format_usage_footer_uses_agy_usage_buckets(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone

    reset = (datetime.now(timezone.utc) + timedelta(hours=2, minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    buckets = [
        UsageBucket("Gemini Models", "Models within this group: Gemini 4 Hydrogen",
                    "gemini-weekly", "Weekly Limit Remaining", "weekly", 0.9, ""),
        UsageBucket("Gemini Models", "Models within this group: Gemini 4 Hydrogen",
                    "gemini-5h", "5h Limit Remaining", "5h", 0.3, reset),
        UsageBucket("Claude Models", "", "claude-5h", "5h", "5h", None, ""),
    ]
    cache_file = tmp_path / "quota.json"
    cache_file.write_text('{"models": {"gemini4hydrogen": {"remaining_percentage": 1}}}', encoding="utf-8")
    usage = {"input_tokens": 1000, "output_tokens": 10}
    footer = format_usage_footer(
        usage, "gemini-4-hydrogen", quota_cache_path=cache_file, usage_buckets=buckets
    )
    # The most constraining bucket wins and the legacy cache file is ignored.
    assert footer == "📊 `In: 1k • Out: 10` • `70% used (Reset in 2h1m)`"
    # Claude bucket has no remaining_fraction, so no quota is shown.
    footer = format_usage_footer(usage, "claude-opus-5-5-high", usage_buckets=buckets)
    assert footer == "📊 `In: 1k • Out: 10`"


def test_format_reset_countdown_naive_iso() -> None:
    from datetime import datetime, timedelta, timezone

    naive = (datetime.now(timezone.utc) + timedelta(minutes=30)).replace(tzinfo=None)
    assert _format_reset_countdown(naive.isoformat()) in ("30m", "31m")


async def test_execute_agy_footer_uses_fetched_usage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def fake_run_agy(prompt: str, **kwargs: Any) -> TurnResult:
        return TurnResult(text="ok", exit_code=0, stderr="", usage={"input_tokens": 100, "output_tokens": 1})

    async def fake_run_usage(agy_path: str, timeout: float) -> list[UsageBucket]:
        return [UsageBucket("Gemini Models", "", "gemini-5h", "5h", "5h", 0.5, "")]

    import src.agents.agy.usage as agy_usage

    monkeypatch.undo()  # drop the autouse fetch_usage stub; stub the subprocess layer instead
    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    monkeypatch.setattr(agy_usage, "_run_usage", fake_run_usage)
    agy_usage.clear_cache()
    try:
        tg = _FakeTG()
        cs = ChatState(chat_dir=str(tmp_path))
        cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
        text, code = await execute_agy(tg, 42, "hello", _FakeMsg(), cs, cfg, "agy")
    finally:
        agy_usage.clear_cache()
    assert code == 0
    assert text == "ok\n\n📊 `In: 100 • Out: 1` • `50% used`"


async def test_execute_agy_slow_usage_fetch_never_blocks_reply(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    async def fake_run_agy(prompt: str, **kwargs: Any) -> TurnResult:
        return TurnResult(text="ok", exit_code=0, stderr="", usage={"input_tokens": 100, "output_tokens": 1})

    release = asyncio.Event()

    async def slow_fetch(*_: Any, **__: Any) -> None:
        await release.wait()
        return None

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    monkeypatch.setattr("src.agents.agy.usage.fetch_usage", slow_fetch)
    monkeypatch.setattr("src.core.turn._USAGE_FETCH_TIMEOUT_S", 0.05)
    cs = ChatState(chat_dir=str(tmp_path))
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await asyncio.wait_for(
        execute_agy(_FakeTG(), 42, "hello", _FakeMsg(), cs, cfg, "agy"), timeout=5.0
    )
    release.set()
    await asyncio.sleep(0)
    assert code == 0
    assert text.startswith("ok\n\n📊 `In: 100 • Out: 1`")


async def test_execute_agy_appends_usage_footer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cache_file = tmp_path / "quota.json"
    cache_file.write_text(
        '{"models": {"gemini37flashhigh": {"remaining_percentage": 86.0, "refreshes_in": "4h 33m"}}}',
        encoding="utf-8",
    )

    async def fake_run_agy(prompt: str, **kwargs: Any) -> TurnResult:
        return TurnResult(
            text="Here is your answer.",
            exit_code=0,
            stderr="",
            usage={"input_tokens": 129900, "output_tokens": 100, "total_tokens": 130000},
        )

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)

    # Monkeypatch home directory or default quota cache path
    import src.core.turn
    original_format_usage_footer = src.core.turn.format_usage_footer
    monkeypatch.setattr(
        "src.core.turn.format_usage_footer",
        lambda usage, model_name, **kw: original_format_usage_footer(
            usage, model_name, quota_cache_path=cache_file, **kw
        ),
    )

    tg = _FakeTG()
    cs = ChatState(chat_dir=str(tmp_path), model="gemini-3.7-flash-high")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "hello", _FakeMsg(text="hello"), cs, cfg, "/usr/bin/agy")

    assert code == 0
    assert text == "Here is your answer.\n\n📊 `In: 129.9k • Out: 100` • `14% used (Reset in 4h33m)`"


def test_okf_export_and_extract_preserves_directed_relations(tmp_path: Path) -> None:
    import json
    from src.core.okf_exporter import export_to_okf_bundle, extract_okf_bundle_to_graph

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
    from src.core.turn import _is_retryable_failure

    # Exit code 0 is never retryable, even with empty response
    assert _is_retryable_failure(TurnResult(text="", exit_code=0, stderr="")) is False
    assert _is_retryable_failure(TurnResult(text="hello", exit_code=0, stderr="")) is False

    # Stop / timeout / quota errors are not retryable
    assert _is_retryable_failure(TurnResult(text="", exit_code=130, stderr="")) is False
    assert _is_retryable_failure(TurnResult(text="", exit_code=124, stderr="")) is False
    assert _is_retryable_failure(TurnResult(text="", exit_code=1, stderr="quota exceeded")) is False

    # Other non-zero exit codes are retryable
    assert _is_retryable_failure(TurnResult(text="", exit_code=1, stderr="server busy")) is True
    # BUG-TURN-02: exit 2 is an agy usage/flag error (e.g. unitless duration); retrying can't help.
    assert _is_retryable_failure(TurnResult(text="", exit_code=2, stderr="temporary network glitch")) is False
    assert _is_retryable_failure(TurnResult(text="", exit_code=1, stderr="server busy")) is True


async def test_execute_agy_does_not_retry_on_empty_text_exit_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def fake_run_agy(**_: Any) -> TurnResult:
        nonlocal attempts
        attempts += 1
        return TurnResult(text="", exit_code=0, stderr="")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())
    text, code = await execute_agy(tg, 42, "silent command", _FakeMsg(), cs, cfg, "/usr/bin/agy")
    assert code == 0
    assert text == ""
    assert attempts == 1  # Exactly 1 attempt, no 10 prompt retries!


async def test_concurrent_turns_active_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.turn import ACTIVE_STOPS, stop_chat

    started_events = [asyncio.Event(), asyncio.Event()]

    async def fake_run_agy(prompt: str, stop_event: asyncio.Event | None = None, **kwargs: Any) -> TurnResult:
        # The skills-off directive is prefixed to the prompt; the turn index is the last line.
        idx = int(prompt.splitlines()[-1])
        started_events[idx].set()
        if stop_event:
            await stop_event.wait()
            return TurnResult(text="stopped", exit_code=130, stderr="[stopped by user]")
        return TurnResult(text="done", exit_code=0, stderr="")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)

    tg = _FakeTG()
    cs = ChatState(chat_dir="/tmp/chat")
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())

    chat_id = 999
    task0 = asyncio.create_task(execute_agy(tg, chat_id, "0", _FakeMsg(), cs, cfg, "/usr/bin/agy"))
    task1 = asyncio.create_task(execute_agy(tg, chat_id, "1", _FakeMsg(), cs, cfg, "/usr/bin/agy"))

    # Bounded waits so a regression fails fast instead of hanging the suite.
    await asyncio.wait_for(
        asyncio.gather(started_events[0].wait(), started_events[1].wait()), timeout=5.0
    )

    assert chat_id in ACTIVE_STOPS
    assert len(ACTIVE_STOPS[chat_id]) == 2

    # Stop all turns for this chat
    stopped = stop_chat(chat_id)
    assert stopped is True

    res0, code0 = await asyncio.wait_for(task0, timeout=5.0)
    res1, code1 = await asyncio.wait_for(task1, timeout=5.0)

    assert code0 == 130
    assert code1 == 130
    assert chat_id not in ACTIVE_STOPS





# --- BUG-TURN-01 / BUG-TURN-04: conversation & project bookkeeping -----------

_CID = "0f8c2a1e-1234-4abc-9def-0123456789ab"


def _cfg() -> Config:
    return Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig())


async def test_execute_agy_projects_snippet_excludes_skills_directive(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_run_agy(prompt: str, on_event: Any = None, **_: Any) -> TurnResult:
        assert "Skills are OFF" in prompt
        await on_event({"event": "init", "conversation_id": _CID})
        return TurnResult(text="done", exit_code=0, stderr="")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    cs = ChatState(chat_dir="/tmp/chat")
    await execute_agy(_FakeTG(), 42, "hello there", _FakeMsg(text="hello there"), cs, _cfg(), "agy")
    assert cs.conversation_id == _CID
    assert cs.projects == [{"id": _CID, "snippet": "hello there"}]


async def test_execute_agy_failed_first_turn_does_not_persist_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_run_agy(prompt: str, on_event: Any = None, **_: Any) -> TurnResult:
        await on_event({"event": "init", "conversation_id": _CID})
        return TurnResult(text="", exit_code=1, stderr="", error="quota exceeded")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    cs = ChatState(chat_dir="/tmp/chat")
    await execute_agy(_FakeTG(), 42, "hello", _FakeMsg(), cs, _cfg(), "agy")
    assert cs.conversation_id == ""
    assert cs.projects == []


async def test_execute_agy_ignores_flag_like_conversation_id(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_run_agy(prompt: str, on_event: Any = None, **_: Any) -> TurnResult:
        await on_event({"event": "init", "conversation_id": "--evil"})
        return TurnResult(text="done", exit_code=0, stderr="")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    cs = ChatState(chat_dir="/tmp/chat")
    await execute_agy(_FakeTG(), 42, "hello", _FakeMsg(), cs, _cfg(), "agy")
    assert cs.conversation_id == ""


async def test_execute_agy_surfaces_sanitized_error(monkeypatch: pytest.MonkeyPatch) -> None:
    token = "123456789:" + "A" * 35

    async def fake_run_agy(**_: Any) -> TurnResult:
        return TurnResult(
            text="", exit_code=1, stderr="noise",
            error=f"\x1b[31mHTTP 400 INVALID_ARGUMENT\x1b[0m: bad request {token}",
        )

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    text, code = await execute_agy(_FakeTG(), 42, "x", _FakeMsg(), ChatState(chat_dir="/tmp/c"), _cfg(), "agy")
    assert code == 1
    assert "HTTP 400 INVALID_ARGUMENT: bad request [redacted]" in text
    assert "\x1b" not in text and token not in text


async def test_execute_agy_surfaces_stderr_error_line(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_run_agy(**_: Any) -> TurnResult:
        return TurnResult(text="", exit_code=1, stderr="Fetching...\nError: model not available\nbye")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    monkeypatch.setattr("src.core.turn._RETRY_DELAY_S", 0.001)
    text, code = await execute_agy(_FakeTG(), 42, "x", _FakeMsg(), ChatState(chat_dir="/tmp/c"), _cfg(), "agy")
    assert code == 1
    assert text.endswith("Error: model not available")


async def test_execute_agy_print_timeout_exit_3_reports_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.strings import t

    attempts = 0

    async def fake_run_agy(**_: Any) -> TurnResult:
        nonlocal attempts
        attempts += 1
        return TurnResult(text="", exit_code=3, stderr="[agy] print timeout", finished_reason="print_timeout")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    text, code = await execute_agy(_FakeTG(), 42, "x", _FakeMsg(), ChatState(chat_dir="/tmp/c"), _cfg(), "agy")
    assert attempts == 1
    assert code == 3
    assert text == t("turn_timed_out")


# --- BUG-TURN-02: durations, retries & stale conversations --------------------

@pytest.mark.parametrize(
    ("stored", "flag", "outer"),
    [("", "15m", 930.0), ("100", "100s", 130.0), ("1h", "1h", 3630.0),
     ("0", "0s", None), ("bogus", "15m", 930.0)],
)
async def test_run_agy_receives_normalized_timeouts(
    monkeypatch: pytest.MonkeyPatch, stored: str, flag: str, outer: float | None
) -> None:
    seen: dict[str, Any] = {}

    async def fake_run_agy(**kwargs: Any) -> TurnResult:
        seen.update(kwargs)
        return TurnResult(text="ok", exit_code=0, stderr="")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    cs = ChatState(chat_dir="/tmp/c", print_timeout=stored)
    await execute_agy(_FakeTG(), 42, "x", _FakeMsg(), cs, _cfg(), "agy")
    assert seen["print_timeout"] == flag
    assert seen["timeout"] == outer


@pytest.mark.parametrize(
    "result",
    [
        TurnResult(text="", exit_code=2, stderr='time: missing unit in duration "100"'),
        TurnResult(text="", exit_code=3, stderr=""),
        TurnResult(text="", exit_code=1, stderr="", finished_reason="print_timeout"),
        TurnResult(text="", exit_code=1, stderr="You have exhausted your quota"),
        TurnResult(text="", exit_code=1, stderr="Your prepaid balance is insufficient"),
        TurnResult(text="", exit_code=1, stderr="5-hour usage limit reached"),
        TurnResult(text="", exit_code=1, stderr="", error='{"status": "INVALID_ARGUMENT"}'),
        TurnResult(text="", exit_code=1, stderr="Error: conversation abc not found"),
    ],
)
def test_permanent_failures_are_not_retryable(result: TurnResult) -> None:
    from src.core.turn import _is_retryable_failure

    assert _is_retryable_failure(result) is False


async def test_conversation_not_found_clears_session_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = 0

    async def fake_run_agy(**kwargs: Any) -> TurnResult:
        nonlocal attempts
        attempts += 1
        assert kwargs["conversation_id"] == _CID
        return TurnResult(text="", exit_code=1, stderr=f"Error: conversation {_CID} not found")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    cs = ChatState(chat_dir="/tmp/c", has_session=True, conversation_id=_CID)
    _, code = await execute_agy(_FakeTG(), 42, "x", _FakeMsg(), cs, _cfg(), "agy")
    assert attempts == 1
    assert code == 1
    assert cs.conversation_id == ""
    assert cs.has_session is False


# --- BUG-TURN-03: /stop during retry backoff -----------------------------------

async def test_stop_during_retry_delay_returns_130(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.turn import stop_chat

    attempts = 0
    in_backoff = asyncio.Event()

    async def fake_run_agy(**_: Any) -> TurnResult:
        nonlocal attempts
        attempts += 1
        if attempts == 4:  # first delayed retry window follows the 3 instant ones
            in_backoff.set()
        return TurnResult(text="", exit_code=1, stderr="server busy")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    monkeypatch.setattr("src.core.turn._RETRY_DELAY_S", 10.0)
    task = asyncio.create_task(
        execute_agy(_FakeTG(), 77, "x", _FakeMsg(), ChatState(chat_dir="/tmp/c"), _cfg(), "agy")
    )
    await asyncio.wait_for(in_backoff.wait(), timeout=5.0)
    await asyncio.sleep(0.01)
    assert stop_chat(77) is True
    text, code = await asyncio.wait_for(task, timeout=5.0)
    assert code == 130
    assert attempts == 4


# --- BUG-TURN-06: tolerant event handling ------------------------------------

def test_tool_status_extra_handles_null_and_windows_paths() -> None:
    from src.core.turn import _tool_status_extra

    assert _tool_status_extra("view_file", None) == ""
    assert _tool_status_extra("view_file", {"parameters": None}) == ""
    assert _tool_status_extra("run_command", {"parameters": {"CommandLine": None}}) == ""
    assert _tool_status_extra("view_file", {"parameters": {"TargetFile": "C:\\repo\\src\\main.py"}}) == " (main.py)"
    assert _tool_status_extra("list_dir", {"parameters": {"DirectoryPath": "/home/u/proj/"}}) == " (proj)"
    assert _tool_status_extra("x", {"parameters": {"Path": "a\\b\\c.txt"}}) == " (c.txt)"
    assert _tool_status_extra("run_command", {"parameters": {"CommandLine": "  ls -la\nrm x"}}) == ": ls -la"


async def test_execute_agy_handles_null_event_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    edits: list[str] = []

    class _TG(_FakeTG):
        async def edit_message_text(self, chat_id: int, message_id: int, text: str, **kwargs: Any) -> None:
            edits.append(text)

    async def fake_run_agy(on_event: Any = None, **_: Any) -> TurnResult:
        await on_event({"event": "step_update", "step_update": None})
        await on_event({"event": "result", "result": None})
        await on_event({"event": "step_update", "step_update": {
            "step_type": "tool", "state": "ACTIVE", "tool_name": None, "tool_info": None}})
        await on_event({"event": "step_update", "step_update": {
            "step_type": "tool", "state": "ACTIVE", "tool_name": "view_file",
            "tool_info": {"parameters": {"AbsolutePath": "D:\\work\\notes.md"}}}})
        return TurnResult(text="done", exit_code=0, stderr="")

    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    text, code = await execute_agy(_TG(), 42, "x", _FakeMsg(), ChatState(chat_dir="/tmp/c"), _cfg(), "agy")
    assert code == 0 and text == "done"
    assert any("unknown" in e for e in edits)


# --- Stale persisted model (agy retired the slug; account lists only Gemini 4) ------

_STALE_MODEL = "gemini-3.7-flash-high"


def _invalid_model_stderr(model: str) -> str:
    # Shape captured from real agy 1.5.25 when --model names an unknown slug.
    return (
        'error: invalid model selection (--model "%s" --effort ""): model %s is not recognized '
        "as a known model or custom model in settings\nAvailable models:\n  Gemini 4 Hydrogen (High)\n"
    ) % (model, model)


def _fake_agy_validating_models(calls: list[str], known: tuple[str, ...] = ("",)) -> Any:
    async def fake_run_agy(*, model: str = "", **_: Any) -> TurnResult:
        calls.append(model)
        if model not in known:
            return TurnResult(text="", exit_code=1, stderr=_invalid_model_stderr(model))
        return TurnResult(text="Hi!", exit_code=0, stderr="")
    return fake_run_agy


def test_invalid_model_error_is_not_retryable() -> None:
    from src.core.turn import _is_retryable_failure

    result = TurnResult(text="", exit_code=1, stderr=_invalid_model_stderr(_STALE_MODEL))
    assert _is_retryable_failure(result) is False


async def test_stale_persisted_chat_model_self_heals(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import json

    from src.core.state import load_state

    calls: list[str] = []
    monkeypatch.setattr("src.core.turn.run_agy", _fake_agy_validating_models(calls))
    chats_root = tmp_path / "chats"
    (chats_root / "42").mkdir(parents=True)
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps({"chats": {"42": {
        "chat_dir": str(chats_root / "42"), "has_session": True, "model": _STALE_MODEL,
    }}}))
    cs = load_state(state_path, chats_root).chats[42]

    text, code = await execute_agy(_FakeTG(), 42, "Hello", _FakeMsg(text="Hello"), cs, _cfg(), "agy")

    assert code == 0
    assert calls == [_STALE_MODEL, ""]  # no retry storm; one fallback run on the default
    assert cs.model == ""  # cleared so the fix persists with state.json
    assert "Hi!" in text and _STALE_MODEL in text  # user is told the override was dropped
    assert "invalid model selection" not in text


async def test_stale_config_model_falls_back_to_agy_default(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr("src.core.turn.run_agy", _fake_agy_validating_models(calls))
    cfg = Config(telegram=TelegramConfig(bot_token="t", allowed_user_ids=[42]), agy=AgyConfig(model=_STALE_MODEL))
    cs = ChatState(chat_dir="/tmp/c", model="gemini-3.5-flash")

    _, code = await execute_agy(_FakeTG(), 42, "x", _FakeMsg(), cs, cfg, "agy")

    assert code == 0
    assert calls == ["gemini-3.5-flash", _STALE_MODEL, ""]
    assert cs.model == ""
    assert cfg.agy.model == _STALE_MODEL  # operator config is never rewritten


async def test_invalid_model_with_no_fallback_fails_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr("src.core.turn.run_agy", _fake_agy_validating_models(calls, known=()))

    text, code = await execute_agy(_FakeTG(), 42, "x", _FakeMsg(), ChatState(chat_dir="/tmp/c"), _cfg(), "agy")

    assert code == 1
    assert calls == [""]
    assert "invalid model selection" in text


# --- Subagent steps (print-mode stream-json and the ACP translation of it) ----

_FIXTURES = Path(__file__).parent / "fixtures"


def _load_frames(name: str) -> list[dict]:
    lines = (_FIXTURES / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


async def _replay_turn(
    monkeypatch: pytest.MonkeyPatch, frames: list[dict]
) -> tuple[list[str], list[int]]:
    """Feed `frames` through execute_agy; return status texts and the footer's llm_calls."""
    statuses: list[str] = []
    calls_seen: list[int] = []

    async def record_update(self: Any, text: str) -> None:
        statuses.append(text)

    async def fake_run_agy(on_event: Any = None, **_: Any) -> TurnResult:
        for frame in frames:
            await on_event(frame)
        return TurnResult(text="done", exit_code=0, stderr="", usage={"input_tokens": 1})

    def fake_footer(usage: Any, model_name: str, *, llm_calls: int = 0, **_: Any) -> str:
        calls_seen.append(llm_calls)
        return ""

    monkeypatch.setattr("src.core.turn.StatusUpdater.update", record_update)
    monkeypatch.setattr("src.core.turn.run_agy", fake_run_agy)
    monkeypatch.setattr("src.core.turn.format_usage_footer", fake_footer)
    _, code = await execute_agy(_FakeTG(), 42, "x", _FakeMsg(), ChatState(chat_dir="/tmp/c"), _cfg(), "agy")
    assert code == 0
    return statuses, calls_seen


async def test_print_subagent_steps_show_roles_and_count_as_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    statuses, llm_calls = await _replay_turn(monkeypatch, _load_frames("print_subagents_parallel.jsonl"))
    sub = [s for s in statuses if s.startswith("🤖")]
    assert sub[0] == "🤖 Subagent: File Writer A (self)"
    # The second spawn joins the first: both children run until they report back.
    assert sub[1] == "🤖 Subagents (2): File Writer A (self), File Writer B (self)"
    assert llm_calls == [3]  # two DONE invoke_subagent steps + the final reply


async def test_print_subagent_step_lists_every_subagent_of_one_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    frames = [{"event": "step_update", "step_update": {
        "step_index": 2, "state": "ACTIVE", "step_type": "subagent", "tool_name": "invoke_subagent",
        "subagent_info": {"subagents": [
            {"type_name": "research", "role": "Scout", "initial_prompt": "look"},
            {"type_name": "self", "role": "", "initial_prompt": "write"},
        ]}}}]
    statuses, llm_calls = await _replay_turn(monkeypatch, frames)
    assert statuses[-1] == "🤖 Subagents (2): Scout (research), self"
    assert llm_calls == [1]  # an ACTIVE spawn alone is not a finished call


async def test_subagent_step_without_info_falls_back_to_tool_name(monkeypatch: pytest.MonkeyPatch) -> None:
    frames = [
        {"event": "step_update", "step_update": {
            "state": "ACTIVE", "step_type": "subagent", "tool_name": "invoke_subagent", "subagent_info": None}},
        {"event": "step_update", "step_update": {
            "state": "DONE", "step_type": "subagent", "tool_name": "invoke_subagent"}},
    ]
    statuses, llm_calls = await _replay_turn(monkeypatch, frames)
    assert statuses[-1] == "🤖 Subagent: invoke_subagent"
    assert llm_calls == [2]


async def test_legacy_subagent_tool_step_still_shows_subagent(monkeypatch: pytest.MonkeyPatch) -> None:
    frames = [
        {"event": "step_update", "step_update": {
            "state": "ACTIVE", "step_type": "tool", "tool_name": "browser_subagent", "subagent": True}},
        {"event": "step_update", "step_update": {
            "state": "DONE", "step_type": "tool", "tool_name": "browser_subagent", "subagent": True}},
    ]
    statuses, llm_calls = await _replay_turn(monkeypatch, frames)
    assert statuses[-1] == "🤖 Subagent: browser_subagent"
    assert llm_calls == [2]


async def test_subagent_child_step_shows_activity_without_counting(monkeypatch: pytest.MonkeyPatch) -> None:
    frames = [
        {"event": "step_update", "step_update": {
            "state": "ACTIVE", "step_type": "subagent_child", "tool_name": "ask_question"}},
        {"event": "step_update", "step_update": {"state": "ACTIVE", "step_type": "subagent_child"}},
        {"event": "step_update", "step_update": {"state": "DONE", "step_type": "subagent_child"}},
        {"event": "step_update", "step_update": {"state": "DONE", "step_type": "system_message"}},
    ]
    statuses, llm_calls = await _replay_turn(monkeypatch, frames)
    assert statuses[0] == "🤖 Subagent: ask_question"
    assert statuses[1] == "🤖 A subagent is working..."
    assert llm_calls == [1]


async def test_subagent_child_awaiting_user_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    frames = [
        {"event": "step_update", "step_update": {
            "state": "ACTIVE", "step_type": "subagent_child", "tool_name": "ask_question",
            "awaiting_user": True}},
    ]
    statuses, llm_calls = await _replay_turn(monkeypatch, frames)
    assert statuses[0] == "❓ A subagent is waiting for your answer"
    assert llm_calls == [1]
