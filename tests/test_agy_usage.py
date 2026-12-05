from __future__ import annotations

import asyncio
import json

import pytest

from src.agents.agy import usage as agy_usage
from src.agents.agy.usage import UsageBucket, fetch_usage, parse_usage_json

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
