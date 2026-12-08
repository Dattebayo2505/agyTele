"""Which coding agents are installed, and which one serves a chat.

Core resolves agents only through this module, so it never imports a concrete
backend (`src.agents.agy`, `src.agents.claude`).
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.agents.base import Agent
    from src.core.config import Config
    from src.core.state import ChatState

_AGENTS: dict[str, Agent] = {}


def install(agents: Mapping[str, Agent]) -> None:
    """Register agents by name, replacing any with the same name."""
    _AGENTS.update(agents)


def get(name: str) -> Agent:
    """The installed agent called `name`; KeyError if there is none."""
    return _AGENTS[name]


def agent_for(cs: ChatState, cfg: Config) -> Agent:
    """The chat's agent if installed, else the config's default, else agy.

    The fallbacks cover a chat that hasn't picked an agent yet and Claude
    configured but not built.
    """
    return _AGENTS.get(cs.agent) or _AGENTS.get(getattr(cfg, "agent", "")) or get("agy")


def all_agents() -> list[Agent]:
    return list(_AGENTS.values())


def reset() -> None:
    _AGENTS.clear()


def default_agents(
    agy_path: str, *, chats_root: Path | None = None, cfg: Config | None = None
) -> dict[str, Agent]:
    """The daemon's agents, built here so core never imports a concrete backend.

    Claude's adapter path: `CLAUDE_ACP_BIN`, else `cfg.claude.adapter_path`, else
    the default command name. Building it is cheap; the adapter starts on first use.
    """
    from src.agents.agy.agent import AgyAgent  # lazy: agy imports core modules
    from src.agents.claude.agent import ClaudeAgent
    from src.agents.claude.options import DEFAULT_ADAPTER

    claude_cfg = getattr(cfg, "claude", None)
    adapter = (os.environ.get("CLAUDE_ACP_BIN")
               or getattr(claude_cfg, "adapter_path", "") or DEFAULT_ADAPTER)
    return {
        "agy": AgyAgent(agy_path, chats_root=chats_root),
        "claude": ClaudeAgent(adapter, chats_root=chats_root),
    }
