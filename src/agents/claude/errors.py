"""Classify a finished Claude turn so core's retry loop knows what to do next."""
from __future__ import annotations

import re

from src.agents.base import FailureKind, TurnResult

# Phrased by ClaudeAcpProfile.open when session/resume and session/load both fail.
_SESSION_NOT_FOUND_RE = re.compile(r"(?i)\bclaude session\b[^\n]{0,80}?\bnot found\b")
# Phrased by run_acp_turn when the profile raises UnknownModelError.
_INVALID_MODEL_RE = re.compile(r"(?i)invalid model selection")

# 2 = usage error, 3 = the chat's /timeout, 124 = our timeout, 130 = user stop.
_NON_RETRYABLE_EXIT_CODES = (0, 2, 3, 124, 130)

# Login and quota failures fail identically on every attempt.
_FINAL_PHRASES = (
    "not logged in",
    "authentication",
    "unauthorized",
    "please run /login",
    "usage limit",
    "rate limit reached",
    "credit balance is too low",
)


def _errors(result: TurnResult) -> str:
    # Reply text is left out: Claude may well write these phrases in an answer.
    return f"{result.error or ''}\n{result.stderr or ''}"


def classify(result: TurnResult) -> FailureKind:
    """What the retry loop should do with `result`; checked in the loop's priority order."""
    if result.exit_code != 0 and _SESSION_NOT_FOUND_RE.search(_errors(result)):
        return "session_not_found"
    if result.exit_code != 0 and _INVALID_MODEL_RE.search(_errors(result)):
        return "invalid_model"
    if result.exit_code in _NON_RETRYABLE_EXIT_CODES or result.finished_reason == "print_timeout":
        return "final"
    haystack = _errors(result).lower()
    if any(p in haystack for p in _FINAL_PHRASES):
        return "final"
    return "retryable"
