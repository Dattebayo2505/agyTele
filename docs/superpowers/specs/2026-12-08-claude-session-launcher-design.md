# Claude session launcher ("version 2") — design

Date: 2026-12-08 · Status: draft for approval

## Intent

Version 1 of the bridge is a chat: a Telegram chat talks to agy or Claude through ACP
and replies stream back into Telegram. The owner wants a second, separate capability:
**Telegram as a launcher for real Claude Code sessions on the laptop.** From buttons,
they pick a project folder, start a Claude Code session there, see what is running,
stop sessions, open one in a terminal window on the laptop, and get its Remote Control
link to continue on the phone.

Scope rule from the owner: **launcher only.** The bridge never sends prompts to these
sessions and never relays their replies. The conversation happens in Claude Code
itself: in a laptop terminal (`claude attach`) or on the phone (Remote Control).

## Goals

1. A `/sessions` command and a "🚀 Sessions" button in Settings open a Sessions screen
   listing every running Claude Code session from `claude agents --json`.
2. **Start:** "➕ Start in project…" reuses the projects picker. Picking a folder runs
   `claude --bg` there with Remote Control on, and the session starts idle.
3. **Stop:** each background session has a Stop button (`claude stop <id>`).
4. **Open on laptop:** each background session has an Open button that opens a new
   Windows Terminal window running `claude attach <id>` in the session's folder.
5. **Phone:** each background session has a Phone button that fetches its Remote
   Control URL and replies with a URL button.
6. Works no matter which agent (agy or claude) the chat is set to, and while a chat
   turn is running.

## Non-goals

- Sending prompts or relaying replies (that is version 1).
- Model / mode / effort pickers for launched sessions. Claude Code's own settings
  (`~/.claude/settings.json`) apply; the owner changes them inside the session.
- Stopping or controlling interactive (hand-opened terminal) sessions.
- An initial prompt at start.
- Persisting anything about launched sessions in bridge state.
- "Open on laptop" on Linux/macOS (the button is hidden there).
- Visible-terminal sessions started directly in `wt.exe` (rejected approach B).

## Anti-goals (failure even if it "works")

- Starting a session in a folder that wasn't offered by the picker (no free-typed paths).
- A Stop button that kills an interactive session, leaving a dead terminal window.
- Launcher calls that block or queue behind chat turns, or that change a chat's
  agent, session or folder.
- Launched sessions inheriting the bridge's `CLAUDE*` / `CLAUDECODE` / `AI_AGENT` env
  vars (these masked behaviour in earlier probes).
- Version 1 behaviour changing for anyone who never taps the new button.
- `src/core/` importing `src/agents/claude` directly (same rule as the agents spec).

## Constraints

- Claude Code ≥ 2.1.339 (the version probed). `--bg`, `agents --json`, `stop`,
  `logs` and `attach` are new CLI features; their output format may change between
  versions, so parsing must fail soft (see Error handling).
- `claude --bg` refuses folders Claude Code hasn't trusted yet ("Workspace not
  trusted. Run claude in <dir> once and accept the trust prompt", exit 1). Trust
  carries down from a trusted parent folder, but not into a nested git repo.
- Telegram callback data ≤ 64 bytes. Short ids are 8 hex characters, so they fit.
- Windows and POSIX both supported for list/start/stop/phone (`platform_compat`).
- The bridge runs as a scheduled task (`InteractiveToken`, hidden). Probed: `--bg`
  from such a task works, and sessions survive the task exiting and
  `Stop-ScheduledTask`.
- Baseline test suite must stay green (`uv run pytest`).

## Approaches considered

- **A. Claude Code background sessions (`claude --bg`) — chosen by the owner**, plus
  an "Open on laptop" button. The list comes live from `claude agents --json`, Stop
  is `claude stop`, Open is `claude attach` in a new terminal window. Sessions are run
  by Claude Code's own background service, outside the bridge's process tree, so they
  survive bridge restarts. Cost: depends on a young CLI feature.
- B. Visible terminal windows (`wt.exe -d <dir> claude --session-id <uuid>`). A window
  appears immediately, but `wt.exe` gives no PID, stopping means killing processes
  matched by command line, a killed tab stays open as a dead window, and it only works
  while logged in.
- C. Reuse version 1's ACP adapter without the chat. No new CLI dependency, but
  sessions die with every bridge restart and there's no laptop window. It is version 1
  with the chat hidden.

**Which sessions to list:** all of them, including background sessions the owner
started by hand on the laptop (owner's decision). This keeps the bridge stateless.

## Probe findings (2026-12-08, Claude Code 2.1.339, Windows 11)

- `claude agents --json`: JSON array, exit 0, about 0.5 s. Lists interactive and
  background sessions. Background entry:
  ```json
  {"pid":67760,"id":"62f34698","cwd":"E:\\Projects\\Z_Testing\\zz-agents-probe-tmp","kind":"background","startedAt":1796695426410,"sessionId":"62f34698-fa2a-41c1-b5a2-a0cadaf4baa0","name":"probe1","status":"idle","state":"done"}
  ```
  Interactive entries have no `id` and no `state`. Seen pairs: `busy`/`working`,
  `idle`/`done`, `idle`/`blocked` (started with no prompt). There is no Remote Control
  URL field. `--all` adds stopped sessions without `pid`/`status`.
- `claude --bg --name X`: returns in about 1.3 s (about 3 s when it also has to start
  the background service, which prints "Starting background service…" to stderr; not
  an error). Stdout first line: `backgrounded · 62f34698 · X`, plus
  ` (idle — send a prompt to start)` when there's no prompt. The short id is the first
  8 hex characters of the session UUID. `--session-id` is ignored with a warning.
- `--remote-control [name]` takes an optional value: a prompt placed right after it
  becomes the RC name. Always pass an explicit name.
- The Remote Control URL (`https://claude.ai/code/session_…`) appears only in
  `claude logs <id>`, which prints the raw terminal screen (about 100 KB of ANSI
  codes and redrawn frames). It only appears when `--remote-control` was passed.
- `claude stop <id>`: prints `stopped <id>`, exit 0, idempotent; unknown id exits 1
  (`No session matching…`). The conversation is kept (`--resume <uuid>` works).
- Background sessions run under a per-user `claude.exe daemon run --origin transient`
  service whose parent is WmiPrvSE. It exits about 5 s after the last session ends.
- Killing an interactive session in Windows Terminal leaves the tab open.

## Design

### Layout

New package `src/launcher/`, which is not an `Agent` (it has no turns):

- `src/launcher/cli.py`: the Claude Code CLI wrapper. Async functions `list_sessions()`,
  `start(cwd, name)`, `stop(short_id)`, `remote_url(short_id)`, `open_on_laptop(session)`.
  Pure helpers, unit-tested without a subprocess: `parse_agents_json(text)`,
  `parse_backgrounded(stdout)`, `extract_remote_url(logs_text)` (strip ANSI, last
  `https://claude\.ai/code/session_[A-Za-z0-9_-]+` match), `build_start_argv(...)`,
  `clean_env(environ)`.
- `src/launcher/menu.py`: renders the Sessions screen and handles `L:` callbacks.
  Returns `BridgeReply`, like `commands.py` does.
- `src/core/commands.py`: routes `/sessions` and `L:`-prefixed callbacks to
  `launcher.menu`, and adds the "🚀 Sessions" button to the Settings keyboard.
- `src/core/strings.py`: new strings in every language the file already has (en, ru).
- `src/core/config.py`: new `launcher` section (below).
- `src/core/platform_compat`: a `spawn_terminal(cwd, title, argv, env)` primitive.
  The Windows version uses `wt.exe` (falling back to a new console window running
  `cmd /k`); the POSIX version raises `NotImplementedError` so the menu hides the button.

### Data model

```python
@dataclass(frozen=True)
class LaunchedSession:
    pid: int | None
    short_id: str          # "" for interactive sessions
    session_id: str        # full UUID
    name: str
    cwd: str
    kind: str              # "background" | "interactive"
    status: str            # "busy" | "idle" | ""
    state: str             # "working" | "done" | "blocked" | ""
    started_at: datetime | None
```

Unknown fields are ignored; missing fields become `""`/`None`. An entry without
`kind` or `sessionId` is skipped and logged once.

### Sessions screen

```
Claude sessions (2 running)
🟢 agyTele · idle · 14m        [📱 Phone] [💻 Open] [⏹ Stop]
🟡 Z_Testing · working · 3m     [📱 Phone] [💻 Open] [⏹ Stop]
👁 agyTele (terminal) · idle    (read-only)
[➕ Start in project…] [🔄 Refresh] [← Settings]
```

- One text line per session plus one button row per background session. Icons:
  🟢 idle/done, 🟡 working, ⏸ blocked (waiting for a prompt or a permission answer;
  the CLI doesn't tell these apart), 👁 interactive.
- Sorted newest first, at most 10 shown, with "…and N more" after that.
- Folder names are escaped like `_code_safe` in `commands.py`.
- No sessions: "No Claude sessions running." plus the Start button.

### Callbacks

| Data | Action |
|---|---|
| `L:list` | Re-render the Sessions screen (Refresh, and the Settings button). |
| `L:new` / `L:new:<offset>` | Projects picker for launching, paged by 10 like `nav:projects`. |
| `L:start:<dir_hash>` | Start a session in that folder, then re-render the list with a toast. |
| `L:stop:<short_id>` | `claude stop`, then re-render the list with a toast. |
| `L:open:<short_id>` | Open on laptop and toast "Opened on the laptop". |
| `L:rc:<short_id>` | Fetch the RC URL and turn the message into a phone card: a URL button plus "← Sessions". |

`<short_id>` must match `^[0-9a-f]{8}$` and `<dir_hash>` the existing `_DIR_HASH_RE`;
anything else gets the existing "unknown choice" toast. Before Stop/Open/Phone, the id
is looked up in a fresh `agents --json`; if it's gone or isn't `kind == "background"`,
the reply is a "session no longer running" toast plus a re-rendered list.

### Starting

1. The folder list is `registry.get("claude").list_projects()`, plus the chat's
   current folder if it isn't in that list. If the Claude adapter is unavailable and
   the list is empty, show the chat's current folder only, or "No projects" with a
   hint to open Claude in a folder once.
   `list_projects()` starts the Claude ACP adapter if it isn't running yet, even in an
   agy-only chat. That's accepted: it's the same cost as opening Claude's Projects
   picker today.
2. On `L:start:<dir_hash>`, re-fetch the same list and match the hash, as the existing
   `newchat:` handler does. Refuse if the folder no longer exists (existing
   `toast_project_missing`).
3. Refuse if `max_sessions` background sessions are already running.
4. Run, with cwd = the folder, env = `clean_env(os.environ)`, a 30 s timeout, and the
   Windows `no_window_kwargs()`:
   `claude --bg --name <folder> --remote-control <folder>`
5. Exit 0 with a `backgrounded · <id>` line → toast "Started <folder>" and re-render.
   "Workspace not trusted" in stdout or stderr → message: "Claude Code hasn't
   trusted this folder yet. Open `claude` in it once on the laptop and accept the
   prompt." Anything else → a short error with the first stderr line.

`<folder>` is the folder's base name. Duplicate names are fine because everything
afterwards uses the short id.

### Stopping

`claude stop <short_id>`, 15 s timeout. Exit 0 → toast "Stopped <name>"; exit 1 with
"No session matching" → "Already stopped". The toast says the conversation is kept
and can be resumed with `claude --resume`.

### Phone

`claude logs <short_id>`, 15 s timeout, then `extract_remote_url`. Found → the Sessions
message is edited into "<name> on your phone" with a URL button (reuse `phone_button`)
and a "← Sessions" button (`L:list`). This is an edit rather than a new message
because `BridgeReply` can only edit the tapped message or toast. Not found → toast "No
phone link yet: Remote Control may still be connecting. Try again in a few seconds."
Nothing is cached: the URL is re-read on every tap.

### Open on laptop

`spawn_terminal(cwd=session.cwd, title=session.name, argv=[claude, "attach",
short_id], env=clean_env(...))`. On Windows:
`wt.exe -w new -d <cwd> --title <name> <claude> attach <id>`. `wt.exe` hands the tab
to the Windows Terminal process, so the window isn't a child of the bridge. `wt.exe`
treats `;` as a command separator, so escape it as `\;` in the title and folder. If `wt.exe`
isn't found, start `cmd /k <claude> attach <id>` with a new console window. The
button is shown only when `spawn_terminal` is supported on the platform.

### Config

New optional section; old configs keep working:

```json
"launcher": {
  "enabled": true,
  "claude_path": "",
  "max_sessions": 5
}
```

- `enabled: false` hides the Settings button and makes `/sessions` reply "disabled".
- `claude_path: ""` → find `claude` on PATH (`shutil.which`). On Windows this resolves
  `claude.exe` in `~/.local/bin`.
- `max_sessions` counts running background sessions only (any origin), range 1–20.

### Error handling

- Every CLI call is an async subprocess with a timeout, so it never blocks the event
  loop or a chat turn. On timeout the process tree is killed (`kill_process_tree`).
- `claude` missing, or `agents --json` exits non-zero or doesn't print a JSON array →
  the Sessions screen shows "Claude Code background sessions aren't available:
  <reason>. Needs Claude Code 2.1.339 or later." with only Refresh and Settings.
- A JSON shape that doesn't parse is logged at warning level with the first 200
  characters of output, never shown raw to the chat.
- Launcher callbacks pass through the existing `is_authorized` gate in the daemon,
  unchanged.

### Tests

- `tests/test_launcher_cli.py`: the parsers, against fixtures captured from the probe
  (`tests/fixtures/claude_agents.json`, a `backgrounded` stdout, a trimmed ANSI
  `logs` sample containing an RC URL), the argv builder (RC name always present, no
  `--session-id`), and `clean_env` (strips `CLAUDE*`, `CLAUDECODE`, `AI_AGENT`, keeps
  PATH).
- `tests/test_launcher_menu.py`: rendering and callback routing with a fake CLI. Cover
  empty list, mixed kinds (interactive gets no buttons), the cap, untrusted folder,
  stale id, invalid callback data, and the platform without `spawn_terminal`.
- `tests/test_commands.py`: the Settings button and `/sessions` routing; nothing else
  in `commands.py` changes behaviour.
- `tests/test_config.py`: the `launcher` section's defaults and validation.
- An optional live test (skipped unless `AGYTELE_LIVE_CLAUDE_BG=1`) that starts,
  lists, reads logs and stops a session in a temp folder under a trusted parent.

### Docs

README (feature list, config section), `docs/operations.md` (the Sessions screen, the
trust prompt, sessions outliving the bridge, `claude agents` / `claude stop` from a
shell), `docs/platform-support.md` (Open on laptop is Windows-only),
`config.example.json` (the `launcher` section).

## Left to the builder (verify before coding)

1. `claude attach <id>` in a new window: closing the window leaves the session running
   (expected but unprobed); what happens with two attaches to the same session; that
   it works from the bridge's hidden scheduled-task process.
2. `--bg --remote-control <name>` with no prompt: how soon the RC URL appears in
   `logs`, so the "not yet" toast wording is right.
3. `claude --bg` started from the bridge's own process (asyncio subprocess with
   `CREATE_NO_WINDOW`), not a PowerShell script as probed.
4. `claude --bg` on Linux, for `platform-support.md`; list/start/stop are meant to
   work there.
5. The `state` value while waiting on a permission prompt (assumed `blocked`).
6. Whether `claude agents --json` output contains anything sensitive that shouldn't be
   logged at warning level (it holds paths and names only in the probe).

## My calls (owner to check)

- `/sessions` command and a Settings button as the entry points.
- Folders come from Claude's project list plus the chat's current folder.
- Sessions start idle with Remote Control on and no initial prompt; Claude Code's own
  settings decide model, mode and effort.
- Cap of 5 running background sessions, configurable.
- Stop is a single tap with no confirmation, because the conversation is kept.
- Phone link is fetched on tap, not shown as a URL button in the list, and it replaces
  the Sessions message with a phone card that has a "← Sessions" button.
- Interactive sessions are listed read-only.

## Verification results (2026-12-08)

Claude Code 2.1.339, Windows 11, run unattended from a script with `CLAUDE*`,
`CLAUDECODE` and `AI_AGENT` stripped, in a fresh non-git folder under a trusted parent.

1. **Start from the bridge's own kind of process** (item 3): `asyncio.create_subprocess_exec`
   with `CREATE_NO_WINDOW` and a cleaned env → exit 0 in 2.5 s (background service cold
   start). Stdout is UTF-8 (`·` is `C2 B7`): `backgrounded · <id> · lp (idle — send a prompt
   to start)` followed by four indented hint lines. Stderr: `Starting background service…`.
2. **RC URL delay** (item 2): the `https://claude.ai/code/session_…` URL appeared in
   `claude logs <id>` 4.1 s after start returned. The "not yet" toast wording stands.
3. **Attach in a new window** (item 1): `wt.exe -w new -d <dir> --title lp claude attach <id>`
   opens a window. A second attach to the same session also opens its own window. Closing
   a window (WM_CLOSE) leaves the session listed as `kind: background`, `idle`/`blocked`.
   `claude attach` replaces the window title with its own, so `--title` only shows until the
   TUI starts. The content of the second attach window wasn't inspected (unattended run),
   and attach from the hidden scheduled task is still unprobed.
4. A fresh no-prompt session reports `status: idle`, `state: blocked`, as in the probe.
