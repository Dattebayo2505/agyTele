# `/tree`: project tree as a mobile HTML page

Date: 2026-12-08 · Status: approved · Branch: `feat/project-tree`

## Goal

`/tree` (no arguments) sends the chat a single self-contained `.html` document that shows every folder and file
in the chat's work folder. It shows names, sizes and git state only, never file contents. The page works offline on a phone.

## Behaviour

- **Root:** `cs.chat_dir`, else `cfg.agy.default_workdir` (same rule as `/files`). Neither set, or the folder is missing → a "no work folder" reply.
- **Always skipped:** `.git`, `node_modules`, `.venv`, `venv`, `__pycache__`, `.pytest_cache`, `.pytest_tmp` (this repo's pytest `--basetemp`), `.mypy_cache`,
  `.ruff_cache`, `.bridge-inbox`. Skipped names that were actually found are listed at the bottom of the page.
- **Nested repos / worktrees:** a folder that holds its own `.git` entry is one closed row with an "R" marker and is not scanned.
- **Git-ignored files stay visible**, greyed with an **I** badge. `.gitignore` is never used to hide files.
- **Symlinks and junctions** are never followed. One appears as a file row, size 0. Detection uses the reparse *tag*, so OneDrive placeholder files still show as normal files.
- **Cap:** 20,000 entries. Past that, scanning stops and the page shows a "list was cut short" banner.
- **Git:** one `git status --porcelain=v1 -z --ignored=matching --untracked-files=all` call plus `git rev-parse --show-prefix` (paths come back relative to the repo top) and `git branch --show-current` (works before the first commit; empty when detached, shown as `HEAD`), each with a timeout.
  `??` → U, `!!` → I (an ignored folder marks everything under it), any other code → M. Deleted paths are skipped. Rename entries (`R`/`C`) carry an extra source path in `-z` mode that is consumed and dropped.
  No git (or git fails) → no badges and no Changed filter.

## Page

Ported from canvas artboard "B · Status (chosen)", dark code-editor look.

- Header: folder name, **Select/Done** toggle top right; summary line (folders · files · total size · branch · generated time); counts of modified / untracked / git-ignored; search box.
- Toolbar (26–30px high): filter chips **All / Changed N**, copy switch **Path | @mention**. No absolute paths.
- Rows: tap a folder to expand/collapse; hold a row 500ms to copy its relative path. Folders show item counts, files show sizes. A dot on a collapsed folder that contains M/U changes.
- Multi-select: rows get checkboxes; a bottom bar shows "N selected · Clear · Copy". Copy joins paths with spaces; a path containing a space is wrapped in double quotes (the `@` goes inside the quotes).
- Copy: `navigator.clipboard`, then a hidden `textarea` + `execCommand('copy')`, then a dialog with the text pre-selected. A "Copied …" toast.
- Inline CSS/JS, system fonts, no network. Only expanded rows are in the DOM.

## Data contract (Python → page)

`render_html` replaces the literal token `__TREE_DATA__` in the page template with one ASCII-only JSON object, with every `<` written as `<`.
The template's `<title>` uses `__TITLE__`, which is replaced with the HTML-escaped folder name.

```json
{
  "meta": {
    "root": "agyTele", "branch": "develop", "generated": "2026-12-08 14:32",
    "folders": 12, "files": 80, "bytes": 123456,
    "git": true, "truncated": false, "skipped": [".git", ".venv"],
    "counts": {"M": 3, "U": 2, "I": 4}
  },
  "tree": {"n": "agyTele", "d": 1, "c": [
    {"n": "src", "d": 1, "c": [ {"n": "a.py", "s": 120, "g": "M"} ]},
    {"n": "wt", "d": 1, "r": 1, "c": []}
  ]}
}
```

Node keys: `n` name; `d` 1 for a folder; `c` children (folders only, sorted folders-first then name, case-insensitive); `s` size in bytes (files);
`g` git code `M`/`U`/`I` (absent when clean); `r` 1 for a nested repo (not scanned). A relative path is the names joined with `/`, excluding the root.

## Code

- `src/core/project_tree.py`: `parse_porcelain(bytes) -> dict[str, str]`, `read_git(root) -> GitInfo | None`, `scan(root, *, limit, statuses) -> Scan`, `render_html(scan, *, git, generated) -> str`, and the one call the command uses, `build_tree_html(root) -> TreeFile`.
- `src/core/tree_page.py`: the page template string.
- `BridgeReply.document: Path | None`. The daemon's text-command reply path sends it with `tg.send_file` (already on the daemon's Telegram protocol; `.html` goes out as a document) and deletes the temp file afterwards.
- Temp file name: `<folder>-tree-YYYYMMDD-HHMM.html`. Caption: `🌳 <folder> · N folders · M files · size · branch`.
- Registration: handler, `help`/`welcome` text and `BOT_COMMANDS` in `strings.py`, `_ACTIVE_COMMANDS` in `tests/test_strings.py`, and `docs/Command-Cheatsheet.md`. Not in `_NEEDS_AGENT`.

## Out of scope

`/tree <subfolder>`, depth limits, a Telegram Mini App, a plain-text tree.
