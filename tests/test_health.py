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


class _MockHealthWriter:
    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.closed = False
        self.drained = False
        self.waited_closed = False

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        self.drained = True

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        self.waited_closed = True


@pytest.mark.asyncio
async def test_handler_incomplete_read_closes_writer() -> None:
    import asyncio

    reader = asyncio.StreamReader()
    # Feed partial data and EOF so readuntil raises IncompleteReadError
    reader.feed_data(b"GET /hea")
    reader.feed_eof()

    writer = _MockHealthWriter()
    await health._handler(reader, writer)  # type: ignore[arg-type]
    assert writer.closed is True
    assert writer.waited_closed is True


@pytest.mark.asyncio
async def test_handler_valid_request_serves_response() -> None:
    import asyncio

    reader = asyncio.StreamReader()
    reader.feed_data(b"GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n")
    reader.feed_eof()

    writer = _MockHealthWriter()
    await health._handler(reader, writer)  # type: ignore[arg-type]
    assert len(writer.written) > 0
    assert writer.drained is True
    assert writer.closed is True
    assert writer.waited_closed is True
