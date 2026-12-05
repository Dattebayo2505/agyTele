import asyncio
import time
from unittest.mock import AsyncMock

import pytest

from src.core.turn import StatusUpdater

@pytest.mark.asyncio
async def test_status_updater_throttling():
    tg = AsyncMock()
    updater = StatusUpdater(tg, 123, 456, min_interval=0.01)
    
    # First update should happen immediately
    await updater.update("Status 1")
    assert tg.edit_message_text.call_count == 1
    call_args = tg.edit_message_text.call_args[0]
    assert call_args[0] == 123
    assert call_args[1] == 456
    assert "Status 1" in call_args[2]
    
    # Second update immediately after should be delayed
    await updater.update("Status 2")
    assert tg.edit_message_text.call_count == 1
    
    # Wait for delay to pass
    await asyncio.sleep(0.025)
    
    # Now the delayed update should have fired
    assert tg.edit_message_text.call_count == 2
    call_args = tg.edit_message_text.call_args[0]
    assert "Status 2" in call_args[2]

    await updater.close()


class _SlowTG:
    """Records edits and the peak number of overlapping edit calls."""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.edits: list[str] = []
        self.active = 0
        self.peak = 0

    async def edit_message_text(self, chat_id: int, message_id: int, text: str, **_: object) -> None:
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(self.delay)
            self.edits.append(text)
        finally:
            self.active -= 1


@pytest.mark.asyncio
async def test_status_updater_close_awaits_tasks_and_stops_edits():
    tg = _SlowTG()
    updater = StatusUpdater(tg, 1, 2, min_interval=0.05)
    await updater.update("first")
    await updater.update("second")  # scheduled as a delayed edit
    pending, ticker = updater.pending_task, updater.ticker_task
    assert pending is not None
    await updater.close()
    assert pending.done() and ticker.done()
    count = len(tg.edits)
    await asyncio.sleep(0.1)
    await updater.update("after close")
    assert len(tg.edits) == count == 1


@pytest.mark.asyncio
async def test_status_updater_close_waits_for_in_flight_edit():
    tg = _SlowTG(delay=0.05)
    updater = StatusUpdater(tg, 1, 2, min_interval=0.0)
    edit_task = asyncio.create_task(updater.update("in flight"))
    await asyncio.sleep(0.01)
    assert tg.active == 1
    await updater.close()
    assert tg.active == 0  # no edit can race the caller's delete_message
    await edit_task


@pytest.mark.asyncio
async def test_status_updater_serializes_concurrent_edits():
    tg = _SlowTG(delay=0.02)
    updater = StatusUpdater(tg, 1, 2, min_interval=0.0)
    await asyncio.gather(*(updater.update(f"s{i}") for i in range(5)))
    await updater.close()
    assert tg.peak == 1


@pytest.mark.asyncio
async def test_status_updater_update_mid_edit_is_not_dropped():
    tg = _SlowTG(delay=0.05)
    updater = StatusUpdater(tg, 1, 2, min_interval=0.01)
    first = asyncio.create_task(updater.update("A"))
    await asyncio.sleep(0)
    await updater.update("B")  # throttled -> delayed edit
    await asyncio.sleep(0.02)  # delayed edit is now waiting behind the in-flight one
    await updater.update("C")
    await asyncio.sleep(0.25)
    await first
    await updater.close()
    assert tg.edits, "no edits happened"
    assert tg.edits[-1].endswith("C")
