from __future__ import annotations

import pytest

from src.core.options import (
    ACCEPTED_MODES,
    EFFORT_LEVELS,
    is_valid_conversation_id,
    is_valid_duration,
    is_valid_effort,
    normalize_mode,
    parse_duration_seconds,
)
from src.agents.agy.options import (
    is_orchestrator_model,
    normalize_duration_flag,
    outer_timeout_seconds,
    resolve_cli_mode,
    split_effort_suffix,
)


def test_effort_levels_include_xhigh_and_max() -> None:
    assert EFFORT_LEVELS == ("low", "medium", "high", "xhigh", "max")
    assert is_valid_effort("") and is_valid_effort("xhigh") and is_valid_effort("max")
    assert not is_valid_effort("-x") and not is_valid_effort("minimal") and not is_valid_effort(None)


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gemini-4-hydrogen-high", ("gemini-4-hydrogen", "high")),
        ("gemini-4-hydrogen-xhigh", ("gemini-4-hydrogen", "xhigh")),
        ("claude-opus-5-5-max", ("claude-opus-5-5", "max")),
        ("gemini-4-hydrogen", ("gemini-4-hydrogen", "")),
        ("", ("", "")),
        ("high", ("high", "")),
    ],
)
def test_split_effort_suffix(model: str, expected: tuple[str, str]) -> None:
    assert split_effort_suffix(model) == expected


def test_orchestrator_detection() -> None:
    assert is_orchestrator_model("gemini-pro-orchestrator")
    assert is_orchestrator_model("Orchestrator")
    assert not is_orchestrator_model("gemini-4-neon")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ""), ("code", "auto"), ("auto", "auto"), ("Plan", "plan"),
        (" accept-edits ", "accept-edits"), ("yolo", None), (None, None), ("-x", None),
    ],
)
def test_normalize_mode(raw: object, expected: str | None) -> None:
    assert normalize_mode(raw) == expected


def test_resolve_cli_mode_defaults_to_auto() -> None:
    assert resolve_cli_mode("") == "auto"
    assert resolve_cli_mode("code") == "auto"
    assert resolve_cli_mode("plan") == "plan"
    assert resolve_cli_mode("garbage") == "auto"
    # "ask" is bridge-only: never sent as --mode, and it drops the permission bypass.
    assert resolve_cli_mode("ask") == "auto"
    assert ACCEPTED_MODES == {"", "code", "auto", "accept-edits", "plan", "ask"}


@pytest.mark.parametrize(
    ("val", "seconds", "flag"),
    [
        ("100", 100.0, "100s"),
        ("0", None, "0s"),
        ("0s", None, "0s"),
        ("30m", 1800.0, "30m"),
        ("1h", 3600.0, "1h"),
        ("1H30M", 5400.0, "1h30m"),
        ("45s", 45.0, "45s"),
    ],
)
def test_durations(val: str, seconds: float | None, flag: str) -> None:
    assert is_valid_duration(val)
    assert parse_duration_seconds(val) == seconds
    assert normalize_duration_flag(val) == flag


@pytest.mark.parametrize("bad", ["", "10x", "-5", "-5m", "m", "1.5h", "1m1h", None, "--help"])
def test_invalid_durations(bad: object) -> None:
    assert not is_valid_duration(bad)
    with pytest.raises(ValueError):
        parse_duration_seconds(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        normalize_duration_flag(bad)  # type: ignore[arg-type]


def test_outer_timeout_adds_grace_or_unlimited() -> None:
    assert outer_timeout_seconds("15m") == 930.0
    assert outer_timeout_seconds("0") is None


def test_conversation_id_is_argv_safe() -> None:
    assert is_valid_conversation_id("3f2b9c1e-1234-4abc-9def-0123456789ab")
    assert not is_valid_conversation_id("-flag")
    assert not is_valid_conversation_id("")
    assert not is_valid_conversation_id("a b")
    assert not is_valid_conversation_id(123)
