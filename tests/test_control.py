"""Tests for src.core.control — plugin tool entry point."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.core.control import handle


def _run_handle(action: str, **extra: object) -> dict:
    payload = {"action": action, **extra}
    return handle(payload)


# Service control is platform-specific, so these exercise each backend
# directly rather than through handle(). That keeps the systemd commands
# under test on Windows and the schtasks commands under test on Linux —
# neither backend is only verified on its own host.


def _fake_run(calls: list[list[str]], stdout: str = "", rc: int = 0):
    def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr="")

    return run


def test_posix_start_invokes_systemctl_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _posix

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls, "active\n"))
    ok, _out = _posix.service_start()
    assert ok is True
    assert calls == [["systemctl", "--user", "start", "antigravity-telegram-bridge.service"]]


def test_posix_stop_invokes_systemctl_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _posix

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls))
    ok, _out = _posix.service_stop()
    assert ok is True
    assert calls == [["systemctl", "--user", "stop", "antigravity-telegram-bridge.service"]]


def test_posix_status_returns_systemctl_output(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _posix

    calls: list[list[str]] = []
    monkeypatch.setattr(
        subprocess, "run", _fake_run(calls, "Active: active (running)\n")
    )
    _ok, out = _posix.service_status()
    assert "Active: active (running)" in out


def test_posix_status_treats_inactive_exit_3_as_a_valid_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """systemctl exits 3 for 'unit not active' — an answer, not an error."""
    from src.core.platform_compat import _posix

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls, "inactive\n", rc=3))
    ok, _out = _posix.service_status()
    assert ok is True


def test_windows_start_invokes_schtasks_run(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _windows

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls))
    ok, _out = _windows.service_start()
    assert ok is True
    assert calls == [
        ["schtasks", "/Change", "/TN", "AntigravityTelegramBridge", "/ENABLE"],
        ["schtasks", "/Run", "/TN", "AntigravityTelegramBridge"],
    ]


def test_windows_stop_invokes_schtasks_end(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core.platform_compat import _windows

    calls: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(calls))
    ok, _out = _windows.service_stop()
    assert ok is True
    assert calls == [
        ["schtasks", "/Change", "/TN", "AntigravityTelegramBridge", "/DISABLE"],
        ["schtasks", "/End", "/TN", "AntigravityTelegramBridge"],
    ]


def test_handle_start_delegates_to_the_active_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """handle() must not carry platform logic of its own."""
    from src.core import control

    monkeypatch.setattr(control.compat, "service_start", lambda: (True, "started"))
    assert _run_handle("start") == {"ok": True, "output": "started"}


def test_logs_tails_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log_file = tmp_path / "bridge.log"
    log_file.write_text("\n".join(f"line {i}" for i in range(100)) + "\n")
    monkeypatch.delenv("AGY_BRIDGE_LOG_FILE", raising=False)
    monkeypatch.setattr("src.core.control.LOG_FILE", log_file)
    result = _run_handle("logs", lines=5)
    assert result["ok"] is True
    out_lines = result["output"].splitlines()
    assert len(out_lines) == 5
    assert out_lines[-1] == "line 99"


def test_posix_logs_fallback_to_journalctl_when_file_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.core.platform_compat import _posix

    captured: list[list[str]] = []
    monkeypatch.setattr(subprocess, "run", _fake_run(captured, "from journal\n"))
    ok, out = _posix.service_logs(10, tmp_path / "missing.log")
    assert ok is True
    assert "from journal" in out
    assert any("journalctl" in c[0] for c in captured)


def test_windows_logs_report_missing_file_without_a_journal_fallback(
    tmp_path: Path,
) -> None:
    """Windows has no journalctl — the log file is the only source."""
    from src.core.platform_compat import _windows

    ok, out = _windows.service_logs(10, tmp_path / "missing.log")
    assert ok is False
    assert "no log file" in out


def test_unknown_action_returns_error() -> None:
    result = _run_handle("nuke")
    assert result["ok"] is False
    assert "unknown action" in result["output"].lower()


def test_setup_reports_missing_agy_binary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """When `agy` is not on PATH, setup reports it gracefully (no crash)."""
    import src.core.control as control_mod

    tmp_cfg = tmp_path / "config.json"
    tmp_cfg.write_text(
        '{"telegram": {"bot_token": "12345:abc", "allowed_user_ids": [42]}, '
        '"agy": {"mode": "code"}}'
    )
    monkeypatch.setattr(control_mod, "_cfg_path", lambda: tmp_cfg)

    original = subprocess.run

    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess:
        if isinstance(cmd, list) and cmd and cmd[0] == "agy":
            raise FileNotFoundError("[Errno 2] No such file: 'agy'")
        return original(cmd, **kw)

    monkeypatch.setattr(subprocess, "run", fake_run)

    import httpx

    class _FakeResp:
        def json(self) -> dict:
            return {"ok": True, "result": {"username": "test_bot"}}

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _FakeResp())

    result = control_mod.handle({"action": "setup"})
    assert "agy CLI not on PATH" in result["output"]
    assert result["ok"] is False

def test_setup_report_includes_uv_check() -> None:
    """The extension manifest invokes the tool via `uv run`, so a missing
    uv is a real failure mode the self-test must name."""
    from src.core import control

    report: list[str] = []
    control._check_uv(report)
    assert any("uv" in line for line in report)


# --- BUG-CTL-01 -------------------------------------------------------

def test_check_telegram_redacts_token_on_connect_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from src.core import control

    token = "123456:SUPER_SECRET_TOKEN_VALUE"

    def boom(url: str, **_: object) -> None:
        raise httpx.ConnectError(f"Connection refused for {url}")

    monkeypatch.setattr(httpx, "get", boom)
    report: list[str] = []
    control._check_telegram(report, token)
    joined = "\n".join(report)
    assert "telegram check failed" in joined
    assert token not in joined
    assert "SUPER_SECRET" not in joined
    assert "<REDACTED>" in joined


def test_handle_rejects_non_dict_payload() -> None:
    for bad in ([], "logs", 5, None):
        result = handle(bad)  # type: ignore[arg-type]
        assert result["ok"] is False
        assert "json object" in result["output"].lower()


def test_logs_negative_lines_clamps_to_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_file = tmp_path / "bridge.log"
    log_file.write_text("\n".join(f"line {i}" for i in range(100)) + "\n")
    monkeypatch.delenv("AGY_BRIDGE_LOG_FILE", raising=False)
    monkeypatch.setattr("src.core.control.LOG_FILE", log_file)
    result = handle({"action": "logs", "lines": -5})
    assert result["ok"] is True
    assert result["output"].splitlines() == ["line 99"]


def test_logs_non_numeric_lines_uses_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_file = tmp_path / "bridge.log"
    log_file.write_text("\n".join(f"line {i}" for i in range(100)) + "\n")
    monkeypatch.delenv("AGY_BRIDGE_LOG_FILE", raising=False)
    monkeypatch.setattr("src.core.control.LOG_FILE", log_file)
    result = handle({"action": "logs", "lines": "bad"})
    assert result["ok"] is True
    assert len(result["output"].splitlines()) == 50


def test_parse_lines_clamps_upper_bound_and_rejects_bool() -> None:
    from src.core.control import MAX_LOG_LINES, _parse_lines

    assert _parse_lines(10**9) == MAX_LOG_LINES
    assert _parse_lines(True) == 50
    assert _parse_lines("7") == 7
    assert _parse_lines(None) == 50


def test_logs_honors_log_file_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    custom = tmp_path / "custom.log"
    custom.write_text("from env override\n")
    monkeypatch.setattr("src.core.control.LOG_FILE", tmp_path / "missing.log")
    monkeypatch.setenv("AGY_BRIDGE_LOG_FILE", str(custom))
    result = handle({"action": "logs", "lines": 5})
    assert result["ok"] is True
    assert "from env override" in result["output"]


def test_check_agy_honors_agy_bin_and_bounds_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.core import control

    seen: list[tuple[list[str], dict]] = []

    def fake_run(cmd: list[str], **kw: object) -> subprocess.CompletedProcess:
        seen.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, stdout="1.5.25\n", stderr="")

    monkeypatch.setenv("AGY_BIN", "/opt/agy/bin/agy")
    monkeypatch.setattr(subprocess, "run", fake_run)
    report: list[str] = []
    control._check_agy(report)
    assert seen[0][0] == ["/opt/agy/bin/agy", "--version"]
    kw = seen[0][1]
    assert kw["timeout"] == 10
    assert kw["encoding"] == "utf-8"
    assert kw["errors"] == "replace"
    assert report == ["✓ agy CLI: 1.5.25"]


def test_check_agy_reports_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.core import control

    def slow(cmd: list[str], **kw: object) -> subprocess.CompletedProcess:
        raise subprocess.TimeoutExpired(cmd, 10)

    monkeypatch.delenv("AGY_BIN", raising=False)
    monkeypatch.setattr(subprocess, "run", slow)
    report: list[str] = []
    control._check_agy(report)
    assert report and report[0].startswith("✗") and "timed out" in report[0]


def test_setup_output_never_contains_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import httpx
    import json
    import src.core.control as control_mod

    token = "987654:SETUP_SECRET_TOKEN"
    tmp_cfg = tmp_path / "config.json"
    tmp_cfg.write_text(json.dumps({"telegram": {"bot_token": token, "allowed_user_ids": [42]}}))
    monkeypatch.setattr(control_mod, "_cfg_path", lambda: tmp_cfg)
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr=""),
    )

    def boom(url: str, **_: object) -> None:
        raise httpx.ConnectError(f"failed {url}")

    monkeypatch.setattr(httpx, "get", boom)
    result = control_mod.handle({"action": "setup"})
    assert token not in json.dumps(result)


def test_doctor_reports_missing_adapter_without_failing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import httpx

    import src.core.control as control_mod

    tmp_cfg = tmp_path / "config.json"
    tmp_cfg.write_text('{"telegram": {"bot_token": "12345:abc", "allowed_user_ids": [42]}}')
    monkeypatch.setattr(control_mod, "_cfg_path", lambda: tmp_cfg)
    for check in ("_check_agy", "_check_uv", "_check_agy_auth"):
        monkeypatch.setattr(control_mod, check, lambda report: None)
    monkeypatch.delenv("CLAUDE_ACP_BIN", raising=False)
    monkeypatch.setattr(control_mod.shutil, "which", lambda name: None)

    class _FakeResp:
        def json(self) -> dict:
            return {"ok": True, "result": {"username": "test_bot"}}

    monkeypatch.setattr(httpx, "get", lambda *a, **kw: _FakeResp())

    result = control_mod.handle({"action": "setup"})
    assert "claude-agent-acp not found" in result["output"]
    assert result["ok"] is True


def test_doctor_finds_adapter_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import src.core.control as control_mod

    monkeypatch.setenv("CLAUDE_ACP_BIN", "C:/x/claude-agent-acp.cmd")
    monkeypatch.setattr(control_mod.shutil, "which", lambda name: name if name.startswith("C:/x/") else None)
    report: list[str] = []
    control_mod._check_claude_adapter(report, None)
    assert report == ["✓ claude-agent-acp: C:/x/claude-agent-acp.cmd"]
