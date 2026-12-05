"""Turn queue — FIFO async queue for multi-user concurrency."""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.core.strings import t

if TYPE_CHECKING:
    from src.core.telegram import InboundMessage

LOG = logging.getLogger("antigravity_telegram_bridge")
MAX_QUEUE_DEPTH = 5

# Rate-limit defaults (sliding window + per-user cooldown). These apply to
# non-owner users only — the owner (first entry in allowed_user_ids) always
# bypasses both the turn queue and the rate limiter.
DEFAULT_COOLDOWN_SECONDS = 5.0
DEFAULT_MAX_PER_WINDOW = 10
DEFAULT_WINDOW_SECONDS = 60.0
# How often stale per-user rate-limit entries are swept.
_EVICT_INTERVAL_S = 300.0


@dataclass
class TurnQueue:
    """FIFO queue ensuring one non-owner agy turn at a time across all chats.

    When a turn is active, subsequent messages are enqueued.
    Each chat may have at most one pending message.
    Owner (first in allowed_user_ids) always skips the queue and never
    holds or releases the global slot.
    """
    active: bool = False
    pending: list[tuple[int, int, int | None, "InboundMessage", asyncio.Future[str | None]]] = field(default_factory=list)
    owner_chat_id: int | None = None

    # Rate limiting state (per user_id).
    cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS
    max_per_window: int = DEFAULT_MAX_PER_WINDOW
    window_seconds: float = DEFAULT_WINDOW_SECONDS
    _last_request: dict[int, float] = field(default_factory=dict)
    _window_events: dict[int, list[float]] = field(default_factory=dict)
    _last_evict: float = field(default_factory=lambda: time.monotonic())

    def bypasses_queue(self, user_id: int) -> bool:
        """True for the owner, who never takes the global turn slot."""
        return self.owner_chat_id is not None and user_id == self.owner_chat_id

    def _evict_stale(self, now: float) -> None:
        if now - self._last_evict < _EVICT_INTERVAL_S:
            return
        self._last_evict = now
        horizon = max(self.cooldown_seconds, self.window_seconds)
        for uid in [u for u, ts in self._last_request.items() if now - ts > horizon]:
            self._last_request.pop(uid, None)
            self._window_events.pop(uid, None)

    def check_rate_limit(self, user_id: int) -> tuple[bool, float]:
        """Sliding-window rate limiter with a minimum per-user cooldown.

        Returns (allowed, wait_seconds). The owner always passes. On
        success, records the request so subsequent calls see it.
        """
        if self.bypasses_queue(user_id):
            return True, 0.0

        now = time.monotonic()
        self._evict_stale(now)

        last = self._last_request.get(user_id)
        if last is not None:
            elapsed = now - last
            if elapsed < self.cooldown_seconds:
                return False, round(self.cooldown_seconds - elapsed, 1)

        events = self._window_events.setdefault(user_id, [])
        cutoff = now - self.window_seconds
        events[:] = [ts for ts in events if ts > cutoff]
        if len(events) >= self.max_per_window:
            if events:
                wait = round(self.window_seconds - (now - events[0]), 1)
            else:
                wait = self.window_seconds
            return False, max(wait, 0.1)

        self._last_request[user_id] = now
        events.append(now)
        return True, 0.0

    @staticmethod
    def format_wait(wait: float) -> str:
        """Whole seconds to show the user; never "0s" while still blocked."""
        return str(max(1, math.ceil(wait)))

    def _already_queued(self, chat_id: int, user_id: int, thread_id: int | None) -> bool:
        return any(cid == chat_id and uid == user_id and tid == thread_id for cid, uid, tid, _, _ in self.pending)

    async def submit(self, msg: "InboundMessage") -> str | None:
        """Submit a message for processing. Returns queued status str or None to proceed.

        Returns None when the caller should execute immediately (it then
        holds the global slot unless `bypasses_queue(msg.user_id)`).
        Returns a str when the message was enqueued (status for user).
        """
        cid = msg.chat_id
        uid = msg.user_id
        tid = msg.message_thread_id

        # Owner bypass
        if self.bypasses_queue(uid):
            return None

        # Already active — enqueue
        if self.active:
            if self._already_queued(cid, uid, tid):
                # NB: none of these may be named `t` — that would shadow the
                # imported translation helper for the whole function scope.
                for i, (p_cid, p_uid, p_tid, _p_msg, p_fut) in enumerate(self.pending):
                    if p_cid == cid and p_uid == uid and p_tid == tid:
                        self.pending[i] = (cid, uid, tid, msg, p_fut)
                        return t("queue_updated", position=i + 1)
            if len(self.pending) >= MAX_QUEUE_DEPTH:
                return t("queue_full")
            fut: asyncio.Future[str | None] = asyncio.get_running_loop().create_future()
            self.pending.append((cid, uid, tid, msg, fut))
            return t("queue_position", position=len(self.pending))

        # Not active — proceed
        self.active = True
        return None

    def waiter_for(self, msg: "InboundMessage") -> asyncio.Future[str | None] | None:
        """Completion handle of the pending entry for msg's chat/user/thread."""
        for cid, uid, tid, _msg, fut in self.pending:
            if cid == msg.chat_id and uid == msg.user_id and tid == msg.message_thread_id:
                return fut
        return None

    def complete(self) -> None:
        """Mark current turn as complete."""
        self.active = False

    def next(self) -> tuple["InboundMessage", asyncio.Future[str | None]] | None:
        """Return next queued message or None.

        The future is a completion handle: the drainer resolves it with
        None whether the turn succeeded or failed (errors are reported to
        the chat directly), so it never carries an unretrieved exception.
        """
        if not self.pending:
            return None
        _, _, _, msg, fut = self.pending.pop(0)
        self.active = True
        return msg, fut

    def status(self) -> list[str]:
        # Positions and thread only: no message text or user/chat IDs (privacy).
        lines = [f"Active: {'yes' if self.active else 'no'}"]
        if self.pending:
            lines.append(f"Queue ({len(self.pending)}):")
            for i, (_cid, _uid, tid, _msg, _) in enumerate(self.pending):
                thread = f" thread={tid}" if tid is not None else ""
                lines.append(f"  #{i+1}{thread}")
        else:
            lines.append("Queue: empty")
        return lines
