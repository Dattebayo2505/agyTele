"""Loader and validator for config.json."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.core.options import (
    ACCEPTED_MODES,
    AGENT_NAMES,
    DEFAULT_PERMISSION_TIMEOUT,
    is_valid_duration,
    normalize_mode,
)
from src.core.strings import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES


class ConfigError(Exception):
    """Raised when config.json is missing, malformed, or fails validation."""


_MODEL_RE = re.compile(r"^[a-zA-Z0-9._][a-zA-Z0-9._\-]*$")
# "acp": persistent `agy acp` client (default); "print": one `agy -p` process per turn.
BACKENDS: tuple[str, ...] = ("acp", "print")


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str
    allowed_user_ids: list[int]
    allowed_chat_ids: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class AgyConfig:
    chats_root: str = ""
    default_workdir: str = ""
    model: str = ""
    mode: str = "auto"  # "auto" | "accept-edits" | "plan" | "ask"; legacy "code" loads as "auto"
    backend: str = "acp"  # see BACKENDS
    permission_timeout: str = DEFAULT_PERMISSION_TIMEOUT  # auto-deny unanswered ACP approvals


@dataclass(frozen=True)
class ClaudeConfig:
    adapter_path: str = ""  # "" → find claude-agent-acp on PATH
    model: str = ""


@dataclass(frozen=True)
class LauncherConfig:
    enabled: bool = True
    claude_path: str = ""  # "" → find claude on PATH
    max_sessions: int = 5  # running background sessions allowed, 1-20


@dataclass(frozen=True)
class IdleConfig:
    after_minutes: int = 30  # quiet minutes before an idle notice; 0 turns notices off
    stop_after_minutes: int = 120  # quiet minutes before the session is stopped; 0 turns auto-stop off

    @property
    def active(self) -> bool:
        """Whether the daemon needs its idle loop at all."""
        return self.after_minutes > 0 or self.stop_after_minutes > 0


@dataclass(frozen=True)
class Config:
    telegram: TelegramConfig
    agy: AgyConfig
    language: str = DEFAULT_LANGUAGE  # UI language; see src/strings.py
    agent: str = "agy"  # default agent for new chats; one of AGENT_NAMES
    claude: ClaudeConfig = field(default_factory=ClaudeConfig)
    launcher: LauncherConfig = field(default_factory=LauncherConfig)
    idle: IdleConfig = field(default_factory=IdleConfig)


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    """A config sub-object; absent/null means empty, any other non-dict is an error."""
    val = raw.get(name)
    if val is None:
        return {}
    if not isinstance(val, dict):
        raise ConfigError(f"{name} must be a JSON object")
    return val


def _opt_str(section: dict[str, Any], key: str, prefix: str) -> str:
    """An optional string field; numbers/bools are rejected instead of coerced."""
    val = section.get(key)
    if val is None:
        return ""
    if not isinstance(val, str):
        raise ConfigError(f"{prefix}.{key} must be a string")
    return val


def _launcher(raw: dict[str, Any]) -> LauncherConfig:
    sec = _section(raw, "launcher")
    enabled = sec.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ConfigError("launcher.enabled must be true or false")
    max_sessions = sec.get("max_sessions", 5)
    # bool is an int subclass, so it must be rejected explicitly.
    if isinstance(max_sessions, bool) or not isinstance(max_sessions, int) or not 1 <= max_sessions <= 20:
        raise ConfigError("launcher.max_sessions must be an integer from 1 to 20")
    return LauncherConfig(
        enabled=enabled,
        claude_path=_opt_str(sec, "claude_path", "launcher"),
        max_sessions=max_sessions,
    )


def _minutes(sec: dict[str, Any], key: str, default: int, most: int) -> int:
    val = sec.get(key, default)
    # bool is an int subclass, so it must be rejected explicitly.
    if isinstance(val, bool) or not isinstance(val, int) or not 0 <= val <= most:
        raise ConfigError(f"idle.{key} must be an integer from 0 to {most}")
    return val


def _idle(raw: dict[str, Any]) -> IdleConfig:
    sec = _section(raw, "idle")
    return IdleConfig(
        after_minutes=_minutes(sec, "after_minutes", 30, 1440),
        stop_after_minutes=_minutes(sec, "stop_after_minutes", 120, 10080),
    )


def _model(section: dict[str, Any], prefix: str) -> str:
    model = _opt_str(section, "model", prefix)
    if model and not _MODEL_RE.match(model):
        raise ConfigError(
            f"{prefix}.model must match ^[a-zA-Z0-9._][a-zA-Z0-9._-]*$ "
            "(no leading dash, no spaces) to be argv-safe"
        )
    return model


def load_config(path: Path) -> Config:
    if not path.exists():
        raise ConfigError(f"config not found at {path}")

    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} is not valid UTF-8") from exc
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {type(exc).__name__}") from exc
    if not isinstance(raw, dict):
        raise ConfigError("config root must be a JSON object")

    tg_raw = _section(raw, "telegram")
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    bot_token = ""
    if cred_dir:
        token_file = Path(cred_dir) / "tg_bot_token"
        if token_file.exists():
            try:
                bot_token = token_file.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeDecodeError) as exc:
                raise ConfigError(f"cannot read systemd credential tg_bot_token: {type(exc).__name__}") from None
            
    if not bot_token:
        bot_token = os.environ.get("AGY_TELEGRAM_BOT_TOKEN") or ""
        
    if not bot_token:
        bot_token = tg_raw.get("bot_token", "")
        if bot_token is None:
            bot_token = ""
        
    if not isinstance(bot_token, str) or not bot_token:
        raise ConfigError("telegram.bot_token must be a non-empty string")

    allowed_user_ids = tg_raw.get("allowed_user_ids", [])
    if not isinstance(allowed_user_ids, list) or not allowed_user_ids:
        raise ConfigError(
            "telegram.allowed_user_ids must be a non-empty list (default-deny)"
        )
    if not all(isinstance(x, int) and not isinstance(x, bool) for x in allowed_user_ids):
        raise ConfigError("telegram.allowed_user_ids entries must be integers")

    allowed_chat_ids = tg_raw.get("allowed_chat_ids", [])
    if allowed_chat_ids is None:
        allowed_chat_ids = []
    if not isinstance(allowed_chat_ids, list) or not all(
        isinstance(x, int) and not isinstance(x, bool) for x in allowed_chat_ids
    ):
        raise ConfigError("telegram.allowed_chat_ids must be a list of integers")

    a_raw = _section(raw, "agy")

    model = _model(a_raw, "agy")

    raw_mode = a_raw.get("mode")
    if raw_mode is None:
        raw_mode = "auto"
    mode = normalize_mode(raw_mode)
    if mode is None:
        raise ConfigError(
            f"agy.mode must be one of {sorted(ACCEPTED_MODES)}, got {raw_mode!r}"
        )
    # "" means "agy default", which the bridge pins to auto for deterministic argv.
    mode = mode or "auto"

    backend = a_raw.get("backend")
    if backend is None:
        backend = "acp"
    if not isinstance(backend, str) or backend.strip().lower() not in BACKENDS:
        raise ConfigError(f"agy.backend must be one of {list(BACKENDS)}, got {backend!r}")
    backend = backend.strip().lower()

    permission_timeout = _opt_str(a_raw, "permission_timeout", "agy") or DEFAULT_PERMISSION_TIMEOUT
    if not is_valid_duration(permission_timeout):
        raise ConfigError(
            "agy.permission_timeout must be a duration like 5m, 90s or 0 (wait for the turn timeout)"
        )

    language = raw.get("language")
    if language is None:
        language = DEFAULT_LANGUAGE
    if not isinstance(language, str) or language not in SUPPORTED_LANGUAGES:
        raise ConfigError(
            f"language must be one of {sorted(SUPPORTED_LANGUAGES)}, got {language!r}"
        )

    agent = raw.get("agent")
    if agent is None:
        agent = "agy"
    if not isinstance(agent, str) or agent not in AGENT_NAMES:
        raise ConfigError(f"agent must be one of {list(AGENT_NAMES)}, got {agent!r}")

    c_raw = _section(raw, "claude")
    claude = ClaudeConfig(
        adapter_path=_opt_str(c_raw, "adapter_path", "claude"),
        model=_model(c_raw, "claude"),
    )

    return Config(
        language=language,
        agent=agent,
        claude=claude,
        launcher=_launcher(raw),
        idle=_idle(raw),
        telegram=TelegramConfig(
            bot_token=bot_token,
            allowed_user_ids=list(allowed_user_ids),
            allowed_chat_ids=list(allowed_chat_ids),
        ),
        agy=AgyConfig(
            chats_root=_opt_str(a_raw, "chats_root", "agy"),
            default_workdir=_opt_str(a_raw, "default_workdir", "agy"),
            model=model,
            mode=mode,
            backend=backend,
            permission_timeout=permission_timeout,
        ),
    )
