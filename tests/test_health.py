"""Unit tests for src.health — health endpoint and counters."""
from __future__ import annotations

import pytest

from src import health


@pytest.mark.asyncio
async def test_start_server_returns_server() -> None:
    srv = await health.start_server(port=0)  # port 0 = OS-assigned
    assert srv is not None
    srv.close()
    await srv.wait_closed()


def test_record_turn_increments() -> None:
    before = health._turns_total
    health.record_turn()
    assert health._turns_total == before + 1


def test_record_error_increments() -> None:
    before = health._errors_total
    health.record_error()
    assert health._errors_total == before + 1

def test_memory_healthy_is_a_real_check() -> None:
    """Guards the Windows regression where RSS read 0 and the gate was dead."""
    from src import health

    assert health._read_rss_bytes() > 1_048_576
    assert health.memory_healthy() is True
