"""Webhook server — HTTP handler for Telegram webhook delivery."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.core.daemon import _TelegramLike

LOG = logging.getLogger("antigravity_telegram_bridge")

WEBHOOK_PATH = "/webhook"
MAX_HEADER_BYTES = 16 * 1024
MAX_BODY_BYTES = 1024 * 1024
# One deadline for the whole request, so a slowloris client can't reset it
# by trickling one byte per read.
REQUEST_DEADLINE_S = 10.0
MAX_PENDING_UPDATES = 1000

_REASONS = {
    200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
    405: "Method Not Allowed", 408: "Request Timeout", 413: "Payload Too Large",
    431: "Request Header Fields Too Large", 500: "Internal Server Error",
    503: "Service Unavailable",
}


def _verify_secret(body: bytes, header: str, token: str) -> bool:
    # `body` is unused: Telegram authenticates webhooks by a shared header
    # token, not a body signature. Kept for signature compatibility.
    if not header or not token:
        return False
    return hmac.compare_digest(header.encode("utf-8"), token.encode("utf-8"))


_webhook_updates: list[dict] = []
_wakeup: asyncio.Event | None = None
_wakeup_loop: asyncio.AbstractEventLoop | None = None


def webhook_wakeup() -> asyncio.Event:
    """Event set whenever an update is queued; bound to the running loop."""
    global _wakeup, _wakeup_loop
    loop = asyncio.get_running_loop()
    if _wakeup is None or _wakeup_loop is not loop:
        _wakeup = asyncio.Event()
        _wakeup_loop = loop
        if _webhook_updates:
            _wakeup.set()
    return _wakeup


def _response(status: int) -> bytes:
    return (
        f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}\r\n"
        "Content-Length: 0\r\nConnection: close\r\n\r\n"
    ).encode()


class _Reject(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


async def _read_request(reader: asyncio.StreamReader, token: str) -> dict:
    """Read and validate one request, returning the update or raising _Reject."""
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError:
        raise _Reject(431)
    except asyncio.IncompleteReadError:
        raise _Reject(400)
    if len(head) > MAX_HEADER_BYTES:
        raise _Reject(431)

    lines = head[:-4].decode("latin-1").split("\r\n")
    request_line = lines[0].split()
    if len(request_line) != 3:
        raise _Reject(400)
    method, target, _version = request_line
    path = target.split("?", 1)[0]
    if path != WEBHOOK_PATH:
        raise _Reject(404)
    if method.upper() != "POST":
        raise _Reject(405)

    secret_header = ""
    content_lengths: list[str] = []
    for line in lines[1:]:
        name, sep, value = line.partition(":")
        if not sep:
            raise _Reject(400)
        name = name.strip().lower()
        if name == "x-telegram-bot-api-secret-token":
            secret_header = value.strip()
        elif name == "content-length":
            content_lengths.append(value.strip())
        elif name == "transfer-encoding":
            # Chunked bodies are a smuggling vector and Telegram never sends them.
            raise _Reject(400)

    # Authenticate on headers alone so unauthenticated clients never make us buffer a body.
    if not _verify_secret(b"", secret_header, token):
        raise _Reject(403)

    if len(content_lengths) != 1 or not content_lengths[0].isdigit():
        raise _Reject(400)
    length = int(content_lengths[0])
    if length <= 0:
        raise _Reject(400)
    if length > MAX_BODY_BYTES:
        raise _Reject(413)

    try:
        # Reads exactly `length` bytes; anything after is ignored (no pipelining).
        body = await reader.readexactly(length)
    except asyncio.IncompleteReadError:
        raise _Reject(400)

    try:
        update = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise _Reject(400)
    if not isinstance(update, dict):
        raise _Reject(400)
    return update


async def webhook_handler(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
    tg: "_TelegramLike", token: str,
) -> None:
    """Handle one incoming webhook request."""
    status = 500
    try:
        try:
            update = await asyncio.wait_for(_read_request(reader, token), REQUEST_DEADLINE_S)
        except _Reject as rej:
            status = rej.status
        except asyncio.TimeoutError:
            status = 408
        else:
            if len(_webhook_updates) >= MAX_PENDING_UPDATES:
                # Telegram retries non-2xx deliveries, so shedding load here is lossless.
                status = 503
            else:
                _webhook_updates.append(update)
                try:
                    webhook_wakeup().set()
                except RuntimeError:
                    pass
                status = 200
    except Exception as e:
        LOG.debug("webhook handler error: %s", type(e).__name__)
        status = 500
    try:
        writer.write(_response(status))
        await writer.drain()
    except Exception:
        pass
    finally:
        try:
            writer.close()
            if hasattr(writer, "wait_closed"):
                await writer.wait_closed()
        except Exception:
            pass


def drain_webhook_updates() -> list[dict]:
    """Return and clear pending webhook updates."""
    updates = list(_webhook_updates)
    _webhook_updates.clear()
    return updates


async def start_webhook_server(
    port: int, tg: "_TelegramLike", token: str,
    *, ready: asyncio.Future[None] | None = None,
) -> None:
    """Start a local HTTP server to receive Telegram webhook callbacks.

    `ready` (if given) is resolved once the socket is bound, or failed with
    the bind error, so the caller can verify startup.
    """
    try:
        server = await asyncio.start_server(
            lambda r, w: webhook_handler(r, w, tg, token),
            host="0.0.0.0", port=port, limit=MAX_HEADER_BYTES,
        )
    except Exception as err:
        if ready is not None and not ready.done():
            ready.set_exception(err)
        raise
    if ready is not None and not ready.done():
        ready.set_result(None)
    LOG.info("webhook server listening on port %d", port)
    async with server:
        await server.serve_forever()
