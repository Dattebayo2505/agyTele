"""Shared pytest fixtures."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def sample_config_dict() -> dict[str, Any]:
    """A valid config.json structure used across tests."""
    return {
        "telegram": {
            "bot_token": "1234:abcXYZ",
            "allowed_user_ids": [99999999],
            "allowed_chat_ids": [],
        },
        "agy": {
            "chats_root": "",
            "default_workdir": "/tmp",
            "model": "",
            "mode": "code",
        },
    }


@pytest.fixture
def config_file(tmp_path: Path, sample_config_dict: dict[str, Any]) -> Path:
    """Write sample_config_dict to a temp config.json and return the path."""
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    return p


@pytest.fixture(autouse=True)
def _isolated_memory_dir(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep OKF memory writes out of the real home directory in every test."""
    monkeypatch.setenv("AGY_BRIDGE_MEMORY_DIR", str(tmp_path_factory.mktemp("okf_memory")))


@pytest.fixture(autouse=True)
def _agy_agent_registry():
    """Core resolves agents through the registry; every test gets a fresh default agy."""
    from src.agents import registry
    from src.agents.agy.agent import AgyAgent

    registry.reset()
    registry.install({"agy": AgyAgent("agy")})
    yield
    registry.reset()
