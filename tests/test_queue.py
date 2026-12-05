"""Tests for src.core.queue — FIFO turn queue and per-user rate limiting."""
from __future__ import annotations

import pytest

from src.core.queue import TurnQueue
from src.core.telegram import InboundMessage


pytestmark = pytest.mark.asyncio


def _msg(chat_id: int = 1, user_id: int = 1, message_id: int = 1, text: str = "hi") -> InboundMessage:
    return InboundMessage(
        update_id=1, chat_id=chat_id, user_id=user_id, message_id=message_id, text=text,
    )


# --- FIFO queue --------------------------------------------------------

async def test_submit_first_message_proceeds_immediately() -> None:
    q = TurnQueue()
    status = await q.submit(_msg())
    assert status is None
    assert q.active is True


async def test_submit_second_message_while_active_is_enqueued() -> None:
    q = TurnQueue()
    await q.submit(_msg(user_id=1))
    status = await q.submit(_msg(user_id=2))
    assert status is not None
    assert "queue" in status.lower() or "#1" in status


async def test_owner_bypasses_queue_even_when_active() -> None:
    q = TurnQueue(owner_chat_id=42)
    await q.submit(_msg(user_id=1))
    status = await q.submit(_msg(user_id=42))
    assert status is None


async def test_queue_overflow_returns_rejection() -> None:
    q = TurnQueue()
    await q.submit(_msg(user_id=1000))  # occupies "active" slot
    for uid in range(1, 6):
        await q.submit(_msg(user_id=uid))
    status = await q.submit(_msg(user_id=99))
    assert "full" in status.lower()


async def test_next_pops_fifo_order() -> None:
    q = TurnQueue()
    await q.submit(_msg(user_id=1000))  # occupies "active" slot
    await q.submit(_msg(user_id=1, message_id=10))
    await q.submit(_msg(user_id=2, message_id=20))
    q.complete()
    item = q.next()
    assert item is not None
    msg, _fut = item
    assert msg.user_id == 1


# --- Rate limiter -------------------------------------------------------

async def test_rate_limit_allows_first_request() -> None:
    q = TurnQueue()
    allowed, wait = q.check_rate_limit(user_id=7)
    assert allowed is True
    assert wait == 0.0


async def test_rate_limit_blocks_within_cooldown() -> None:
    q = TurnQueue(cooldown_seconds=100.0)
    allowed1, _ = q.check_rate_limit(user_id=7)
    allowed2, wait2 = q.check_rate_limit(user_id=7)
    assert allowed1 is True
    assert allowed2 is False
    assert wait2 > 0


async def test_rate_limit_owner_never_blocked() -> None:
    q = TurnQueue(owner_chat_id=7, cooldown_seconds=100.0)
    for _ in range(20):
        allowed, _ = q.check_rate_limit(user_id=7)
        assert allowed is True


async def test_rate_limit_sliding_window_cap() -> None:
    q = TurnQueue(cooldown_seconds=0.0, max_per_window=3, window_seconds=60.0)
    results = [q.check_rate_limit(user_id=1)[0] for _ in range(4)]
    assert results == [True, True, True, False]


async def test_rate_limit_tracks_users_independently() -> None:
    q = TurnQueue(cooldown_seconds=100.0)
    allowed_a, _ = q.check_rate_limit(user_id=1)
    allowed_b, _ = q.check_rate_limit(user_id=2)
    assert allowed_a is True
    assert allowed_b is True


# --- BUG-DMN-02 regressions -------------------------------------------

async def test_default_owner_is_none_so_user_zero_is_not_owner() -> None:
    q = TurnQueue()
    assert q.owner_chat_id is None
    assert q.bypasses_queue(0) is False
    await q.submit(_msg(user_id=1))
    assert await q.submit(_msg(user_id=0)) is not None


async def test_rate_limit_zero_window_does_not_crash() -> None:
    q = TurnQueue(cooldown_seconds=0.0, max_per_window=0)
    allowed, wait = q.check_rate_limit(user_id=5)
    assert allowed is False
    assert wait > 0


async def test_rate_limit_wait_is_never_shown_as_zero() -> None:
    assert TurnQueue.format_wait(0.1) == "1"
    assert TurnQueue.format_wait(0.4) == "1"
    assert TurnQueue.format_wait(4.2) == "5"


async def test_rate_limit_evicts_stale_users(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.core.queue as queue_mod

    clock = [1000.0]
    monkeypatch.setattr(queue_mod.time, "monotonic", lambda: clock[0])
    q = TurnQueue(cooldown_seconds=1.0, window_seconds=10.0)
    for uid in range(50):
        q.check_rate_limit(user_id=uid)
    assert len(q._last_request) == 50
    clock[0] += 10_000.0
    q.check_rate_limit(user_id=999)
    assert set(q._last_request) == {999}
    assert set(q._window_events) == {999}


async def test_status_has_no_message_text_or_ids() -> None:
    q = TurnQueue()
    await q.submit(_msg(user_id=1000, chat_id=555))
    await q.submit(InboundMessage(
        update_id=2, chat_id=777, user_id=4242, message_id=3,
        text="my secret plan", message_thread_id=9,
    ))
    lines = q.status()
    assert isinstance(lines, list) and all(isinstance(x, str) for x in lines)
    blob = "\n".join(lines)
    assert "secret" not in blob
    assert "4242" not in blob and "777" not in blob and "555" not in blob
    assert "#1" in blob and "thread=9" in blob


async def test_waiter_for_returns_pending_handle() -> None:
    q = TurnQueue()
    await q.submit(_msg(user_id=1000))
    queued = _msg(user_id=7, chat_id=3)
    await q.submit(queued)
    fut = q.waiter_for(queued)
    assert fut is not None and not fut.done()
    item = q.next()
    assert item is not None and item[1] is fut
    assert q.waiter_for(queued) is None
