"""Tests for src.agents.agy.errors — turn failure classification."""
from __future__ import annotations

import pytest

from src.agents.agy.errors import classify
from src.agents.base import TurnResult


@pytest.mark.parametrize("result,kind", [
    (TurnResult("", 1, stderr="conversation abc not found"), "session_not_found"),
    (TurnResult("", 1, stderr="invalid model selection"), "invalid_model"),
    (TurnResult("", 1, stderr="quota exceeded"), "final"),
    (TurnResult("", 1, stderr="UNAUTHENTICATED"), "final"),
    (TurnResult("", 3, stderr=""), "final"),
    (TurnResult("", 1, stderr="", finished_reason="print_timeout"), "final"),
    (TurnResult("ok", 0, stderr=""), "final"),
    (TurnResult("", 1, stderr="server busy"), "retryable"),
    (TurnResult("", 0, stderr="conversation abc not found"), "final"),
])
def test_classify(result: TurnResult, kind: str) -> None:
    assert classify(result) == kind
