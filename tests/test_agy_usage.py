from __future__ import annotations

import asyncio
import json

import pytest

from src.agents.agy import usage as agy_usage
from pathlib import Path

from src.agents.agy.usage import (
    UsageBucket,
    fetch_usage,
    format_reset_countdown,
    parse_usage_json,
    quota_from_buckets,
    quota_from_cache_file,
)

_SAMPLE = {
    "status": "SUCCESS",
    "command": {
        "name": "usage",
        "data": {
            "groups": [
                {
                    "name": "Gemini Models",
                    "description": "Models within this group: Gemini 4 Hydrogen",
                    "buckets": [
                        {"id": "gemini-weekly", "name": "Weekly Limit Remaining", "window": "weekly",
                         "remaining_fraction": 0.55, "reset_time": "2026-12-08T12:55:30Z"},
                        {"id": "gemini-5h", "name": "Five Hour Limit Remaining", "window": "5h",
                         "remaining_fraction": 0, "reset_time": "2026-12-05T12:52:13Z"},
                    ],
                }
            ]
        },
    },
}


@pytest.fixture(autouse=True)
def _clear_cache():
    agy_usage.clear_cache()
    yield
    agy_usage.clear_cache()


def test_parse_usage_json_sample() -> None:
    buckets = parse_usage_json(json.dumps(_SAMPLE))
    assert [b.id for b in buckets] == ["gemini-weekly", "gemini-5h"]
    assert buckets[0].remaining_fraction == pytest.approx(0.55)
    assert buckets[1].remaining_fraction == 0.0
    assert buckets[0].group == "Gemini Models"
    assert "Hydrogen" in buckets[0].group_description


@pytest.mark.parametrize(
    "raw",
    ["not json", "[]", "null", json.dumps({"command": None}), json.dumps({"command": {"data": {"groups": "x"}}})],
)
def test_parse_usage_json_malformed(raw: str) -> None:
    assert parse_usage_json(raw) == []


def test_parse_usage_json_bad_fraction_types() -> None:
    data = json.loads(json.dumps(_SAMPLE))
    data["command"]["data"]["groups"][0]["buckets"][0]["remaining_fraction"] = None
    data["command"]["data"]["groups"][0]["buckets"][1]["remaining_fraction"] = True
    buckets = parse_usage_json(data)
    assert buckets[0].remaining_fraction is None
    assert buckets[1].remaining_fraction is None


async def test_fetch_usage_caches_and_dedupes(monkeypatch) -> None:
    calls: list[str] = []

    async def fake_run(agy_path: str, timeout: float):
        calls.append(agy_path)
        await asyncio.sleep(0.01)
        return [UsageBucket("g", "", "id", "n", "5h", 0.5, "")]

    monkeypatch.setattr(agy_usage, "_run_usage", fake_run)
    results = await asyncio.gather(*(fetch_usage("agyA") for _ in range(5)))
    assert all(r == results[0] for r in results)
    assert calls == ["agyA"]

    await fetch_usage("agyA")
    assert calls == ["agyA"]  # still cached

    await fetch_usage("agyB")
    assert calls == ["agyA", "agyB"]  # keyed per agy_path

    await fetch_usage("agyA", force_refresh=True)
    assert calls == ["agyA", "agyB", "agyA"]


async def test_fetch_usage_caches_failure(monkeypatch) -> None:
    calls = 0

    async def fake_run(agy_path: str, timeout: float):
        nonlocal calls
        calls += 1
        return None

    monkeypatch.setattr(agy_usage, "_run_usage", fake_run)
    assert await fetch_usage("agy") is None
    assert await fetch_usage("agy") is None
    assert calls == 1


async def test_fetch_usage_missing_binary_returns_none() -> None:
    assert await fetch_usage("definitely-not-a-real-agy-binary-xyz") is None


class _HangingProc:
    returncode = None

    def __init__(self) -> None:
        self.killed = False
        self._done = asyncio.Event()

    async def communicate(self):
        await self._done.wait()
        return b"", b""

    def kill(self) -> None:
        self.killed = True
        self._done.set()

    async def wait(self) -> int:
        await self._done.wait()
        return -9


async def test_run_usage_kills_child_on_cancel(monkeypatch) -> None:
    proc = _HangingProc()

    async def fake_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(agy_usage.asyncio, "create_subprocess_exec", fake_exec)
    task = asyncio.create_task(agy_usage._run_usage("agy", timeout=30.0))
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=5.0)
    assert proc.killed


async def test_run_usage_kills_child_on_timeout(monkeypatch) -> None:
    proc = _HangingProc()

    async def fake_exec(*args, **kwargs):
        return proc

    monkeypatch.setattr(agy_usage.asyncio, "create_subprocess_exec", fake_exec)
    assert await agy_usage._run_usage("agy", timeout=0.05) is None
    assert proc.killed


# ── Quota text (relocated from test_turn.py) ─────────────────────────────────

def test_format_reset_countdown() -> None:
    assert format_reset_countdown("", "4h 33m") == "4h33m"
    assert format_reset_countdown("", "50m") == "50m"
    assert format_reset_countdown("", "") == ""


def test_format_reset_countdown_naive_iso() -> None:
    from datetime import datetime, timedelta, timezone

    naive = (datetime.now(timezone.utc) + timedelta(minutes=30)).replace(tzinfo=None)
    assert format_reset_countdown(naive.isoformat()) in ("30m", "31m")


def test_quota_from_cache_file_tolerates_null_entries(tmp_path: Path) -> None:
    # Merged with the cache-file assertions of the old test_turn.py::test_format_usage_footer.
    assert quota_from_cache_file(tmp_path / "missing.json", "gemini-3.7-flash-high") == ""
    cache_file = tmp_path / "quota.json"
    cache_file.write_text(
        '{"models": {"gemini37flashhigh": {"remaining_percentage": 86.0, "refreshes_in": "4h 33m"}}}',
        encoding="utf-8",
    )
    assert quota_from_cache_file(cache_file, "gemini-3.7-flash-high") == "14% used (Reset in 4h33m)"
    # BUG-TURN-06: a Claude model must not borrow a Gemini entry's quota.
    assert quota_from_cache_file(cache_file, "claude-sonnet-4-6") == ""
    cache_file.write_text(
        '{"models": {"gemini37flashhigh": {"remaining_percentage": 86.0},'
        ' "claudesonnet46": {"remaining_percentage": 40.0, "refreshes_in": "1h"}}}',
        encoding="utf-8",
    )
    assert quota_from_cache_file(cache_file, "claude-sonnet-4-6") == "60% used (Reset in 1h)"

    cache_file.write_text(
        '{"models": {"gemini4hydrogen": {"remaining_percentage": null},'
        ' "gemini38flash": "garbage", "gemini4neon": {"remaining_percentage": 75}}}',
        encoding="utf-8",
    )
    assert quota_from_cache_file(cache_file, "gemini-4-hydrogen") == "25% used"
    # Unset model follows agy's Gemini default instead of any stale entry.
    assert quota_from_cache_file(cache_file, "") == "25% used"


def test_quota_from_buckets() -> None:
    from datetime import datetime, timedelta, timezone

    reset = (datetime.now(timezone.utc) + timedelta(hours=2, minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    buckets = [
        UsageBucket("Gemini Models", "Models within this group: Gemini 4 Hydrogen",
                    "gemini-weekly", "Weekly Limit Remaining", "weekly", 0.9, ""),
        UsageBucket("Gemini Models", "Models within this group: Gemini 4 Hydrogen",
                    "gemini-5h", "5h Limit Remaining", "5h", 0.3, reset),
        UsageBucket("Claude Models", "", "claude-5h", "5h", "5h", None, ""),
    ]
    # The most constraining bucket wins.
    assert quota_from_buckets(buckets, "gemini-4-hydrogen") == "70% used (Reset in 2h1m)"
    # Claude bucket has no remaining_fraction, so no quota is shown.
    assert quota_from_buckets(buckets, "claude-opus-5-5-high") == ""
