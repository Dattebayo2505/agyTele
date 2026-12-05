"""HTTP health/metrics endpoint — zero-dependency asyncio server."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time

from src.core import platform_compat as compat

LOG = logging.getLogger("antigravity_telegram_bridge")

DEFAULT_HEALTH_PORT = 9100
# 768 MiB — healthy state is 20–100MB.
DEFAULT_MEMORY_LIMIT_BYTES = 805_306_368
# Bounds on what a client may send before we answer; the endpoint is local
# and tiny, so anything larger is a broken or hostile client.
MAX_HEADER_LINES = 100
REQUEST_TIMEOUT_S = 5.0


def _env_int(name: str, default: int, *, lo: int, hi: int) -> int:
    """Parse an integer env var, falling back to `default` when invalid."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        val = int(raw.strip())
    except ValueError:
        LOG.warning("ignoring invalid %s (not an integer)", name)
        return default
    if not lo <= val <= hi:
        LOG.warning("ignoring out-of-range %s", name)
        return default
    return val


HEALTH_HOST = "127.0.0.1"
HEALTH_PORT = _env_int("AGY_BRIDGE_HEALTH_PORT", DEFAULT_HEALTH_PORT, lo=0, hi=65535)
# Self-restart if resident memory exceeds this threshold (bytes).
MEMORY_LIMIT_BYTES = _env_int(
    "AGY_BRIDGE_MEMORY_LIMIT", DEFAULT_MEMORY_LIMIT_BYTES, lo=1, hi=1 << 50
)
_started = time.time()
_turns_total = 0
_errors_total = 0
_turn_latencies: list[float] = []


def record_turn() -> None:
    global _turns_total
    _turns_total += 1


def record_error() -> None:
    global _errors_total
    _errors_total += 1


def record_latency(ms: float) -> None:
    _turn_latencies.append(ms)
    # Rotate at 100 entries — retain recent history without unbounded growth
    if len(_turn_latencies) > 100:
        _turn_latencies[:50] = []


def _read_rss_bytes() -> int:
    """Resident memory in bytes (0 when the platform cannot report it)."""
    return compat.read_rss_bytes()


def memory_healthy() -> bool:
    """True if resident memory is below the self-restart threshold."""
    rss = _read_rss_bytes()
    return rss < MEMORY_LIMIT_BYTES


def _health_body() -> bytes:
    rss = _read_rss_bytes()
    return json.dumps({
        "status": "ok",
        "uptime_seconds": time.time() - _started,
        "turns_total": _turns_total,
        "errors_total": _errors_total,
        "memory_rss_bytes": rss,
        "memory_limit_bytes": MEMORY_LIMIT_BYTES,
        "memory_healthy": rss < MEMORY_LIMIT_BYTES,
    }).encode()


def _metrics_body() -> bytes:
    p = "antigravity_bridge"
    lines = [
        f"# HELP {p}_turns_total Total turns processed",
        f"# TYPE {p}_turns_total counter",
        f"{p}_turns_total {_turns_total}",
        f"# HELP {p}_errors_total Total turn errors",
        f"# TYPE {p}_errors_total counter",
        f"{p}_errors_total {_errors_total}",
        f"# HELP {p}_uptime_seconds Daemon uptime",
        f"# TYPE {p}_uptime_seconds gauge",
        f"{p}_uptime_seconds {time.time() - _started:.1f}",
        f"# HELP {p}_active 1 if daemon is running",
        f"# TYPE {p}_active gauge",
        f"{p}_active 1",
    ]
    if _turn_latencies:
        avg = sum(_turn_latencies) / len(_turn_latencies)
        lines.extend([
            f"# HELP {p}_turn_latency_ms_avg Average turn latency",
            f"# TYPE {p}_turn_latency_ms_avg gauge",
            f"{p}_turn_latency_ms_avg {avg:.0f}",
        ])
    return "\n".join(lines).encode() + b"\n"


_REASONS = {200: "OK", 400: "Bad Request", 404: "Not Found",
            405: "Method Not Allowed", 431: "Request Header Fields Too Large"}


def _route(method: str, target: str) -> tuple[int, bytes, str]:
    path = target.split("?", 1)[0].split("#", 1)[0] or "/"
    if path not in ("/", "/health", "/metrics"):
        return 404, b'{"error":"not found"}', "application/json"
    if method not in ("GET", "HEAD"):
        return 405, b'{"error":"method not allowed"}', "application/json"
    if path == "/metrics":
        return 200, _metrics_body(), "text/plain; version=0.0.4"
    return 200, _health_body(), "application/json"


async def _handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        try:
            req = (await asyncio.wait_for(reader.readuntil(b"\r\n"), REQUEST_TIMEOUT_S)).decode(
                "latin-1"
            )
        except (asyncio.TimeoutError, ValueError, asyncio.IncompleteReadError, ConnectionError, OSError):
            return

        parts = req.split()
        status: int
        if len(parts) < 2:
            status, body, ct = 400, b'{"error":"bad request"}', "application/json"
            method = "GET"
        else:
            method = parts[0].upper()
            status, body, ct = _route(method, parts[1])

        # Drain at most MAX_HEADER_LINES headers so a client can't hold us forever.
        try:
            for _ in range(MAX_HEADER_LINES + 1):
                line = await asyncio.wait_for(reader.readuntil(b"\r\n"), REQUEST_TIMEOUT_S)
                if line in (b"\r\n", b""):
                    break
            else:
                status, body, ct = 431, b'{"error":"too many headers"}', "application/json"
        except (asyncio.TimeoutError, ValueError, asyncio.IncompleteReadError, ConnectionError, OSError):
            pass

        head = (f"HTTP/1.1 {status} {_REASONS.get(status, 'Error')}\r\nContent-Type: {ct}\r\n"
                f"Content-Length: {len(body)}\r\nConnection: close\r\n")
        if status == 405:
            head += "Allow: GET, HEAD\r\n"
        payload = (head + "\r\n").encode()
        if method != "HEAD":
            payload += body
        writer.write(payload)
        await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        try:
            writer.close()
            await writer.wait_closed()
        except (ConnectionError, OSError):
            pass


_handle_client = _handler


async def start_server(host: str = HEALTH_HOST, port: int = HEALTH_PORT) -> asyncio.AbstractServer:
    return await asyncio.start_server(_handler, host, port)
