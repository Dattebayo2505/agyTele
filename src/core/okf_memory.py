"""OKF Memory Layer — bridges agy-to-im state to the OKF v0.1 knowledge catalog.

By maintaining an OKF bundle (index.md + concepts/) per chat, the LLM can
reference persistent knowledge via progressive disclosure — loading only
relevant concept files instead of the entire state.

Bundles live in a bridge-owned directory, never inside the chat's working
directory (which may be a user's project repository):

    $AGY_BRIDGE_MEMORY_DIR/<chat_key>/   (default ~/.antigravity/bridge/memory)

Each bundle describes only its own chat and contains no chat/user IDs or
message text.

Wire points:
  - attach_memory(chat_dir, state, chat_id=...) → writes the chat's OKF bundle
  - validate_memory(chat_dir, chat_id=...)       → checks OKF conformance
  - memory_prompt(root)                          → returns a prompt fragment
                                                   directing agy to the catalog
"""
from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.core import platform_compat as compat
from src.core.okf_validator import validate_okf_bundle

MEMORY_DIR = "okf_memory"
MEMORY_ROOT_ENV = "AGY_BRIDGE_MEMORY_DIR"
DEFAULT_MEMORY_ROOT = Path.home() / ".antigravity" / "bridge" / "memory"
INDEX_FILE = "index.md"
LOG_FILE = "log.md"
CONCEPTS_DIR = "concepts"
MAX_LOG_ENTRIES = 50
_LOG_HEADER = "# Memory Change Log\n"
_VERSION_FILE = Path(__file__).resolve().parents[2] / "VERSION"


def _okf_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def memory_root() -> Path:
    """Base directory for all per-chat bundles (env-overridable for tests)."""
    raw = os.environ.get(MEMORY_ROOT_ENV, "").strip()
    return Path(raw).expanduser() if raw else DEFAULT_MEMORY_ROOT


def _chat_key(chat_dir: str, state: Any | None, chat_id: int | None) -> str:
    """Directory name for a chat's bundle: its numeric ID, else a chat_dir hash."""
    if chat_id is None and state is not None and hasattr(state, "chats"):
        target = os.path.normcase(os.path.abspath(chat_dir))
        for cid, cs in list(state.chats.items()):
            if os.path.normcase(os.path.abspath(getattr(cs, "chat_dir", ""))) == target:
                chat_id = cid
                break
    if isinstance(chat_id, int) and not isinstance(chat_id, bool):
        return str(chat_id)
    digest = hashlib.sha256(os.path.normcase(os.path.abspath(chat_dir)).encode("utf-8")).hexdigest()
    return f"dir-{digest[:16]}"


def memory_dir(chat_dir: str, state: Any | None = None, chat_id: int | None = None) -> Path:
    return memory_root() / _chat_key(chat_dir, state, chat_id)


def _read_version() -> str:
    try:
        ver = _VERSION_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return "unknown"
    return ver or "unknown"


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(f"{path.name}.tmp.{secrets.token_hex(4)}")
    tmp.write_text(text, encoding="utf-8")
    try:
        # A Windows indexer/AV can briefly lock the destination; retry before failing.
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _capped_log(existing: str, entry: str) -> str:
    body = existing[len(_LOG_HEADER):] if existing.startswith(_LOG_HEADER) else existing
    entries = [e.strip("\n") for e in ("\n" + body).split("\n## ") if e.strip()]
    entries = ["## " + e if not e.startswith("## ") else e for e in entries]
    entries.append(entry.strip("\n"))
    return _LOG_HEADER + "\n" + "\n\n".join(entries[-MAX_LOG_ENTRIES:]) + "\n"


def attach_memory(
    chat_dir: str,
    state: Any | None = None,
    bridge_version: str = "",
    *,
    chat_id: int | None = None,
    agent_label: str = "agy",
) -> Path:
    """Write this chat's bridge state as an OKF v0.1 bundle.

    The bundle is placed under memory_root()/<chat_key>/ and consists of:
      - index.md   — master catalog of all available memory concepts
      - log.md     — change history (last MAX_LOG_ENTRIES entries)
      - concepts/  — individual concept files

    Synchronous file I/O: call it via asyncio.to_thread from the event loop.
    Returns the path to the memory root.
    """
    from src.core.health import MEMORY_LIMIT_BYTES
    from src.core.queue import DEFAULT_COOLDOWN_SECONDS, DEFAULT_MAX_PER_WINDOW, DEFAULT_WINDOW_SECONDS, MAX_QUEUE_DEPTH

    key = _chat_key(chat_dir, state, chat_id)
    root = memory_root() / key
    concepts_root = root / CONCEPTS_DIR
    concepts_root.mkdir(parents=True, exist_ok=True)

    ts = _okf_timestamp()
    limit_mib = MEMORY_LIMIT_BYTES // 1_048_576

    # ── Build concepts from state ──────────────────────────────────────
    concept_files: list[dict[str, str]] = []

    # 1. Session state concept: this chat only, no identifiers.
    cs = None
    if state is not None and hasattr(state, "chats") and key.lstrip("-").isdigit():
        cs = state.chats.get(int(key))
    if cs is not None:
        row = (
            f"| {cs.turn_count} turns | session={'active' if cs.has_session else 'fresh'} "
            f"| mode={cs.mode or 'default'} |"
        )
        session_md = f"""---
type: status
title: "Bridge Session State"
description: "This chat's {agent_label} session status"
tags: [bridge, session, state, runtime]
timestamp: {ts}
confidence: high
---

# Bridge Session State

## This Chat
| Turns | Session | Mode |
|---|---|---|
{row}

*Last updated: {ts}*
"""
        _atomic_write(concepts_root / "bridge_state.md", session_md)
        concept_files.append({"name": "Bridge Session State", "path": "concepts/bridge_state.md", "tags": "bridge, session"})

    # 2. Bridge configuration concept (redacted)
    cfg_md = f"""---
type: config
title: "Bridge Configuration"
description: "Agy bridge operational parameters (secrets redacted)"
tags: [bridge, config, operational]
timestamp: {ts}
confidence: high
---

# Bridge Configuration

## Identity
- Version: {bridge_version or _read_version()}

## Safety
- Memory ceiling: {limit_mib} MiB
- Queue depth: {MAX_QUEUE_DEPTH}
- Rate limit: {DEFAULT_MAX_PER_WINDOW} msg / {DEFAULT_WINDOW_SECONDS:.0f}s window, {DEFAULT_COOLDOWN_SECONDS:.0f}s cooldown

*Last updated: {ts}*
"""
    _atomic_write(concepts_root / "bridge_config.md", cfg_md)
    concept_files.append({"name": "Bridge Configuration", "path": "concepts/bridge_config.md", "tags": "bridge, config"})

    # 3. Health snapshot concept
    rss_mb = compat.read_rss_bytes() // 1_048_576

    health_md = f"""---
type: status
title: "System Health Snapshot"
description: "Memory, process, and system health at bundle generation time"
tags: [health, system, memory, status]
timestamp: {ts}
confidence: high
---

# System Health

## Bridge Process
- Resident memory: {rss_mb} MiB
- Memory limit: {limit_mib} MiB
- Healthy: {'yes' if rss_mb < limit_mib else 'NO — OVER LIMIT'}

*Snapshot at: {ts}*
"""
    _atomic_write(concepts_root / "system_health.md", health_md)
    concept_files.append({"name": "System Health Snapshot", "path": "concepts/system_health.md", "tags": "health, system"})

    # ── Write index.md (no frontmatter — OKF v0.1 rule) ────────────────
    rows = []
    for c in concept_files:
        rows.append(f"| [{c['name']}]({c['path']}) | {c['tags']} |")
    index_content = f"""# Agy Bridge Memory Catalog

This is the OKF v0.1 memory layer for the agy-to-im bridge. The {agent_label} CLI reads
this catalog to access persistent operational knowledge without consuming
context window on irrelevant state.

## Available Concepts
| Concept | Tags |
|---|---|
{chr(10).join(rows)}

*Generated: {ts}*
"""
    _atomic_write(root / INDEX_FILE, index_content)

    # ── Append to log.md, keeping only the most recent entries ─────────
    log_entry = f"## {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC\n- Memory bundle regenerated ({len(concept_files)} concepts)\n"
    log_path = root / LOG_FILE
    try:
        existing = log_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        existing = ""
    _atomic_write(log_path, _capped_log(existing, log_entry))

    return root


def validate_memory(
    chat_dir: str, *, chat_id: int | None = None, state: Any | None = None,
) -> tuple[bool, list[str]]:
    """Validate that the chat's OKF memory bundle conforms to OKF v0.1."""
    root = memory_dir(chat_dir, state, chat_id)
    if not root.exists():
        return False, ["No OKF memory bundle found"]
    return validate_okf_bundle(str(root))


def memory_prompt(root: str | Path | None = None) -> str:
    """Return a prompt fragment that tells agy to consult the OKF memory catalog.

    Append this to the user's first-turn prompt to give agy access to
    persistent bridge memory via progressive disclosure.
    """
    index = (Path(root) / INDEX_FILE) if root else Path(MEMORY_DIR) / INDEX_FILE
    return (
        "\n\n[System: A persistent knowledge catalog is available at "
        f"{index.as_posix()}. It contains bridge state, "
        "configuration, and system health data. Read the index first, "
        "then navigate to relevant concept files on-demand. "
        "This uses OKF v0.1 progressive disclosure — only load "
        "the files you need.]"
    )


def get_memory_index(
    chat_dir: str, *, chat_id: int | None = None, state: Any | None = None,
) -> str | None:
    """Read the OKF memory index as plain text. Returns None if no bundle exists."""
    idx = memory_dir(chat_dir, state, chat_id) / INDEX_FILE
    if not idx.exists():
        return None
    return idx.read_text(encoding="utf-8")


# ── Emergency reset ──────────────────────────────────────────────────

def purge_memory(
    chat_dir: str, *, chat_id: int | None = None, state: Any | None = None,
) -> bool:
    """Remove the chat's OKF memory bundle. Returns True if it is gone afterwards."""
    root = memory_dir(chat_dir, state, chat_id)
    if not root.exists():
        return False
    # Windows/OneDrive may hold transient locks; retry and verify removal.
    for attempt in range(5):
        shutil.rmtree(root, ignore_errors=True)
        if not root.exists():
            return True
        time.sleep(0.05 * (attempt + 1))
    return not root.exists()
