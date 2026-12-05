"""Stanford-level edge case tests for webhook.py — target 75%+ coverage.

Covers: _verify_secret, drain_webhook_updates, webhook_handler edge cases.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest

from src.core.webhook import (
    WEBHOOK_PATH, _verify_secret, drain_webhook_updates,
    webhook_handler, _webhook_updates,
)


# ── _verify_secret edge cases ─────────────────────────────────────

def test_verify_secret_valid() -> None:
    token = "secret123"
    body = json.dumps({"update_id": 1}).encode()
    assert _verify_secret(body, token, token) is True


def test_verify_secret_wrong_signature() -> None:
    assert _verify_secret(b"{}", "deadbeef", "token") is False


def test_verify_secret_empty_header() -> None:
    assert _verify_secret(b"{}", "", "token") is False


def test_verify_secret_empty_token() -> None:
    assert _verify_secret(b"{}", "abc123", "") is False


def test_verify_secret_empty_both() -> None:
    assert _verify_secret(b"{}", "", "") is False


def test_verify_secret_different_body_same_token() -> None:
    token = "t"
    b1 = b'{"u":1}'
    b2 = b'{"u":2}'
    assert _verify_secret(b1, token, token) is True
    assert _verify_secret(b2, token, token) is True


def test_verify_secret_large_body() -> None:
    token = "t"
    body = b"x" * 10000
    assert _verify_secret(body, token, token) is True


def test_verify_secret_binary_safe() -> None:
    token = "t\x00k\xff"
    body = b"body"
    assert _verify_secret(body, token, token) is True


# ── drain_webhook_updates edge cases ─────────────────────────────

def test_drain_returns_empty_when_nothing() -> None:
    _webhook_updates.clear()
    assert drain_webhook_updates() == []


def test_drain_returns_and_clears() -> None:
    _webhook_updates.extend([{"update_id": 1}, {"update_id": 2}])
    result = drain_webhook_updates()
    assert len(result) == 2
    assert _webhook_updates == []  # cleared


# ── webhook_handler edge cases ────────────────────────────────────

def _http_request(method: str = "POST", path: str = "/webhook",
                  body: bytes = b"{}",
                  headers: dict[str, str] | None = None) -> bytes:
    """Build a raw HTTP request for the asyncio reader."""
    hdrs = headers or {}
    lines = [f"{method} {path} HTTP/1.1"]
    for k, v in hdrs.items():
        lines.append(f"{k}: {v}")
    lines.append(f"Content-Length: {len(body)}")
    lines.append("")
    return "\r\n".join(lines).encode() + b"\r\n" + body


class _MockWriter:
    def __init__(self) -> None:
        self.written: list[bytes] = []
        self.closed = False

    def write(self, data: bytes) -> None:
        self.written.append(data)

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        pass


@pytest.mark.asyncio
async def test_handler_rejects_invalid_secret() -> None:
    tg = AsyncMock()
    token = "abc"
    body = json.dumps({"update_id": 1}).encode()
    req = _http_request(body=body, headers={
        "Host": "localhost",
        "X-Telegram-Bot-Api-Secret-Token": "wrong",
    })
    reader = asyncio.StreamReader()
    reader.feed_data(req)
    reader.feed_eof()
    writer = _MockWriter()
    await webhook_handler(reader, writer, tg, token)  # type: ignore[arg-type]
    assert b"403" in writer.written[0]


@pytest.mark.asyncio
async def test_handler_accepts_valid_secret() -> None:
    token = "abc123"
    body = json.dumps({"update_id": 1}).encode()
    req = _http_request(body=body, headers={
        "Host": "localhost",
        "X-Telegram-Bot-Api-Secret-Token": token,
    })
    reader = asyncio.StreamReader()
    reader.feed_data(req)
    reader.feed_eof()
    writer = _MockWriter()
    tg = AsyncMock()
    await webhook_handler(reader, writer, tg, token)  # type: ignore[arg-type]
    # Should have accepted
    assert b"200" in writer.written[0]
    # Update should be queued
    updates = drain_webhook_updates()
    assert len(updates) == 1
    assert updates[0]["update_id"] == 1


@pytest.mark.asyncio
async def test_handler_missing_secret_header() -> None:
    token = "abc"
    body = json.dumps({"update_id": 1}).encode()
    req = _http_request(body=body, headers={"Host": "localhost"})
    reader = asyncio.StreamReader()
    reader.feed_data(req)
    reader.feed_eof()
    writer = _MockWriter()
    await webhook_handler(reader, writer, AsyncMock(), token)  # type: ignore[arg-type]
    assert b"403" in writer.written[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("cl_header", [
    "content-length: 17",
    "CONTENT-LENGTH:   17",
    "Content-Length:17",
])
async def test_handler_case_insensitive_content_length(cl_header: str) -> None:
    token = "abc123"
    body = json.dumps({"update_id": 99}).encode()
    req = (
        b"POST /webhook HTTP/1.1\r\n"
        b"Host: localhost\r\n"
        + cl_header.encode() + b"\r\n"
        b"X-Telegram-Bot-Api-Secret-Token: abc123\r\n\r\n"
        + body
    )
    reader = asyncio.StreamReader()
    reader.feed_data(req)
    reader.feed_eof()
    writer = _MockWriter()
    await webhook_handler(reader, writer, AsyncMock(), token)  # type: ignore[arg-type]
    assert b"200" in writer.written[0]
    updates = drain_webhook_updates()
    assert len(updates) == 1
    assert updates[0]["update_id"] == 99


# ── BUG-WH-01 regressions ────────────────────────────────────────────

_TOKEN = "s3cret"


async def _run_handler(reader: asyncio.StreamReader) -> bytes:
    writer = _MockWriter()
    await asyncio.wait_for(
        webhook_handler(reader, writer, AsyncMock(), _TOKEN), 5  # type: ignore[arg-type]
    )
    assert writer.closed is True
    return b"".join(writer.written)


async def _send(raw: bytes) -> bytes:
    reader = asyncio.StreamReader()
    reader.feed_data(raw)
    reader.feed_eof()
    return await _run_handler(reader)


def _raw(method: str = "POST", path: str = "/webhook", body: bytes = b'{"update_id": 5}',
         content_length: str | None = None, secret: str | None = _TOKEN,
         extra: list[str] | None = None) -> bytes:
    lines = [f"{method} {path} HTTP/1.1", "Host: x"]
    if secret is not None:
        lines.append(f"X-Telegram-Bot-Api-Secret-Token: {secret}")
    lines.append(f"Content-Length: {len(body) if content_length is None else content_length}")
    lines.extend(extra or [])
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


@pytest.fixture(autouse=False)
def _clean_queue():
    _webhook_updates.clear()
    yield
    _webhook_updates.clear()


@pytest.mark.asyncio
async def test_get_webhook_is_405(_clean_queue) -> None:
    assert (await _send(_raw(method="GET"))).startswith(b"HTTP/1.1 405")
    assert drain_webhook_updates() == []


@pytest.mark.asyncio
async def test_wrong_path_is_404(_clean_queue) -> None:
    assert (await _send(_raw(path="/wrong"))).startswith(b"HTTP/1.1 404")


@pytest.mark.asyncio
async def test_negative_content_length_is_400(_clean_queue) -> None:
    assert (await _send(_raw(content_length="-1"))).startswith(b"HTTP/1.1 400")


@pytest.mark.asyncio
async def test_missing_or_zero_or_duplicate_content_length_is_400(_clean_queue) -> None:
    no_cl = b"POST /webhook HTTP/1.1\r\nX-Telegram-Bot-Api-Secret-Token: s3cret\r\n\r\n{}"
    assert (await _send(no_cl)).startswith(b"HTTP/1.1 400")
    assert (await _send(_raw(content_length="0"))).startswith(b"HTTP/1.1 400")
    dup = _raw(extra=["Content-Length: 16"])
    assert (await _send(dup)).startswith(b"HTTP/1.1 400")


@pytest.mark.asyncio
async def test_oversized_content_length_is_413(_clean_queue) -> None:
    from src.core.webhook import MAX_BODY_BYTES

    out = await _send(_raw(content_length=str(MAX_BODY_BYTES + 1), body=b""))
    assert out.startswith(b"HTTP/1.1 413")


@pytest.mark.asyncio
async def test_invalid_secret_rejected_before_body_is_read(_clean_queue) -> None:
    reader = asyncio.StreamReader()
    # Headers promise a body that never arrives (no EOF): a handler that
    # reads the body before checking the secret would hang here.
    reader.feed_data(_raw(secret="wrong", body=b"", content_length="500"))
    out = await _run_handler(reader)
    assert out.startswith(b"HTTP/1.1 403")


@pytest.mark.asyncio
async def test_packet_split_body_is_reassembled(_clean_queue) -> None:
    body = b'{"update_id": 77, "message": {"text": "hi"}}'
    raw = _raw(body=body)
    reader = asyncio.StreamReader()

    async def feed() -> None:
        for i in range(0, len(raw), 7):
            reader.feed_data(raw[i:i + 7])
            await asyncio.sleep(0)
        reader.feed_eof()

    feeder = asyncio.create_task(feed())
    out = await _run_handler(reader)
    await feeder
    assert out.startswith(b"HTTP/1.1 200")
    assert drain_webhook_updates() == [{"update_id": 77, "message": {"text": "hi"}}]


@pytest.mark.asyncio
async def test_trailing_bytes_beyond_content_length_ignored(_clean_queue) -> None:
    body = b'{"update_id": 8}'
    out = await _send(_raw(body=body + b"GARBAGE{{{", content_length=str(len(body))))
    assert out.startswith(b"HTTP/1.1 200")
    assert drain_webhook_updates() == [{"update_id": 8}]


@pytest.mark.asyncio
async def test_truncated_body_is_400(_clean_queue) -> None:
    out = await _send(_raw(body=b'{"upd', content_length="50"))
    assert out.startswith(b"HTTP/1.1 400")


@pytest.mark.asyncio
async def test_non_dict_json_is_400(_clean_queue) -> None:
    assert (await _send(_raw(body=b"[]"))).startswith(b"HTTP/1.1 400")
    assert drain_webhook_updates() == []


@pytest.mark.asyncio
async def test_bad_json_is_400(_clean_queue) -> None:
    assert (await _send(_raw(body=b"{not json"))).startswith(b"HTTP/1.1 400")


@pytest.mark.asyncio
async def test_transfer_encoding_rejected(_clean_queue) -> None:
    out = await _send(_raw(extra=["Transfer-Encoding: chunked"]))
    assert out.startswith(b"HTTP/1.1 400")


@pytest.mark.asyncio
async def test_queue_is_bounded(_clean_queue, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.core.webhook as wh

    monkeypatch.setattr(wh, "MAX_PENDING_UPDATES", 2)
    for i in range(2):
        assert (await _send(_raw(body=b'{"update_id": %d}' % i))).startswith(b"HTTP/1.1 200")
    assert (await _send(_raw(body=b'{"update_id": 9}'))).startswith(b"HTTP/1.1 503")
    assert len(drain_webhook_updates()) == 2


@pytest.mark.asyncio
async def test_accepted_update_sets_wakeup_and_closes_connection(_clean_queue) -> None:
    from src.core.webhook import webhook_wakeup

    wake = webhook_wakeup()
    wake.clear()
    out = await _send(_raw())
    assert b"Connection: close" in out
    assert wake.is_set()


@pytest.mark.asyncio
async def test_oversized_headers_rejected(_clean_queue) -> None:
    out = await _send(_raw(extra=["X-Pad: " + "a" * 20_000]))
    assert out.startswith(b"HTTP/1.1 431")
