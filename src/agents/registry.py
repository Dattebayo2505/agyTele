"""Which coding agents are installed, and which one serves a chat.

Core resolves agents only through this module, so it never imports a concrete
backend (`src.agents.agy`, later `src.agents.claude`).
"""
from __future__ import annotations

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
    """The chat's agent if installed, else agy (e.g. Claude configured but not built)."""
    return _AGENTS.get(cs.agent) or get("agy")


def all_agents() -> list[Agent]:
    return list(_AGENTS.values())


def reset() -> None:
    _AGENTS.clear()


def default_agents(agy_path: str, *, chats_root: Path | None = None) -> dict[str, Agent]:
    """The daemon's agents, built here so core never imports a concrete backend."""
    from src.agents.agy.agent import AgyAgent  # lazy: agy imports core modules

    return {"agy": AgyAgent(agy_path, chats_root=chats_root)}
