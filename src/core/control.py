"""Plugin-tool entry point: start | stop | status | logs | setup."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from src.core import platform_compat as compat
from src.core import run_marker
from src.core.telegram import sanitize_token

LOG_FILE = Path.home() / ".antigravity" / "bridge" / "logs" / "bridge.log"
DEFAULT_LOG_LINES = 50
MAX_LOG_LINES = 10000
SUBPROCESS_TIMEOUT_S = 10

# httpx logs full request URLs (bot token included) at INFO; keep it quiet
# for every caller of handle(), not only main().
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)


def _log_file() -> Path:
    override = os.environ.get("AGY_BRIDGE_LOG_FILE", "").strip()
    return Path(override).expanduser() if override else LOG_FILE


def _agy_bin() -> str:
    return os.environ.get("AGY_BIN", "").strip() or "agy"


def _run_check(cmd: list[str]) -> subprocess.CompletedProcess:
    try:
        extra = compat.no_window_kwargs()
    except Exception:
        extra = {}
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=SUBPROCESS_TIMEOUT_S,
        check=False,
        **extra,
    )


def _action_start() -> dict[str, Any]:
    ok, output = compat.service_start()
    return {"ok": ok, "output": output}


def _action_stop() -> dict[str, Any]:
    ok, output = compat.service_stop()
    if ok:
        # The service may be killed before it can clean up; this stop was deliberate.
        run_marker.clear_marker(run_marker.default_marker_path())
    return {"ok": ok, "output": output}


def _action_status() -> dict[str, Any]:
    ok, output = compat.service_status()
    return {"ok": ok, "output": output}


def _action_logs(lines: int = DEFAULT_LOG_LINES) -> dict[str, Any]:
    ok, output = compat.service_logs(lines, _log_file())
    return {"ok": ok, "output": output}


def _parse_lines(raw: Any) -> int:
    """Clamp the requested tail length; bad input falls back to the default."""
    if raw is None or isinstance(raw, bool):
        return DEFAULT_LOG_LINES
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_LOG_LINES
    return max(1, min(value, MAX_LOG_LINES))


def _cfg_path() -> Path:
    return Path(__file__).resolve().parents[2] / "config.json"


def _check_config(report: list[str]) -> Any:
    try:
        from src.core.config import load_config
        return load_config(_cfg_path())
    except Exception as err:
        report.append(f"✗ config error: {err}")
        return None


def _check_agy(report: list[str]) -> None:
    agy = _agy_bin()
    try:
        k = _run_check([agy, "--version"])
        if k.returncode == 0:
            report.append(f"✓ agy CLI: {k.stdout.strip()}")
        else:
            report.append(f"✗ agy --version failed: {k.stderr.strip()}")
    except FileNotFoundError:
        report.append("✗ agy CLI not on PATH" if agy == "agy" else f"✗ agy CLI not found at AGY_BIN={agy}")
    except subprocess.TimeoutExpired:
        report.append(f"✗ agy --version timed out after {SUBPROCESS_TIMEOUT_S}s")
    except OSError as err:
        report.append(f"✗ agy --version could not run: {err}")


def _check_uv(report: list[str]) -> None:
    # plugin.json invokes this tool via `uv run`, so uv must be on PATH in
    # whatever environment agy launches it from.
    try:
        res = _run_check(["uv", "--version"])
        if res.returncode == 0:
            report.append(f"✓ uv: {res.stdout.strip()}")
        else:
            report.append(f"✗ uv --version failed: {res.stderr.strip()}")
    except FileNotFoundError:
        report.append("✗ uv not on PATH — the bridge plugin tool cannot launch")
    except subprocess.TimeoutExpired:
        report.append(f"✗ uv --version timed out after {SUBPROCESS_TIMEOUT_S}s")
    except OSError as err:
        report.append(f"✗ uv --version could not run: {err}")


def _check_agy_auth(report: list[str]) -> None:
    # agy stores auth under ~/.gemini/antigravity-cli/. A lightweight proxy is
    # the presence of the app data dir plus an installation id.
    auth_dir = Path.home() / ".gemini" / "antigravity-cli"
    try:
        populated = auth_dir.is_dir() and any(auth_dir.iterdir())
    except OSError:
        populated = False
    if populated:
        report.append(f"✓ agy auth dir exists ({auth_dir})")
    elif auth_dir.exists():
        report.append(
            f"✗ agy auth dir at {auth_dir} is empty — run `agy` interactively once to log in"
        )
    else:
        report.append(
            f"✗ agy auth dir missing at {auth_dir} — run `agy` interactively once to log in"
        )


CLAUDE_ADAPTER_PACKAGE = "@agentclientprotocol/claude-agent-acp@0.115.0"


def _claude_adapter_path(cfg: Any) -> str | None:
    """Adapter on disk: CLAUDE_ACP_BIN, then claude.adapter_path, then PATH; None if missing."""
    claude_cfg = getattr(cfg, "claude", None)
    configured = (
        os.environ.get("CLAUDE_ACP_BIN", "").strip()
        or getattr(claude_cfg, "adapter_path", "")
        or "claude-agent-acp"
    )
    return shutil.which(configured)


def _check_claude_adapter(report: list[str], cfg: Any) -> None:
    """Informational only: agy chats work without the adapter, so this never adds a ✗ line."""
    path = _claude_adapter_path(cfg)
    if path:
        report.append(f"✓ claude-agent-acp: {path}")
    else:
        report.append(
            "• claude-agent-acp not found — Claude chats disabled "
            f"(npm install -g {CLAUDE_ADAPTER_PACKAGE})"
        )


def _check_telegram(report: list[str], bot_token: str) -> None:
    try:
        import httpx
        r = httpx.get(f"https://api.telegram.org/bot{bot_token}/getMe", timeout=10)
        d = r.json()
        if not isinstance(d, dict):
            report.append("✗ telegram check failed: unexpected response")
        elif d.get("ok"):
            result = d.get("result") if isinstance(d.get("result"), dict) else {}
            report.append(f"✓ telegram token valid (bot @{result.get('username')})")
        else:
            desc = sanitize_token(str(d.get("description")), bot_token)
            report.append(f"✗ telegram token rejected: {desc}")
    except Exception as err:
        report.append(f"✗ telegram check failed: {sanitize_token(str(err), bot_token)}")


def _action_setup() -> dict[str, Any]:
    report = [f"config: {_cfg_path()}"]
    cfg = _check_config(report)
    if cfg is None:
        return {"ok": False, "output": "\n".join(report)}
    _check_agy(report)
    _check_uv(report)
    _check_agy_auth(report)
    _check_claude_adapter(report, cfg)
    _check_telegram(report, cfg.telegram.bot_token)
    ok = not any(line.startswith("✗") for line in report)
    return {"ok": ok, "output": "\n".join(report)}


def handle(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"ok": False, "output": "payload must be a JSON object"}
    action = payload.get("action")
    handlers = {"start": _action_start, "stop": _action_stop,
                "status": _action_status, "setup": _action_setup}
    if action == "logs":
        return _action_logs(_parse_lines(payload.get("lines")))
    fn = handlers.get(action) if isinstance(action, str) else None
    if fn:
        return fn()
    return {"ok": False, "output": f"unknown action: {action!r}"}


def main() -> None:  # pragma: no cover
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as err:
        print(json.dumps({"ok": False, "output": f"invalid JSON: {err}"}))
        sys.exit(1)
    try:
        result = handle(payload)
    except Exception as err:
        # The plugin host expects JSON on stdout even when something breaks.
        result = {"ok": False, "output": f"internal error: {type(err).__name__}: {sanitize_token(str(err))}"}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
