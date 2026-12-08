# Claude Session Launcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Telegram Sessions screen that starts, lists, stops, opens on the laptop, and gets the phone link for Claude Code background sessions (`claude --bg`), without relaying any conversation.

**Architecture:** New package `src/launcher/`. `cli.py` wraps the `claude` CLI (pure parsers plus an async runner); `menu.py` renders the screen and handles `L:` callbacks, returning `BridgeReply`. `src/core/commands.py` routes `/sessions` and `L:` callbacks there with a lazy import (`menu` imports `BridgeReply` from `commands`). A new `platform_compat.spawn_terminal` opens the laptop window. The bridge keeps no state: every screen reads `claude agents --json` live.

**Tech Stack:** Python ≥ 3.11, asyncio subprocesses, pytest (async tests run without markers), uv.

**Spec:** `docs/superpowers/specs/2026-12-08-claude-session-launcher-design.md`

## Global Constraints

- Claude Code ≥ 2.1.339; parsing fails soft on any other output shape.
- Every `claude` child process gets `clean_env(os.environ)`: drop `CLAUDECODE`, `AI_AGENT` and every key starting with `CLAUDE`; keep everything else, PATH included.
- Start argv is exactly `[claude, "--bg", "--name", <folder>, "--remote-control", <folder>]`: no prompt and no `--session-id`.
- Timeouts: `agents --json` 15 s, `--bg` start 30 s, `stop` 15 s, `logs` 15 s. On timeout, `platform_compat.kill_process_tree`.
- Callback data: `L:list`, `L:new`, `L:new:<offset>`, `L:start:<dir_hash>`, `L:stop:<id>`, `L:open:<id>`, `L:rc:<id>`. `<id>` matches `^[0-9a-f]{8}$` and `<dir_hash>` matches the existing `_DIR_HASH_RE`.
- Only `kind == "background"` sessions get buttons; interactive ones are read-only.
- `src/core/` never imports `src.agents.claude` (`tests/test_layout.py`).
- Every new user-facing string exists in both `en` and `ru` with the same placeholders (`tests/test_strings.py`); the English catalogue has no Cyrillic.
- Config `launcher`: `enabled` (bool, default true), `claude_path` (str, default "" → PATH), `max_sessions` (int 1–20, default 5).
- Baseline: `uv run pytest` → 892 passed, 1 skipped. Every task ends green.
- Work on branch `feat/claude-launcher` off `develop`.

## Review Focus

1. **A folder name with spaces, non-ASCII characters, a backtick or `;`:** start works (argv list, no shell), the screen text stays valid Markdown (`_code_safe`), and `wt.exe` gets `\;`. Tests are in Tasks 3, 4 and 5.
2. **CLI output carrying the `·` character, extra hint lines, and the "Starting background service…" stderr line:** decode as UTF-8 with `errors="replace"`; `parse_backgrounded` finds the id anyway, and that stderr line isn't treated as an error. Tests are in Tasks 2 and 3.
3. **A bridge started from inside a Claude Code session (dev runs):** no `CLAUDE*`, `CLAUDECODE` or `AI_AGENT` reaches the child. Tests are in Tasks 2 and 3.
4. **`claude` missing, too old (`agents` prints help or exits non-zero), or printing non-JSON:** the screen shows the "unavailable" text with Refresh and Settings, with no traceback and no raw output in chat. Tests are in Tasks 3 and 5.
5. **A session that ended between render and tap, or a forged `L:stop:` for an interactive session:** "no longer running" toast plus a fresh list, and nothing is killed. Test is in Task 5.

---

### Task 1: Pre-coding probes (spec "Left to the builder" 1–3)

**Files:**
- Modify: `docs/superpowers/specs/2026-12-08-claude-session-launcher-design.md` (append `## Verification results (2026-12-08)`)

Run every `claude` command with `CLAUDE*`, `CLAUDECODE` and `AI_AGENT` stripped, in a fresh non-git folder under `E:\Projects\Z_Testing` (trusted parent). Clean up all sessions and the folder afterwards.

- [ ] **Step 0:** `git checkout -b feat/claude-launcher develop`
- [ ] **Step 1:** `claude --bg --name lp --remote-control lp`; record stdout. Poll `claude logs <id>` every 2 s for up to 30 s; record the seconds until a `https://claude.ai/code/session_` URL appears.
- [ ] **Step 2:** `wt.exe -w new -d <dir> --title lp claude attach <id>`. Wait 5 s, close the window (WM_CLOSE on its process, or by hand), and check `claude agents --json`. Expected: still listed, `kind: background`. Open two attaches at once and record what the second one shows.
- [ ] **Step 3:** From a `uv run python -c` script, start a session with `asyncio.create_subprocess_exec(claude, "--bg", ...)` using `creationflags=0x08000000` (CREATE_NO_WINDOW) and a cleaned env. Expected: exit 0 and a `backgrounded · ` line.
- [ ] **Step 4:** `claude stop <id>` and `claude rm <id>` for every session; delete the folder and its `~/.claude/projects` transcript folder.
- [ ] **Step 5:** Write the results into the spec. If Step 2 shows that closing the window ends the session, stop and tell the owner before Task 4. If Step 1's delay is over 10 s, adjust the `toast_launch_no_url` copy in Task 5.
- [ ] **Step 6: Commit**

```bash
git add docs/superpowers/specs/2026-12-08-claude-session-launcher-design.md
git commit -m "docs(launcher): record pre-coding probe results"
```

### Task 2: Config section and pure CLI parsers

**Files:**
- Modify: `src/core/config.py` (new `LauncherConfig`, `Config.launcher`, parse in `load_config`)
- Modify: `config.example.json` (add the `launcher` section)
- Create: `src/launcher/__init__.py` (docstring only), `src/launcher/cli.py`
- Create: `tests/fixtures/claude_agents.json` (array: the spec's background sample, one interactive entry `{"pid":64424,"cwd":"E:\\Projects\\agyTele","kind":"interactive","startedAt":1796695000000,"sessionId":"22222222-2222-2222-2222-222222222222","name":"agyTele","status":"idle"}`, one entry missing `sessionId`, then a second background entry with an unknown extra field `"color":"blue"`)
- Create: `tests/fixtures/claude_logs_rc.txt` (ANSI-laden text with `\x1b[2K\x1b[1G` and colour codes around, not inside, URLs: frame 1 contains `https://claude.ai/code/session_01Old` and frame 2 contains `https://claude.ai/code/session_01EpbkAbc_d-9`, so "last match" is what's being tested)
- Test: `tests/test_config.py`, `tests/test_launcher_cli.py`

**Interfaces:**
- Produces in `src/core/config.py`: `@dataclass(frozen=True) class LauncherConfig: enabled: bool = True; claude_path: str = ""; max_sessions: int = 5` and `Config.launcher: LauncherConfig = field(default_factory=LauncherConfig)`.
- Produces in `src/launcher/cli.py`:
  - `@dataclass(frozen=True) class LaunchedSession` with the spec's fields (`pid: int | None, short_id: str, session_id: str, name: str, cwd: str, kind: str, status: str, state: str, started_at: datetime | None`)
  - `class LauncherError(Exception)`: its `str()` is a short, user-safe reason
  - `class NotTrustedError(LauncherError)`
  - `def clean_env(environ: Mapping[str, str]) -> dict[str, str]`
  - `def parse_agents_json(text: str) -> list[LaunchedSession]`: raises `LauncherError("unexpected output from claude agents")` unless the text is a JSON array
  - `def parse_backgrounded(stdout: str) -> str | None`: regex `backgrounded\s*·\s*([0-9a-f]{8})`
  - `def extract_remote_url(text: str) -> str | None`: strip ANSI with `\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07`, then return the last match of `https://claude\.ai/code/session_[A-Za-z0-9_-]+`
  - `def build_start_argv(claude: str, name: str) -> list[str]`

- [ ] **Step 1: Write failing config tests** in `tests/test_config.py`:

```python
def test_launcher_defaults_when_section_absent(tmp_path):
    cfg = load_config(_write(tmp_path, {}))  # use the file's existing minimal-config helper
    assert cfg.launcher == LauncherConfig(enabled=True, claude_path="", max_sessions=5)

def test_launcher_section_parsed(tmp_path):
    cfg = load_config(_write(tmp_path, {"launcher": {"enabled": False, "claude_path": "C:/c/claude.exe", "max_sessions": 3}}))
    assert cfg.launcher == LauncherConfig(False, "C:/c/claude.exe", 3)

@pytest.mark.parametrize("bad", [0, 21, "5", True, None])
def test_launcher_max_sessions_validated(tmp_path, bad):
    with pytest.raises(ConfigError, match="launcher.max_sessions"):
        load_config(_write(tmp_path, {"launcher": {"max_sessions": bad}}))

def test_launcher_enabled_must_be_bool(tmp_path):
    with pytest.raises(ConfigError, match="launcher.enabled"):
        load_config(_write(tmp_path, {"launcher": {"enabled": "yes"}}))
```

`None` for `max_sessions` is an error here (an explicit null); an absent key means 5.

- [ ] **Step 2: Write failing parser tests** in `tests/test_launcher_cli.py`:

```python
def test_parse_agents_json_fixture():
    sessions = parse_agents_json(FIXTURES.joinpath("claude_agents.json").read_text(encoding="utf-8"))
    assert [s.kind for s in sessions] == ["background", "interactive", "background"]  # entry without sessionId skipped
    bg = sessions[0]
    assert (bg.short_id, bg.session_id, bg.name, bg.status, bg.state, bg.pid) == (
        "62f34698", "62f34698-fa2a-41c1-b5a2-a0cadaf4baa0", "probe1", "idle", "done", 67760)
    assert bg.started_at == datetime.fromtimestamp(1796695426410 / 1000, tz=timezone.utc)
    assert sessions[1].short_id == "" and sessions[1].state == ""

@pytest.mark.parametrize("text", ["", "Usage: claude agents", '{"a":1}'])
def test_parse_agents_json_rejects_non_array(text):
    with pytest.raises(LauncherError):
        parse_agents_json(text)

def test_parse_agents_json_skips_non_objects():
    assert parse_agents_json("[1, 2]") == []

def test_parse_backgrounded_with_hints():
    out = "backgrounded · be7d6990 · probe3 (idle — send a prompt to start)\n  claude attach be7d6990\n"
    assert parse_backgrounded(out) == "be7d6990"
    assert parse_backgrounded("Starting background service…\n") is None

def test_extract_remote_url_strips_ansi_and_takes_last():
    text = FIXTURES.joinpath("claude_logs_rc.txt").read_text(encoding="utf-8")
    assert extract_remote_url(text) == "https://claude.ai/code/session_01EpbkAbc_d-9"
    assert extract_remote_url("\x1b[2Kno link here") is None

def test_clean_env_strips_claude_vars():
    env = clean_env({"PATH": "p", "CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "x", "AI_AGENT": "claude-code_1", "HOME": "h"})
    assert env == {"PATH": "p", "HOME": "h"}

def test_build_start_argv_names_remote_control():
    assert build_start_argv("claude", "my proj;x") == [
        "claude", "--bg", "--name", "my proj;x", "--remote-control", "my proj;x"]
```

- [ ] **Step 3: Run them to make sure they fail.** Run: `uv run pytest tests/test_config.py tests/test_launcher_cli.py -q`. Expected: FAIL (ImportError for `LauncherConfig` and `src.launcher.cli`).
- [ ] **Step 4: Implement** `LauncherConfig` plus its parsing (reuse `_section`/`_opt_str`; error messages start with `launcher.<key>`), and the `cli.py` items listed under Interfaces. `parse_agents_json` skips non-dict entries and entries missing `kind` or `sessionId`, logging a warning once per call with the first 200 characters. Add the `launcher` block from the spec to `config.example.json`.
- [ ] **Step 5: Run the tests.** Run: `uv run pytest -q`. Expected: all pass (892 + new).
- [ ] **Step 6: Commit**

```bash
git add src/core/config.py config.example.json src/launcher tests/fixtures/claude_agents.json tests/fixtures/claude_logs_rc.txt tests/test_config.py tests/test_launcher_cli.py
git commit -m "feat(launcher): config section and claude CLI parsers"
```

### Task 3: Async CLI wrapper

**Files:**
- Modify: `src/launcher/cli.py`
- Test: `tests/test_launcher_cli.py`

**Interfaces:**
- Consumes (Task 2): `clean_env`, `parse_agents_json`, `parse_backgrounded`, `extract_remote_url`, `build_start_argv`, `LauncherError`, `NotTrustedError`, `LaunchedSession`.
- Produces:
  - `@dataclass(frozen=True) class CliResult: returncode: int; stdout: str; stderr: str`
  - `Runner = Callable[..., Awaitable[CliResult]]`
  - `async def run_cli(argv: list[str], *, cwd: str | None = None, timeout: float) -> CliResult`: `asyncio.create_subprocess_exec` with PIPEs, `env=clean_env(os.environ)`, `**platform_compat.no_window_kwargs()`, decoding UTF-8 with `errors="replace"`. On timeout it calls `kill_process_tree` and raises `LauncherError("claude timed out")`; on `FileNotFoundError` it raises `LauncherError("claude not found")`.
  - `def resolve_claude(claude_path: str) -> str | None`: the configured path if it is a file, else `shutil.which("claude")`
  - `class ClaudeCli` with `__init__(self, claude: str, runner: Runner = run_cli)`, storing `self.claude` and `self.runner`, and:
    - `async def list_sessions(self) -> list[LaunchedSession]`: `[claude, "agents", "--json"]`, 15 s. A non-zero exit raises `LauncherError(<first stderr line, max 120 chars> or "claude agents failed")`.
    - `async def start(self, cwd: str, name: str) -> str`: returns the short id, 30 s. "Workspace not trusted" in stdout+stderr raises `NotTrustedError`; a non-zero exit or a missing id raises `LauncherError(<first non-"Starting background service" stderr line>)`.
    - `async def stop(self, short_id: str) -> bool`: returns `True` on exit 0, and `False` on exit 1 with "No session matching". Anything else raises `LauncherError`.
    - `async def remote_url(self, short_id: str) -> str | None`: `[claude, "logs", short_id]`, 15 s; `None` on a non-zero exit.

- [ ] **Step 1: Write failing tests** with a fake runner that records `(argv, cwd, timeout)` and returns queued `CliResult`s:

```python
async def test_start_runs_bg_in_folder_and_returns_id():
    fake = FakeRunner([CliResult(0, "backgrounded · 62f34698 · my proj\n", "Starting background service…\n")])
    cli = ClaudeCli("claude", runner=fake)
    assert await cli.start("E:/p/my proj", "my proj") == "62f34698"
    assert fake.calls == [(["claude", "--bg", "--name", "my proj", "--remote-control", "my proj"], "E:/p/my proj", 30)]

async def test_start_untrusted_raises():
    fake = FakeRunner([CliResult(1, "", "Workspace not trusted. Run claude in E:/p once and accept the trust prompt\n")])
    with pytest.raises(NotTrustedError):
        await ClaudeCli("claude", runner=fake).start("E:/p", "p")

async def test_list_sessions_non_zero_is_launcher_error():
    fake = FakeRunner([CliResult(1, "", "error: unknown command 'agents'\n")])
    with pytest.raises(LauncherError, match="unknown command"):
        await ClaudeCli("claude", runner=fake).list_sessions()

async def test_stop_already_gone_is_false():
    fake = FakeRunner([CliResult(1, "", "No session matching 62f34698\n")])
    assert await ClaudeCli("claude", runner=fake).stop("62f34698") is False

async def test_remote_url_none_on_failure():
    fake = FakeRunner([CliResult(1, "", "boom")])
    assert await ClaudeCli("claude", runner=fake).remote_url("62f34698") is None

async def test_run_cli_cleans_env_and_decodes_utf8(monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    script = "import os,sys; sys.stdout.buffer.write(('·' + str('CLAUDECODE' in os.environ)).encode('utf-8'))"
    res = await run_cli([sys.executable, "-c", script], timeout=15)
    assert res.stdout == "·False"

async def test_run_cli_timeout_raises():
    with pytest.raises(LauncherError, match="timed out"):
        await run_cli([sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5)

async def test_run_cli_missing_binary():
    with pytest.raises(LauncherError, match="not found"):
        await run_cli(["definitely-not-a-real-binary-xyz"], timeout=5)
```

- [ ] **Step 2: Run them to make sure they fail.** Run: `uv run pytest tests/test_launcher_cli.py -q`. Expected: FAIL (`ClaudeCli`, `run_cli` undefined).
- [ ] **Step 3: Implement** `CliResult`, `run_cli`, `resolve_claude` and `ClaudeCli` per Interfaces.
- [ ] **Step 4: Run the tests.** Run: `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add src/launcher/cli.py tests/test_launcher_cli.py
git commit -m "feat(launcher): async claude CLI wrapper"
```

### Task 4: Open on laptop (`platform_compat.spawn_terminal`)

**Files:**
- Modify: `src/core/platform_compat/_windows.py`, `_posix.py`, `__init__.py`
- Modify: `src/launcher/cli.py` (`ClaudeCli.open_on_laptop`)
- Test: `tests/test_platform_compat.py` (add both names to `PUBLIC_API`), `tests/test_launcher_cli.py`

**Interfaces:**
- Produces in both backends, with identical signatures (enforced by the contract test):
  - `def terminal_supported() -> bool`: Windows `True`, POSIX `False`
  - `def spawn_terminal(cwd: str, title: str, argv: list[str], env: dict[str, str]) -> None`: POSIX raises `NotImplementedError`
- Windows `spawn_terminal`: if `shutil.which("wt.exe")` finds it, `subprocess.Popen([wt, "-w", "new", "-d", esc(cwd), "--title", esc(title), *argv], env=env)` with `esc = s.replace(";", "\\;")`. Otherwise `subprocess.Popen(["cmd", "/k", *argv], cwd=cwd, env=env, creationflags=0x00000010 | _CREATE_NEW_PROCESS_GROUP)` (CREATE_NEW_CONSOLE). It doesn't wait on the process.
- Produces in `cli.py`: `ClaudeCli.open_on_laptop(self, session: LaunchedSession) -> None`, which calls `platform_compat.spawn_terminal(session.cwd, session.name, [self.claude, "attach", session.short_id], clean_env(os.environ))`. An `OSError` is re-raised as `LauncherError(str(exc))`.

- [ ] **Step 1: Write failing tests:**

```python
def test_windows_spawn_terminal_uses_wt_and_escapes_semicolon(monkeypatch):
    win = _backend("_windows")
    calls = []
    monkeypatch.setattr(win.shutil, "which", lambda name: "C:/wt.exe" if name == "wt.exe" else None)
    monkeypatch.setattr(win.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    win.spawn_terminal("E:/a;b", "t;1", ["claude", "attach", "62f34698"], {"PATH": "p"})
    assert calls[0][0] == ["C:/wt.exe", "-w", "new", "-d", "E:/a\\;b", "--title", "t\\;1", "claude", "attach", "62f34698"]
    assert calls[0][1]["env"] == {"PATH": "p"}

def test_windows_spawn_terminal_falls_back_to_new_console(monkeypatch):
    win = _backend("_windows")
    calls = []
    monkeypatch.setattr(win.shutil, "which", lambda name: None)
    monkeypatch.setattr(win.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    win.spawn_terminal("E:/a", "t", ["claude", "attach", "62f34698"], {})
    assert calls[0][0] == ["cmd", "/k", "claude", "attach", "62f34698"]
    assert calls[0][1]["cwd"] == "E:/a" and calls[0][1]["creationflags"] & 0x10

def test_posix_terminal_unsupported():
    posix = _backend("_posix")
    assert posix.terminal_supported() is False
    with pytest.raises(NotImplementedError):
        posix.spawn_terminal("/tmp", "t", ["claude"], {})
```

Plus in `tests/test_launcher_cli.py`: `open_on_laptop` passes `[claude, "attach", short_id]` and a cleaned env to a monkeypatched `platform_compat.spawn_terminal`, and turns `OSError("x")` into `LauncherError`.

- [ ] **Step 2: Run them to make sure they fail.** Run: `uv run pytest tests/test_platform_compat.py tests/test_launcher_cli.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** per Interfaces; re-export both names from `__init__.py` and add them to `__all__`. Keep `import shutil, subprocess` at module scope in `_windows.py`; both import fine on Linux.
- [ ] **Step 4: Run the tests.** Run: `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit**

```bash
git add src/core/platform_compat src/launcher/cli.py tests/test_platform_compat.py tests/test_launcher_cli.py
git commit -m "feat(launcher): open a session on the laptop via Windows Terminal"
```

### Task 5: Sessions screen and callbacks

**Files:**
- Create: `src/launcher/menu.py`
- Modify: `src/core/strings.py` (new keys in `en` and `ru`)
- Test: `tests/test_launcher_menu.py`

**Interfaces:**
- Consumes: `ClaudeCli`, `LaunchedSession`, `LauncherError`, `NotTrustedError`, `resolve_claude` (Tasks 3–4); `platform_compat.terminal_supported`; from `src.core.commands`: `BridgeReply`, `_code_safe`, `phone_button`, `_DIR_HASH_RE`, `_is_existing_dir`; `src.core.options.dir_hash`; `src.agents.registry.get`.
- Produces:
  - `def make_cli(cfg: Config) -> ClaudeCli | None`: `None` when `resolve_claude(cfg.launcher.claude_path)` is `None`
  - `async def render_sessions(cfg: Config, *, cli: ClaudeCli | None = None, toast: str = "") -> BridgeReply` (`cli=None` → `make_cli(cfg)`)
  - `async def handle_launcher_callback(data: str, cs: ChatState, cfg: Config, *, cli: ClaudeCli | None = None) -> BridgeReply`
  - `async def launch_projects(cs: ChatState) -> list[ProjectInfo]`: `registry.get("claude").list_projects()` (a `KeyError` gives `[]`), plus `cs.chat_dir` as a `ProjectInfo`-shaped dict (`dir_hash`, `dir_path`, `folder_name`) when it is an existing folder not already listed

**Screen rules (exact):**
- Title: `t("launcher_title", count=<background count>)`. Lines are numbered from 1, newest `started_at` first, at most 10, then `t("launcher_more", count=n)`.
- Background line: `f"{n}. {icon} `{_code_safe(name)[:40]}` · {label} · {age}"`. Labels and icons: `state == "working"` or `status == "busy"` → 🟡 `t("launcher_state_working")`; `state == "blocked"` → ⏸ `t("launcher_state_waiting")`; anything else → 🟢 `t("launcher_state_idle")`. Age: `<1m`, `{m}m` under 60, `{h}h` under 48, else `{d}d`.
- Interactive line: `f"{n}. 👁 `{name}` {t('launcher_terminal')} · {label}"`, with no buttons.
- Button row per background session: `t("btn_launch_phone", n=n)` → `L:rc:<id>`, `t("btn_launch_open", n=n)` → `L:open:<id>` (only when `terminal_supported()`), `t("btn_launch_stop", n=n)` → `L:stop:<id>`.
- Footer rows: `[t("btn_launch_start") → L:new]`, `[t("btn_refresh") → L:list, t("btn_back_to_settings") → nav:settings]`.
- No sessions: the title is replaced by `t("launcher_none")`, with the same footer.
- `make_cli` returning `None` or a `LauncherError` from `list_sessions` → `t("launcher_unavailable", reason=…)` with only the Refresh/Settings row.

**Callbacks:** see the spec's Callbacks and Starting/Stopping/Phone sections. Pin these specifics:
- An invalid id or hash → `render_sessions(toast=t("toast_unknown_choice"))`.
- For stop/open/rc, look the id up in a fresh `list_sessions()`, among `kind == "background"` entries only; a miss → `render_sessions(toast=t("toast_launch_gone"))`.
- The cap counts `kind == "background"` entries; at or over `cfg.launcher.max_sessions` → `toast_launch_cap(max=…)`.
- `L:new[:offset]` → a picker over `launch_projects(cs)`, paged by 10, buttons `📁 {folder_name}` (truncated to 40) → `L:start:<dir_hash>`, and a nav row with `t("btn_back_to_sessions")` → `L:list` plus prev/more like `_render_projects_picker`. Title `t("launcher_pick_title")`; empty → `t("projects_none")` shown in the title.
- `NotTrustedError` → `BridgeReply(t("launcher_not_trusted", folder=…), keyboard=[[back to sessions]])`.
- rc found → `BridgeReply(t("launcher_phone_title", name=…), keyboard=phone_button(url) + [[back to sessions]])`.

**English copy (exact):**

| key | en |
|---|---|
| `btn_sessions` | `🚀 Sessions` |
| `launcher_title` | `🚀 Claude sessions ({count} running)` |
| `launcher_none` | `🚀 No Claude sessions running.` |
| `launcher_more` | `…and {count} more` |
| `launcher_terminal` | `(terminal)` |
| `launcher_state_idle` / `_working` / `_waiting` | `idle` / `working` / `waiting` |
| `launcher_unavailable` | `Claude Code background sessions aren't available: {reason}. Needs Claude Code 2.1.339 or later.` |
| `launcher_disabled` | `The session launcher is turned off in config (launcher.enabled).` |
| `launcher_pick_title` | `Start Claude in which project?` |
| `launcher_not_trusted` | `Claude Code hasn't trusted {folder} yet. Open claude in it once on the laptop and accept the prompt, then try again.` |
| `launcher_phone_title` | `📱 {name} on your phone` |
| `btn_launch_start` | `➕ Start in project…` |
| `btn_launch_phone` / `_open` / `_stop` | `📱 {n}` / `💻 {n}` / `⏹ {n}` |
| `btn_back_to_sessions` | `← Sessions` |
| `toast_launch_started` | `Started {name}` |
| `toast_launch_stopped` | `Stopped {name}. The conversation is kept: claude --resume picks it up.` |
| `toast_launch_already_stopped` | `Already stopped` |
| `toast_launch_gone` | `That session is no longer running` |
| `toast_launch_cap` | `Already {max} sessions running. Stop one first.` |
| `toast_launch_failed` | `Couldn't do that: {reason}` |
| `toast_launch_opened` | `Opened on the laptop` |
| `toast_launch_no_url` | `No phone link yet: Remote Control may still be connecting. Try again in a few seconds.` |

Write the `ru` values as translations with the same placeholders.

- [ ] **Step 1: Write failing tests** in `tests/test_launcher_menu.py`, using a `FakeCli` (async methods returning canned data and recording calls; `open_on_laptop` records) and `FakeAgent`-style projects via `registry.install`:

```python
async def test_render_lists_background_with_buttons_and_interactive_read_only(monkeypatch):
    monkeypatch.setattr(menu.platform_compat, "terminal_supported", lambda: True)
    reply = await menu.render_sessions(_cfg(), cli=FakeCli(sessions=[BG_IDLE, INTERACTIVE]))
    assert "(1 running)" in reply.text and "👁" in reply.text
    datas = [b["callback_data"] for row in reply.keyboard for b in row]
    assert datas[:3] == ["L:rc:62f34698", "L:open:62f34698", "L:stop:62f34698"]
    assert not any(INTERACTIVE.session_id[:8] in d for d in datas)

async def test_open_button_hidden_without_terminal_support(monkeypatch): ...  # no "L:open:" in datas
async def test_unavailable_when_list_fails():  # FakeCli(list_error=LauncherError("unknown command 'agents'"))
    # text contains "unknown command 'agents'"; keyboard == [[Refresh L:list, Settings nav:settings]]
async def test_unavailable_when_claude_missing(monkeypatch):  # make_cli -> None; reason "claude not found"
async def test_backtick_folder_name_is_code_safe():  # name "a`b" renders as "`a'b`"
async def test_stop_calls_cli_and_toasts():  # data "L:stop:62f34698" -> cli.stopped == ["62f34698"], toast startswith "Stopped probe1"
async def test_stop_stale_id_toasts_gone_and_does_not_stop():  # id not in list -> toast == t("toast_launch_gone"), cli.stopped == []
async def test_stop_interactive_id_refused():  # "L:stop:22222222" (interactive session's prefix) -> gone toast, cli.stopped == []
async def test_invalid_callback_data():  # "L:stop:XYZ", "L:start:../../" -> toast_unknown_choice
async def test_start_in_project_from_picker(tmp_path):  # project dir exists -> cli.started == [(str(dir), dir.name)], toast "Started <name>"
async def test_start_refused_at_cap():  # 5 BG sessions, max 5 -> toast_launch_cap, cli.started == []
async def test_start_untrusted_message():  # FakeCli(start_error=NotTrustedError()) -> text == t("launcher_not_trusted", folder=...)
async def test_start_missing_folder():  # project dir deleted -> toast_project_missing
async def test_rc_found_shows_url_button():  # keyboard[0][0]["url"] == URL, last row -> L:list
async def test_rc_missing_toasts():  # remote_url -> None -> toast == t("toast_launch_no_url")
async def test_open_calls_cli():  # cli.opened == ["62f34698"], toast == t("toast_launch_opened")
async def test_picker_pages_by_ten():  # 12 projects -> 10 L:start buttons + "L:new:10" more button
```

Write each elided body to the assertion in its comment.

- [ ] **Step 2: Run them to make sure they fail.** Run: `uv run pytest tests/test_launcher_menu.py -q`. Expected: FAIL (no `src.launcher.menu`).
- [ ] **Step 3: Implement** `menu.py` and the strings per the rules above. Wrap every `LauncherError` from start/stop/open in `toast_launch_failed(reason=str(exc))` plus a re-rendered list.
- [ ] **Step 4: Run the tests.** Run: `uv run pytest -q`. Expected: all pass, including `test_strings.py` parity and no-Cyrillic.
- [ ] **Step 5: Commit**

```bash
git add src/launcher/menu.py src/core/strings.py tests/test_launcher_menu.py
git commit -m "feat(launcher): Sessions screen and button handling"
```

### Task 6: Wire into commands, Settings and help

**Files:**
- Modify: `src/core/commands.py` (`_settings_keyboard`, `_render_settings`, `handle_text_command`, `handle_callback`)
- Modify: `src/core/strings.py` (`help` and `welcome` in `en` and `ru` list `/sessions` with a one-line description)
- Test: `tests/test_commands.py`, `tests/test_strings.py` (add `"/sessions"` to `_ACTIVE_COMMANDS`)

**Interfaces:**
- Consumes (Task 5): `render_sessions(cfg)` and `handle_launcher_callback(data, cs, cfg)`, imported inside the branches as `from src.launcher import menu as launcher_menu` (a module-level import would be circular).
- `_settings_keyboard(agent_label: str, launcher: bool) -> InlineKeyboard`: when `launcher`, insert `[{"text": t("btn_sessions"), "callback_data": "L:list"}]` directly above the Reset row.
- `/sessions` → `render_sessions(cfg)` when `cfg.launcher.enabled`, else `BridgeReply(t("launcher_disabled"))`.
- `handle_callback`: `data.startswith("L:")` → disabled gives `BridgeReply(t("launcher_disabled"), toast=t("launcher_disabled"))`, else `handle_launcher_callback(data, cs, cfg)`. Put this check first.

- [ ] **Step 1: Write failing tests** in `tests/test_commands.py`:

```python
async def test_settings_has_sessions_button():
    reply = await handle_text_command(_FakeMsg("/settings"), _state(), _cfg())
    assert any(b["callback_data"] == "L:list" for row in reply.keyboard for b in row)

async def test_settings_hides_sessions_when_disabled():
    cfg = dataclasses.replace(_cfg(), launcher=LauncherConfig(enabled=False))
    reply = await handle_text_command(_FakeMsg("/settings"), _state(), cfg)
    assert not any(b.get("callback_data") == "L:list" for row in reply.keyboard for b in row)

async def test_sessions_command_routes_to_launcher(monkeypatch):
    async def fake_render(cfg, **kw): return BridgeReply("SESSIONS")
    monkeypatch.setattr("src.launcher.menu.render_sessions", fake_render)
    assert (await handle_text_command(_FakeMsg("/sessions"), _state(), _cfg())).text == "SESSIONS"

async def test_launcher_callback_routes(monkeypatch):
    seen = []
    async def fake_cb(data, cs, cfg, **kw): seen.append(data); return BridgeReply("X")
    monkeypatch.setattr("src.launcher.menu.handle_launcher_callback", fake_cb)
    await handle_callback(CallbackQuery(..., data="L:list", ...), _state(), _cfg())  # build like existing callback tests
    assert seen == ["L:list"]

async def test_sessions_disabled_reply():  # /sessions with enabled=False -> t("launcher_disabled")
```

- [ ] **Step 2: Run them to make sure they fail.** Run: `uv run pytest tests/test_commands.py tests/test_strings.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** per Interfaces, and add `/sessions` to `help` and `welcome` (en: `/sessions — start, stop or open Claude Code sessions on the laptop`).
- [ ] **Step 4: Run the tests.** Run: `uv run pytest -q`. Expected: all pass, `test_layout.py` included.
- [ ] **Step 5: Commit**

```bash
git add src/core/commands.py src/core/strings.py tests/test_commands.py tests/test_strings.py
git commit -m "feat(launcher): /sessions command and Settings button"
```

### Task 7: Live test, docs and an end-to-end check

**Files:**
- Create: `tests/test_launcher_live.py`
- Modify: `README.md`, `docs/operations.md`, `docs/platform-support.md`, `CONTRIBUTING.md` (only if it lists the test env vars)

- [ ] **Step 1: Write the live test**, skipped unless `AGYTELE_LIVE_CLAUDE_BG=1` and `AGYTELE_LIVE_CLAUDE_BG_DIR` (an existing trusted folder) are set. It creates a uniquely named subfolder (non-git), runs `ClaudeCli(resolve_claude("")).start(...)`, asserts the id appears in `list_sessions()` as background, polls `remote_url` for up to 30 s expecting a URL, runs `stop` (True), and in `finally` runs `rm` via `run_cli` and removes the folder.
- [ ] **Step 2: Run it.** Run: `AGYTELE_LIVE_CLAUDE_BG=1 AGYTELE_LIVE_CLAUDE_BG_DIR=E:/Projects/Z_Testing uv run pytest tests/test_launcher_live.py -v`, with `CLAUDE*`, `CLAUDECODE` and `AI_AGENT` unset in that shell. Expected: PASS. Then check `uv run pytest -q` shows it skipped.
- [ ] **Step 3: Docs.**
  - README: a feature line and the `launcher` config keys.
  - `docs/operations.md`: the Sessions screen, the trust prompt, sessions outliving the bridge, and `claude agents` / `claude stop <id>` from a shell for cleanup.
  - `docs/platform-support.md`: Open on laptop is Windows-only; list/start/stop on Linux are expected but unverified (spec item 4).
- [ ] **Step 4: End-to-end in Telegram.** Restart the bridge (`restart.ps1`), then from the phone: `/sessions` → Start in project → pick a trusted folder → Phone (link opens) → Open (window appears on the laptop) → Stop. Then confirm `claude agents --json` no longer lists it.
- [ ] **Step 5: Commit**

```bash
git add tests/test_launcher_live.py README.md docs/operations.md docs/platform-support.md
git commit -m "docs(launcher): document the Sessions screen; add opt-in live test"
```
