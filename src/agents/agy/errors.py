"""Classify a finished agy turn so core's retry loop knows what to do next."""
from __future__ import annotations

import re

from src.agents.base import FailureKind, TurnResult

# Permanent errors that should NOT be retried (e.g. quota/credit exhaustion).
_QUOTA_PHRASES = (
    "quota reached",
    "quota exceeded",
    "quota_exceeded",
    "exceeded your quota",
    "exhausted your quota",
    "quota exhausted",
    "insufficient_quota",
    "insufficient quota",
    "out of credits",
    "credit balance is too low",
    "prepaid balance is insufficient",
    "insufficient balance",
    "usage limit reached",
    "free tier limit",
    "billing not enabled",
    "check your quota",
)

# Request/auth failures that fail identically on every attempt.
_PERMANENT_PHRASES = (
    "invalid_argument",
    "unauthenticated",
    "permission_denied",
    "not logged in",
)

# agy >= 1.5.20 fails upfront when --conversation names an unknown ID.
_CONVERSATION_NOT_FOUND_RE = re.compile(
    r"(?i)\bconversation\b[^\n]{0,80}?\b(?:not found|does not exist|doesn't exist|unknown|no such)\b"
    r"|\b(?:unknown|invalid|no such)\s+conversation\b"
)

# agy validates --model upfront against the account's list; retired slugs fail every attempt.
_INVALID_MODEL_RE = re.compile(
    r"(?i)invalid model selection|is not recognized as a known model"
)

# 2 = agy usage/flag error, 3 = agy's own --print-timeout, 124 = our timeout, 130 = user stop.
_NON_RETRYABLE_EXIT_CODES = (0, 2, 3, 124, 130)


def _error_haystack(result: TurnResult) -> str:
    return f"{result.error or ''} {result.stderr or ''} {result.text or ''}".lower()


def _is_quota_error(result: TurnResult) -> bool:
    """Return True when error indicates permanent quota/credits exhaustion."""
    haystack = _error_haystack(result)
    return any(p in haystack for p in _QUOTA_PHRASES)


def _is_permanent_error(result: TurnResult) -> bool:
    haystack = _error_haystack(result)
    return any(p in haystack for p in _PERMANENT_PHRASES)


def _is_conversation_not_found(result: TurnResult) -> bool:
    if result.exit_code == 0:
        return False
    return bool(_CONVERSATION_NOT_FOUND_RE.search(f"{result.error or ''}\n{result.stderr or ''}"))


def _is_invalid_model(result: TurnResult) -> bool:
    if result.exit_code == 0:
        return False
    return bool(_INVALID_MODEL_RE.search(f"{result.error or ''}\n{result.stderr or ''}"))


def _is_retryable_failure(result: TurnResult) -> bool:
    """Check if the agy result is a failure that should be retried."""
    # Success, CLI usage errors, timeouts and user stops — never retried.
    if result.exit_code in _NON_RETRYABLE_EXIT_CODES:
        return False
    if result.finished_reason == "print_timeout":
        return False
    # Quota exhaustion, bad requests and stale conversation IDs — do not retry.
    if (
        _is_quota_error(result) or _is_permanent_error(result)
        or _is_conversation_not_found(result) or _is_invalid_model(result)
    ):
        return False
    # Nonzero exit codes due to transient issues (servers busy, overload, etc.) are retryable.
    return True


def classify(result: TurnResult) -> FailureKind:
    """What the retry loop should do with `result`; checked in the loop's priority order."""
    if _is_conversation_not_found(result):
        return "session_not_found"
    if _is_invalid_model(result):
        return "invalid_model"
    if _is_retryable_failure(result):
        return "retryable"
    return "final"
