"""Tests for dynamic model discovery in src.agents.agy.models."""
from __future__ import annotations

import subprocess
from typing import Any
from unittest.mock import MagicMock

import pytest

import src.agents.agy.models
from src.agents.agy.models import (
    DEFAULT_MODEL,
    FALLBACK_MODELS,
    clear_cache,
    get_available_models,
    get_available_models_async,
    parse_models_output,
)


@pytest.fixture(autouse=True)
def _clear_models_cache():
    clear_cache()
    yield
    clear_cache()


def test_parse_models_output_with_ansi_and_spinner() -> None:
    sample_output = """⠋ Fetching available models...⠙ Fetching available models...gemini-3.7-flash-high     Gemini 3.7 Flash (High)
gemini-3.7-flash-medium   Gemini 3.7 Flash (Medium)
claude-sonnet-4-6         Claude Sonnet 4.6 (Thinking)
invalid model with spaces
-invalid-dash             Invalid
gpt-oss-120b-medium       GPT-OSS 120B (Medium)
"""
    parsed = parse_models_output(sample_output)
    expected_ids = ["gemini-3.7-flash-high", "gemini-3.7-flash-medium", "claude-sonnet-4-6", "gpt-oss-120b-medium"]
    assert [p[0] for p in parsed] == expected_ids
    assert parsed[0] == ("gemini-3.7-flash-high", "Gemini 3.7 Flash (High)")
    assert parsed[2] == ("claude-sonnet-4-6", "Claude Sonnet 4.6 (Thinking)")


def test_get_available_models_subprocess_success(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_run = MagicMock()
    mock_run.return_value = subprocess.CompletedProcess(
        args=["agy", "models"],
        returncode=0,
        stdout="gemini-4.0-pro-high     Gemini 4.0 Pro (High)\nclaude-opus-5-0     Claude Opus 5.0\n",
        stderr="",
    )
    monkeypatch.setattr(subprocess, "run", mock_run)

    models = get_available_models(force_refresh=True)
    assert models == [
        ("gemini-4.0-pro-high", "Gemini 4.0 Pro (High)"),
        ("claude-opus-5-0", "Claude Opus 5.0"),
    ]


def test_get_available_models_fallback_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def mock_run_fail(*args: Any, **kwargs: Any) -> Any:
        raise OSError("agy binary not found")

    monkeypatch.setattr(subprocess, "run", mock_run_fail)
    clear_cache()

    models = get_available_models(force_refresh=True)
    assert models == FALLBACK_MODELS


@pytest.mark.asyncio
async def test_get_available_models_async_success(monkeypatch: pytest.MonkeyPatch) -> None:
    mock_run = MagicMock()
    mock_run.return_value = subprocess.CompletedProcess(
        args=["agy", "models"],
        returncode=0,
        stdout="async-model-1     Async Model 1\n",
        stderr="",
    )
    monkeypatch.setattr(subprocess, "run", mock_run)

    models = await get_available_models_async(force_refresh=True)
    assert models == [("async-model-1", "Async Model 1")]

    # Second call should use cache without subprocess
    mock_run.reset_mock()
    cached = await get_available_models_async(force_refresh=False)
    assert cached == [("async-model-1", "Async Model 1")]
    mock_run.assert_not_called()



def test_parse_models_output_live_agy_1_5_25_format() -> None:
    """agy 1.5.25 prints a spinner line, then tab-separated pre-suffixed slugs."""
    sample = (
        "Fetching available models...\n"
        "gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\n"
        "gemini-4-hydrogen-xhigh\tGemini 4 Hydrogen (XHigh)\n"
    )
    assert parse_models_output(sample) == [
        ("gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)"),
        ("gemini-4-hydrogen-xhigh", "Gemini 4 Hydrogen (XHigh)"),
    ]


def test_parse_models_output_ignores_header_lines() -> None:
    sample = (
        "Model                     Display Name\n"
        "ID\tName\n"
        "Models\n"
        "Available models:\n"
        "gemini-4-neon-high        Gemini 4 Neon (High)\n"
    )
    assert parse_models_output(sample) == [("gemini-4-neon-high", "Gemini 4 Neon (High)")]


def test_parse_models_output_bullets_and_single_space() -> None:
    sample = (
        "* gemini-4-carbon-high  Gemini 4 Carbon (High)\n"
        "* claude-opus-5-5-max Claude Opus 5.5 (Max)\n"
        "gemini-3.8-flash-low Gemini 3.8 Flash (Low)\n"
        "invalid model with spaces\n"
        "2026/12/05 16:58:41 http: TLS handshake error\n"
    )
    assert parse_models_output(sample) == [
        ("gemini-4-carbon-high", "Gemini 4 Carbon (High)"),
        ("claude-opus-5-5-max", "Claude Opus 5.5 (Max)"),
        ("gemini-3.8-flash-low", "Gemini 3.8 Flash (Low)"),
    ]


def test_parse_models_output_braille_spinner() -> None:
    sample = "⠋ Fetching available models...⠙ Fetching available models...gemini-4-hydrogen-low\tGemini 4 Hydrogen (Low)\n"
    assert parse_models_output(sample) == [("gemini-4-hydrogen-low", "Gemini 4 Hydrogen (Low)")]


def test_get_available_models_decodes_utf8_without_window(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        seen["cmd"] = cmd
        seen.update(kwargs)
        return subprocess.CompletedProcess(cmd, 0, stdout="gemini-4-hydrogen-high\tGemini 4 Hydrogen (High)\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(src.agents.agy.models.shutil, "which", lambda name: r"C:\agy\agy.exe" if name == "agy" else None)
    monkeypatch.setattr(src.agents.agy.models.compat, "no_window_kwargs", lambda: {"creationflags": 0x08000000})

    assert get_available_models("agy", force_refresh=True) == [("gemini-4-hydrogen-high", "Gemini 4 Hydrogen (High)")]
    assert seen["cmd"] == [r"C:\agy\agy.exe", "models"]
    assert seen["encoding"] == "utf-8"
    assert seen["errors"] == "replace"
    assert seen["creationflags"] == 0x08000000


def test_get_available_models_cache_is_per_agy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        calls.append(cmd[0])
        slug = "model-a" if cmd[0].endswith("agy-a") else "model-b"
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{slug}\t{slug.upper()}\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(src.agents.agy.models.shutil, "which", lambda name: None)

    assert get_available_models("/opt/agy-a") == [("model-a", "MODEL-A")]
    assert get_available_models("/opt/agy-b") == [("model-b", "MODEL-B")]
    # Both cached independently: no further subprocess runs.
    assert get_available_models("/opt/agy-a") == [("model-a", "MODEL-A")]
    assert get_available_models("/opt/agy-b") == [("model-b", "MODEL-B")]
    assert calls == ["/opt/agy-a", "/opt/agy-b"]


def test_cache_stamp_taken_after_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = {"now": 1000.0}

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        clock["now"] += 299.0  # slow agy run, just under the TTL
        return subprocess.CompletedProcess(cmd, 0, stdout="slow-model\tSlow\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(src.agents.agy.models.time, "monotonic", lambda: clock["now"])
    get_available_models("agy", force_refresh=True)
    stamp, _ = src.agents.agy.models._cache["agy"]
    assert stamp == 1299.0


async def test_get_available_models_async_concurrent_single_invocation(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    import asyncio

    calls = {"n": 0}
    lock = threading.Lock()

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        with lock:
            calls["n"] += 1
        import time as _t
        _t.sleep(0.05)
        return subprocess.CompletedProcess(cmd, 0, stdout="one-model\tOne\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    results = await asyncio.gather(*(get_available_models_async("agy") for _ in range(8)))
    assert all(r == [("one-model", "One")] for r in results)
    assert calls["n"] == 1


def test_default_and_fallback_models_are_current() -> None:
    assert DEFAULT_MODEL == "gemini-4-hydrogen"
    ids = [m[0] for m in FALLBACK_MODELS]
    for expected in ("gemini-4-hydrogen-high", "gemini-4-neon-high", "gemini-4-carbon-high",
                     "gemini-3.8-flash-high", "claude-sonnet-5-5-high", "claude-opus-5-5-high"):
        assert expected in ids
    assert any("orchestrator" in i for i in ids)
    assert not any(i.startswith(("gemini-3.7", "gemini-3.6", "gemini-3.5", "gemini-3.1", "gemini-4-argon")) for i in ids)
    assert not any(i.endswith("-4-6") or "4-6-" in i for i in ids)
