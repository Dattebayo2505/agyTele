"""Tests for src.core.daemon logging setup.

Separate from test_daemon.py because that module sets a file-level
pytest.mark.asyncio; these cases are synchronous.
"""
from __future__ import annotations


def test_logging_adds_rotating_handler_when_env_set(tmp_path, monkeypatch) -> None:
    """Windows has no logrotate and a Scheduled Task cannot redirect
    stdout, so the daemon rotates its own log when asked to."""
    import logging
    from logging.handlers import RotatingFileHandler

    from src.core.daemon import _configure_logging

    log_path = tmp_path / "bridge.log"
    monkeypatch.setenv("AGY_BRIDGE_LOG_FILE", str(log_path))
    root = logging.getLogger()
    original = list(root.handlers)
    try:
        _configure_logging()
        assert any(isinstance(h, RotatingFileHandler) for h in root.handlers)
        logging.getLogger("antigravity_telegram_bridge").info("hello")
        for h in root.handlers:
            h.flush()
        assert log_path.exists()
    finally:
        for h in list(root.handlers):
            if h not in original:
                h.close()
                root.removeHandler(h)


def test_logging_leaves_stdout_alone_when_env_unset(monkeypatch) -> None:
    """The systemd path must be untouched."""
    import logging
    from logging.handlers import RotatingFileHandler

    from src.core.daemon import _configure_logging

    monkeypatch.delenv("AGY_BRIDGE_LOG_FILE", raising=False)
    root = logging.getLogger()
    original = list(root.handlers)
    try:
        _configure_logging()
        assert not any(isinstance(h, RotatingFileHandler) for h in root.handlers)
    finally:
        for h in list(root.handlers):
            if h not in original:
                h.close()
                root.removeHandler(h)
