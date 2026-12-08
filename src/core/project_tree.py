"""Project tree for /tree: scan a work folder, read its git state, render one offline HTML page.

The page shows names, sizes and git badges only, never file contents.
"""
from __future__ import annotations

import html
import json
import os
import shutil
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from src.core.media import INBOX_DIR_NAME
from src.core.tree_page import PAGE_TEMPLATE

SKIP_DIRS = frozenset({
    ".git", "node_modules", ".venv", "venv", "__pycache__",
    ".pytest_cache", ".pytest_tmp", ".mypy_cache", ".ruff_cache", INBOX_DIR_NAME,
})
SCAN_LIMIT = 20_000


@dataclass
class Node:
    name: str
    is_dir: bool
    size: int = 0
    git: str = ""  # "M", "U", "I" or "" when clean
    nested_repo: bool = False
    children: list["Node"] = field(default_factory=list)


@dataclass
class Scan:
    tree: Node
    truncated: bool
    skipped: list[str]


_LINK_TAGS = {getattr(stat, "IO_REPARSE_TAG_SYMLINK", -1), getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)}


def _is_link(entry: os.DirEntry[str]) -> bool:
    # Python 3.11 doesn't call junctions symlinks. Matching the tag, not the reparse-point flag, keeps OneDrive files listed.
    if entry.is_symlink():
        return True
    try:
        tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
    except OSError:
        return False
    return tag in _LINK_TAGS


def scan(root: Path, *, limit: int = SCAN_LIMIT, statuses: dict[str, str] | None = None) -> Scan:
    """Walk `root` without following links, skipping SKIP_DIRS and not entering nested repos.

    `statuses` comes from parse_porcelain; everything under an ignored folder is marked ignored.
    """
    statuses = statuses or {}
    skipped: set[str] = set()
    seen = 0
    truncated = False

    def walk(folder: Path, node: Node, prefix: str, ignored: bool) -> None:
        nonlocal seen, truncated
        try:
            with os.scandir(folder) as it:
                entries = list(it)
        except OSError:
            return
        for entry in entries:
            if truncated:
                break
            is_dir = not _is_link(entry) and entry.is_dir(follow_symlinks=False)
            if is_dir and entry.name in SKIP_DIRS:
                skipped.add(entry.name)
                continue
            if entry.name == ".git":
                skipped.add(entry.name)
                continue
            seen += 1
            if seen > limit:
                truncated = True
                break
            rel = prefix + entry.name
            if is_dir:
                child = Node(entry.name, True, git="I" if ignored or statuses.get(rel + "/") == "I" else "")
                if os.path.lexists(os.path.join(entry.path, ".git")):
                    child.nested_repo = True
                else:
                    walk(Path(entry.path), child, rel + "/", child.git == "I")
            else:
                try:
                    size = 0 if _is_link(entry) else entry.stat(follow_symlinks=False).st_size
                except OSError:
                    size = 0
                child = Node(entry.name, False, size=size, git="I" if ignored else statuses.get(rel, ""))
            node.children.append(child)
        node.children.sort(key=lambda n: (not n.is_dir, n.name.casefold()))

    tree = Node(root.name, True)
    walk(root, tree, "", False)
    return Scan(tree=tree, truncated=truncated, skipped=sorted(skipped))


@dataclass
class GitInfo:
    branch: str  # "" when HEAD is detached
    statuses: dict[str, str]  # paths relative to the scanned folder


GIT_TIMEOUT_S = 10


def _git(root: Path, *args: str) -> bytes | None:
    # Optional locks off: a read-only status must not fight a running agent for index.lock.
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        done = subprocess.run(["git", *args], cwd=root, env=env, capture_output=True,
                              timeout=GIT_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def read_git(root: Path) -> GitInfo | None:
    """Branch and file statuses for `root`, or None when it is not in a work tree or git fails."""
    prefix_raw = _git(root, "rev-parse", "--show-prefix")
    if prefix_raw is None:
        return None
    prefix = prefix_raw.decode("utf-8", errors="replace").strip()
    raw = _git(root, "status", "--porcelain=v1", "-z", "--ignored=matching", "--untracked-files=all", "--", ".")
    if raw is None:
        return None
    statuses = {p[len(prefix):]: code for p, code in parse_porcelain(raw).items() if p.startswith(prefix) and p != prefix}
    branch = (_git(root, "branch", "--show-current") or b"").decode("utf-8", errors="replace").strip()
    return GitInfo(branch=branch, statuses=statuses)


def _payload(node: Node, totals: dict[str, int]) -> dict[str, Any]:
    out: dict[str, Any] = {"n": node.name}
    if node.is_dir:
        out["d"] = 1
        if node.nested_repo:
            out["r"] = 1
        out["c"] = [_payload(c, totals) for c in node.children]
        totals["folders"] += 1
    else:
        out["s"] = node.size
        totals["files"] += 1
        totals["bytes"] += node.size
        if node.git:
            totals[node.git] += 1
    if node.git:
        out["g"] = node.git
    return out


_HEAD, _REST = PAGE_TEMPLATE.split("__TITLE__")
_MID, _TAIL = _REST.split("__TREE_DATA__")


def _page_data(result: Scan, git: GitInfo | None, generated: str) -> dict[str, Any]:
    totals = {"folders": -1, "files": 0, "bytes": 0, "M": 0, "U": 0, "I": 0}  # -1: the root is not counted
    tree = _payload(result.tree, totals)
    return {
        "meta": {
            "root": result.tree.name,
            "branch": (git.branch or "HEAD") if git else None,
            "generated": generated,
            "folders": totals["folders"], "files": totals["files"], "bytes": totals["bytes"],
            "git": git is not None, "truncated": result.truncated, "skipped": result.skipped,
            "counts": {k: totals[k] for k in ("M", "U", "I")},
        },
        "tree": tree,
    }


def _render(data: dict[str, Any]) -> str:
    # "<" escaped so no name can close the <script> element it is embedded in.
    # ASCII escapes also carry lone-surrogate names, which can't be written as UTF-8.
    text = json.dumps(data, separators=(",", ":")).replace("<", "\\u003c")
    title = data["meta"]["root"].encode("utf-8", "replace").decode("utf-8")
    return _HEAD + html.escape(title) + _MID + text + _TAIL


def render_html(result: Scan, *, git: GitInfo | None, generated: str) -> str:
    """The self-contained page; the data contract is in docs/superpowers/specs/2026-12-08-project-tree-design.md."""
    return _render(_page_data(result, git, generated))


@dataclass
class TreeFile:
    path: Path  # alone in its own temp folder; the caller deletes both after sending
    folders: int
    files: int
    bytes: int
    branch: str | None


def build_tree_html(root: Path, *, now: datetime | None = None) -> TreeFile:
    """Scan `root`, read its git state and write the page to a fresh temp folder."""
    now = now or datetime.now()
    git = read_git(root)
    data = _page_data(scan(root, statuses=git.statuses if git else None), git, now.strftime("%Y-%m-%d %H:%M"))
    folder = Path(tempfile.mkdtemp(prefix="agytele-tree-"))
    path = folder / f"{root.name}-tree-{now:%Y%m%d-%H%M}.html"
    try:
        path.write_text(_render(data), encoding="utf-8")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    meta = data["meta"]
    return TreeFile(path, meta["folders"], meta["files"], meta["bytes"], meta["branch"])


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{n} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def parse_porcelain(data: bytes) -> dict[str, str]:
    """Map `git status --porcelain=v1 -z` output to {relative path: "M" | "U" | "I"}.

    Ignored folders keep their trailing "/". Deleted paths are dropped, and the
    source path of a rename or copy is consumed and dropped.
    """
    out: dict[str, str] = {}
    entries = data.decode("utf-8", errors="replace").split("\0")
    i = 0
    while i < len(entries):
        entry = entries[i]
        i += 1
        if len(entry) < 4:
            continue
        xy, path = entry[:2], entry[3:]
        if xy[0] in "RC":
            i += 1
        if xy == "??":
            out[path] = "U"
        elif xy == "!!":
            out[path] = "I"
        elif "D" not in xy:
            out[path] = "M"
    return out
