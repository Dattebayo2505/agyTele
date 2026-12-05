"""Unit tests for src.core.health — health endpoint and counters."""
from __future__ import annotations

import pytest

from src.core import health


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
    from src.core import health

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


# ── BUG-HLT-01 regressions ───────────────────────────────────────────


async def _serve(raw: bytes) -> bytes:
    import asyncio

    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    writer = _MockHealthWriter()
    await asyncio.wait_for(health._handler(reader, writer), 5)  # type: ignore[arg-type]
    return b"".join(writer.written)


@pytest.mark.asyncio
async def test_metrics_endpoint_uses_documented_names() -> None:
    out = await _serve(b"GET /metrics HTTP/1.1\r\nHost: x\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 200")
    assert b"antigravity_bridge_turns_total" in out
    assert b"antigravity_bridge_errors_total" in out


@pytest.mark.asyncio
async def test_metrics_with_query_string_and_extra_spaces() -> None:
    out = await _serve(b"GET   /metrics?x=1   HTTP/1.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 200")
    assert b"antigravity_bridge_turns_total" in out


@pytest.mark.asyncio
async def test_unknown_path_is_404() -> None:
    out = await _serve(b"GET /unknown HTTP/1.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 404")


@pytest.mark.asyncio
async def test_post_is_405() -> None:
    out = await _serve(b"POST / HTTP/1.1\r\nContent-Length: 0\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 405")
    assert b"Allow: GET, HEAD" in out


@pytest.mark.asyncio
async def test_header_drain_is_capped() -> None:
    headers = b"".join(b"X-H%d: v\r\n" % i for i in range(500))
    out = await _serve(b"GET /health HTTP/1.1\r\n" + headers + b"\r\n")
    assert out.startswith(b"HTTP/1.1 431")


@pytest.mark.asyncio
async def test_latency_metric_reported_after_record() -> None:
    health.record_latency(123.0)
    out = await _serve(b"GET /metrics HTTP/1.1\r\n\r\n")
    assert b"antigravity_bridge_turn_latency_ms_avg" in out


def test_default_port_is_9100() -> None:
    assert health.DEFAULT_HEALTH_PORT == 9100


@pytest.mark.parametrize("raw", ["abc", "-5", "70000", "  ", "9.5"])
def test_invalid_health_env_falls_back(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setenv("AGY_BRIDGE_HEALTH_PORT", raw)
    assert health._env_int("AGY_BRIDGE_HEALTH_PORT", 9100, lo=0, hi=65535) == 9100


def test_invalid_env_does_not_break_import(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib

    monkeypatch.setenv("AGY_BRIDGE_HEALTH_PORT", "not-a-port")
    monkeypatch.setenv("AGY_BRIDGE_MEMORY_LIMIT", "lots")
    try:
        mod = importlib.reload(health)
        assert mod.HEALTH_PORT == 9100
        assert mod.MEMORY_LIMIT_BYTES == mod.DEFAULT_MEMORY_LIMIT_BYTES
    finally:
        monkeypatch.delenv("AGY_BRIDGE_HEALTH_PORT")
        monkeypatch.delenv("AGY_BRIDGE_MEMORY_LIMIT")
        importlib.reload(health)
