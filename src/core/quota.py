"""Agent-neutral quota text for the reply footer and /usage."""
from __future__ import annotations

from datetime import datetime, timezone

__all__ = ["format_reset_countdown", "quota_text"]


def format_reset_countdown(reset_time_str: str, fallback_refreshes_in: str = "") -> str:
    """Compute remaining time until quota reset (e.g. '4h33m', '50m', '1d2h')."""
    if reset_time_str and isinstance(reset_time_str, str):
        try:
            dt = datetime.fromisoformat(reset_time_str.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                # agy reports UTC; a naive timestamp can't be subtracted from an aware one.
                dt = dt.replace(tzinfo=timezone.utc)
            diff_s = int((dt - datetime.now(timezone.utc)).total_seconds())
            if diff_s <= 0:
                return ""
            minutes = (diff_s + 59) // 60
            if minutes < 60:
                return f"{minutes}m"
            hours = minutes // 60
            mins = minutes % 60
            if hours >= 24:
                days = hours // 24
                rem_hours = hours % 24
                return f"{days}d{rem_hours}h" if rem_hours else f"{days}d"
            return f"{hours}h{mins}m" if mins else f"{hours}h"
        except Exception:
            pass
    if fallback_refreshes_in and isinstance(fallback_refreshes_in, str):
        return fallback_refreshes_in.replace(" ", "")
    return ""


def quota_text(used_pct: int, countdown: str, label: str = "quota") -> str:
    if countdown:
        return f"{label}: {used_pct}% used (resets in {countdown})"
    return f"{label}: {used_pct}% used"
