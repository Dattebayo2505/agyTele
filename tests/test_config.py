"""Tests for src.core.config — load_config and validation."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.core.config import (
    AgyConfig,
    ClaudeConfig,
    Config,
    ConfigError,
    LauncherConfig,
    TelegramConfig,
    load_config,
)


def test_load_valid_config_returns_typed_dataclass(config_file: Path) -> None:
    cfg = load_config(config_file)
    assert isinstance(cfg, Config)
    assert isinstance(cfg.telegram, TelegramConfig)
    assert isinstance(cfg.agy, AgyConfig)
    assert cfg.telegram.bot_token == "1234:abcXYZ"
    assert cfg.telegram.allowed_user_ids == [99999999]
    assert cfg.telegram.allowed_chat_ids == []
    assert cfg.agy.default_workdir == "/tmp"
    assert cfg.agy.model == ""
    # BUG-RUN-01: legacy "code" is accepted and stored as agy's canonical "auto".
    assert cfg.agy.mode == "auto"


def test_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.json")


def test_invalid_json_raises(tmp_path: Path) -> None:
    p = tmp_path / "bad.json"
    p.write_text("{ not valid json")
    with pytest.raises(ConfigError, match="invalid JSON"):
        load_config(p)


def test_missing_bot_token_raises(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["telegram"]["bot_token"] = ""
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    with pytest.raises(ConfigError, match="telegram.bot_token"):
        load_config(p)


def test_empty_allowed_user_ids_raises(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["telegram"]["allowed_user_ids"] = []
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    with pytest.raises(ConfigError, match="allowed_user_ids"):
        load_config(p)


def test_non_int_allowed_user_id_raises(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["telegram"]["allowed_user_ids"] = ["not-an-int"]
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    with pytest.raises(ConfigError, match="must be integers"):
        load_config(p)


def test_agy_defaults_applied_when_missing(tmp_path: Path, sample_config_dict: dict) -> None:
    del sample_config_dict["agy"]
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    cfg = load_config(p)
    assert cfg.agy.default_workdir == ""
    assert cfg.agy.model == ""
    # BUG-RUN-01: legacy "code" is accepted and stored as agy's canonical "auto".
    assert cfg.agy.mode == "auto"


def test_invalid_mode_raises(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["agy"]["mode"] = "invalid"
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    with pytest.raises(ConfigError, match="agy.mode"):
        load_config(p)


def test_model_injection_rejected(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["agy"]["model"] = "--evil-flag"
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    with pytest.raises(ConfigError, match="agy.model"):
        load_config(p)


def test_load_config_env_token_override(tmp_path: Path, sample_config_dict: dict, monkeypatch) -> None:
    monkeypatch.setenv("AGY_TELEGRAM_BOT_TOKEN", "env-token-xyz")
    sample_config_dict["telegram"]["bot_token"] = "config-token"
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    cfg = load_config(p)
    assert cfg.telegram.bot_token == "env-token-xyz"


def test_load_config_systemd_credential_override(tmp_path: Path, sample_config_dict: dict, monkeypatch) -> None:
    cred_dir = tmp_path / "creds"
    cred_dir.mkdir()
    token_file = cred_dir / "tg_bot_token"
    token_file.write_text("systemd-cred-token")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(cred_dir))
    monkeypatch.setenv("AGY_TELEGRAM_BOT_TOKEN", "env-token")
    sample_config_dict["telegram"]["bot_token"] = "config-token"
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    cfg = load_config(p)
    assert cfg.telegram.bot_token == "systemd-cred-token"

def test_load_config_reads_non_ascii_as_utf8(tmp_path, sample_config_dict) -> None:
    """A locale-default read (cp1252 on Windows) mangles or rejects this."""
    import json

    from src.core.config import load_config

    sample_config_dict["agy"]["default_workdir"] = "C:/Projets/café/naïve"
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict, ensure_ascii=False), encoding="utf-8")
    cfg = load_config(p)
    assert cfg.agy.default_workdir == "C:/Projets/café/naïve"

def test_language_defaults_to_english(config_file) -> None:
    from src.core.config import load_config

    assert load_config(config_file).language == "en"


def test_language_rejects_ru(tmp_path, sample_config_dict) -> None:
    """Only English ships, so a config still set to "ru" must fail loudly."""
    import json

    import pytest as _pytest

    from src.core.config import ConfigError, load_config

    sample_config_dict["language"] = "ru"
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict), encoding="utf-8")
    with _pytest.raises(ConfigError, match="language must be one of"):
        load_config(p)


def test_language_rejects_unknown_code(tmp_path, sample_config_dict) -> None:
    import json

    import pytest as _pytest

    from src.core.config import ConfigError, load_config

    sample_config_dict["language"] = "klingon"
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict), encoding="utf-8")
    with _pytest.raises(ConfigError, match="language must be one of"):
        load_config(p)


def _write(tmp_path: Path, payload: object) -> Path:
    p = tmp_path / "config.json"
    p.write_text(json.dumps(payload), encoding="utf-8")
    return p


@pytest.mark.parametrize("mode,expected", [
    ("code", "auto"), ("auto", "auto"), ("accept-edits", "accept-edits"),
    ("plan", "plan"), ("Plan", "plan"), ("", "auto"),
])
def test_mode_values_normalized(tmp_path: Path, sample_config_dict: dict, mode: str, expected: str) -> None:
    sample_config_dict["agy"]["mode"] = mode
    assert load_config(_write(tmp_path, sample_config_dict)).agy.mode == expected


@pytest.mark.parametrize("payload", [[], None, "str", 42])
def test_non_dict_root_raises(tmp_path: Path, payload: object) -> None:
    with pytest.raises(ConfigError, match="root"):
        load_config(_write(tmp_path, payload))


@pytest.mark.parametrize("section,value", [
    ("telegram", "bad"), ("telegram", []), ("agy", []), ("agy", "x"), ("agy", 1),
])
def test_non_dict_sections_raise(tmp_path: Path, sample_config_dict: dict, section: str, value: object) -> None:
    sample_config_dict[section] = value
    with pytest.raises(ConfigError, match=section):
        load_config(_write(tmp_path, sample_config_dict))


def test_bool_ids_rejected(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["telegram"]["allowed_user_ids"] = [True]
    with pytest.raises(ConfigError, match="allowed_user_ids"):
        load_config(_write(tmp_path, sample_config_dict))


@pytest.mark.parametrize("value", [False, True, 0, "x", {}])
def test_allowed_chat_ids_must_be_a_list(tmp_path: Path, sample_config_dict: dict, value: object) -> None:
    sample_config_dict["telegram"]["allowed_chat_ids"] = value
    with pytest.raises(ConfigError, match="allowed_chat_ids"):
        load_config(_write(tmp_path, sample_config_dict))


@pytest.mark.parametrize("key", ["model", "chats_root", "default_workdir"])
@pytest.mark.parametrize("value", [123, True, ["a"]])
def test_non_string_agy_fields_rejected(tmp_path: Path, sample_config_dict: dict, key: str, value: object) -> None:
    sample_config_dict["agy"][key] = value
    with pytest.raises(ConfigError, match=f"agy.{key}"):
        load_config(_write(tmp_path, sample_config_dict))


def test_bad_utf8_raises_config_error(tmp_path: Path) -> None:
    p = tmp_path / "config.json"
    p.write_bytes(b'{"telegram": {"bot_token": "\xff\xfe"}}')
    with pytest.raises(ConfigError, match="UTF-8"):
        load_config(p)


def test_non_string_bot_token_rejected(tmp_path: Path, sample_config_dict: dict, monkeypatch) -> None:
    monkeypatch.delenv("AGY_TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("CREDENTIALS_DIRECTORY", raising=False)
    sample_config_dict["telegram"]["bot_token"] = 12345
    with pytest.raises(ConfigError, match="bot_token"):
        load_config(_write(tmp_path, sample_config_dict))


def test_agent_defaults_to_agy(config_file: Path) -> None:
    cfg = load_config(config_file)
    assert cfg.agent == "agy"
    assert cfg.claude == ClaudeConfig()


def test_unknown_agent_rejected(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["agent"] = "gpt"
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    with pytest.raises(ConfigError, match="agent must be one of"):
        load_config(p)


def test_claude_section_parsed(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["agent"] = "claude"
    sample_config_dict["claude"] = {"adapter_path": "C:/x/claude-agent-acp.cmd", "model": "sonnet"}
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    cfg = load_config(p)
    assert cfg.agent == "claude"
    assert cfg.claude == ClaudeConfig(adapter_path="C:/x/claude-agent-acp.cmd", model="sonnet")


def test_claude_model_rejects_leading_dash(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["claude"] = {"model": "--evil"}
    p = tmp_path / "config.json"
    p.write_text(json.dumps(sample_config_dict))
    with pytest.raises(ConfigError, match="claude.model"):
        load_config(p)


def test_launcher_defaults_when_section_absent(tmp_path: Path, sample_config_dict: dict) -> None:
    cfg = load_config(_write(tmp_path, sample_config_dict))
    assert cfg.launcher == LauncherConfig(enabled=True, claude_path="", max_sessions=5)


def test_launcher_section_parsed(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["launcher"] = {"enabled": False, "claude_path": "C:/c/claude.exe", "max_sessions": 3}
    cfg = load_config(_write(tmp_path, sample_config_dict))
    assert cfg.launcher == LauncherConfig(False, "C:/c/claude.exe", 3)


@pytest.mark.parametrize("bad", [0, 21, "5", True, None])
def test_launcher_max_sessions_validated(tmp_path: Path, sample_config_dict: dict, bad: object) -> None:
    sample_config_dict["launcher"] = {"max_sessions": bad}
    with pytest.raises(ConfigError, match="launcher.max_sessions"):
        load_config(_write(tmp_path, sample_config_dict))


def test_launcher_enabled_must_be_bool(tmp_path: Path, sample_config_dict: dict) -> None:
    sample_config_dict["launcher"] = {"enabled": "yes"}
    with pytest.raises(ConfigError, match="launcher.enabled"):
        load_config(_write(tmp_path, sample_config_dict))
