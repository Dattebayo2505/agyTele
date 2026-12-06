# Per-chat agents: agy and Claude Code — design

Date: 2026-12-05 · Status: draft for approval

## Intent

The bridge drives only `agy` today. The owner wants a chat to be able to run a
**Claude Code** session instead, in the same project folders, from Telegram — and
to continue that same session on their phone (Remote Control) or in a desktop
terminal (`claude --resume`) whenever they like.

Scope rule from the owner: **Claude gets what agy does now, nothing more.** The one
agreed exception is a "Continue on phone" button for the Remote Control link.

The code is to be compartmentalised: shared Telegram/queue/state code in one place,
each agent's code in its own folder behind one interface, so neither agent leaks
into the shared code.

## Goals

1. Each Telegram chat chooses its agent (`agy` or `claude`) from Settings, switchable
   any time without a restart. Different chats may use different agents at once.
2. A Claude chat has parity with an agy chat: streamed status (thinking, tools,
   subagents), Stop, turn timeout, approval buttons in `ask` mode, model / mode /
   effort pickers, Projects picker with past sessions per folder, resume, `/reset`,
   `/compact`, `/usage`, per-turn usage footer, retries, files/media handling.
3. A Claude session started by the bridge shows its Remote Control link as a
   "Continue on phone" URL button, and is resumable from a desktop terminal.
4. Code layout: `src/core/` (shared), `src/acp/` (protocol, shared), and
   `src/agents/agy/`, `src/agents/claude/` behind `src/agents/base.py`.

## Non-goals

- Claude features agy doesn't have: Claude's own `auto` (classifier) mode, fast mode,
  ultracode, steering, cost display, per-session MCP config, worktrees.
- A Claude print-mode (`claude -p`) backend or fallback.
- Mirroring turns taken on the phone or in the terminal into Telegram.
- Changing the config file's existing keys (new keys only; old configs keep working).

## Anti-goals (failure even if it "works")

- Phase 1 changes any user-visible behaviour of the agy bridge.
- `src/core/` imports anything from `src/agents/agy` or `src/agents/claude`
  directly (only `src/agents/registry.py` and `src/agents/base.py` types).
- Installed services break: existing systemd units and launchers run
  `python -m src.daemon` / `-m src.control`.
- The bridge silently forks a Claude session's history by replying from a stale copy
  after the session was continued elsewhere.

## Constraints

- Python ≥ 3.11, uv-managed; the Claude adapter is a Node package
  (`@agentclientprotocol/claude-agent-acp`, probed at 0.115.0 with Claude Code
  2.1.337, Node 26). It uses the user's existing Claude login.
- Baseline: 793 tests pass, 1 skipped (`uv run pytest`). Phase 1 must end on the
  same suite, green, with only import paths / patch targets updated.
- Telegram callback data ≤ 64 bytes (existing hashing helpers apply).
- Windows and POSIX both supported (`platform_compat`).

## Approaches considered

**Transport to Claude**

- **A. ACP via `claude-agent-acp` — chosen.** Reuses the ACP client, approval buttons,
  cancel, session list/resume. Cost: a Node dependency.
- B. `claude -p --output-format stream-json` per turn. No way to answer approvals from
  Telegram, so `ask` mode is impossible — breaks parity.
- C. Python Claude Agent SDK in-process. Workable, but a new event translation and no
  reuse of the ACP work.

**Folder layout**

- Light: shared files stay at `src/`, only agent code moves. Less churn.
- **Full — chosen by the owner:** shared files move into `src/core/` too, so the tree
  reads as core + protocol + agents.

**Agent choice granularity:** per chat (chosen) vs one global config value.

## Probe findings (2026-12-05, scratch client against the adapter)

- `initialize` → `loadSession`, `sessionCapabilities`: list, resume, close, fork,
  delete; prompt images supported.
- `session/new` returns `modes` (`default`, `acceptEdits`, `plan`, `auto`,
  `bypassPermissions`) and `configOptions`: `model` (category `model`: `default`,
  `opus`, `sonnet`, `fable`, `haiku`, plus pinned IDs), `effort` (category
  `thought_level`: default/low/medium/high/xhigh/max), `fast`, `ultracode`, `mode`.
  The initial mode comes from the user's Claude settings (here `bypassPermissions`).
- `session/list` with no `cwd` returns every session (terminal-started ones too) with
  `sessionId`, `cwd`, `title`, `updatedAt`. Sessions appear only after a first prompt.
  The `cwd`-filtered form returned nothing in the probe because the probe sent a
  malformed path — unverified.
- `session/prompt` result carries `usage` (`inputTokens`, `outputTokens`,
  `cachedReadTokens`, `cachedWriteTokens`). Notifications include
  `agent_message_chunk`, `session_info_update` (title), `available_commands_update`,
  and `usage_update` with `used`/`size` (context window), `cost`, and
  `_meta._claude/rateLimit.unifiedWindows.{five_hour,seven_day}.{utilization,resetsAt}`.
- Sending `/compact` as a prompt compacts the session (`end_turn`).
- With the user's Remote Control default on, the first reply chunk is
  `> **Remote Control connected:** Continue this session from claude.ai/code or the
  Claude mobile app: https://claude.ai/code/session_…` followed by a
  `/remote-control off` hint.

## Design

### Layout (full)

```
src/
  daemon.py, control.py     # 2-line entry shims -> src.core.*; keep installed services working
  core/
    daemon.py telegram.py queue.py state.py commands.py turn.py config.py
    media.py strings.py health.py webhook.py control.py skills_gate.py
    okf_exporter.py okf_memory.py okf_validator.py options.py platform_compat/
  acp/
    client.py               # from acp_client.py; command line injected, no agy wording
    turn.py                 # generic ACP turn driver (pump, cancel, permission, timeout)
    permissions.py          # from acp_permissions.py (Telegram approval buttons)
    proc.py                 # _iter_lines/_kill, moved out of agy_runner
  agents/
    base.py                 # Agent protocol + shared dataclasses (below)
    registry.py             # name -> Agent instance; lazy start; availability
    agy/
      agent.py  acp.py  print_runner.py  options.py  models.py  usage.py
      sessions.py           # agy SQLite conversation DB (from commands.py)
      errors.py             # quota / not-found / invalid-model phrase matching
    claude/                 # phase 2
      agent.py  acp.py  options.py  models.py  usage.py  sessions.py  remote.py
```

`core/options.py` keeps the bridge-level contracts from `agy_options.py` (bridge modes,
durations, ID validation). agy-only parts (effort suffix, orchestrator, `--mode`
mapping, ACP mode IDs) go to `agents/agy/options.py`. `acp_runner.py` splits into the
generic driver (`acp/turn.py`) and agy specifics (`plan_model`, `apply_settings`,
subagent shape → `agents/agy/acp.py`), so Claude reuses the driver.

### The interface (`agents/base.py`)

Core talks to agents only through this (names indicative, builder may refine):

```python
class Agent(Protocol):
    name: str                       # "agy" | "claude"
    label: str                      # "agy" | "Claude" (user-facing)
    caps: AgentCaps                 # modes, effort levels, has_print_fallback, ...
    async def start(self) -> None: ...      # idempotent; lazy
    async def close(self) -> None: ...
    def available(self) -> tuple[bool, str]: ...   # (ok, reason) for the Settings UI
    async def run_turn(self, req: TurnRequest, hooks: TurnHooks) -> TurnResult: ...
    async def list_models(self) -> list[tuple[str, str]]: ...
    def list_projects(self) -> list[Project]: ...
    def list_sessions(self, cwd: str, limit: int) -> list[SessionSummary]: ...
    def session_workspace(self, session_id: str) -> tuple[bool, list[str]]: ...
    async def compact(self, session_id: str, cwd: str) -> CompactOutcome: ...
    async def quota(self) -> list[QuotaWindow] | None: ...   # /usage and footer
    def classify(self, result: TurnResult) -> FailureKind: ...
```

- `TurnResult` is today's `AgyResult`, renamed and moved; fields unchanged.
- `TurnHooks` carries `on_event`, `on_permission`, `stop_event`.
- **Event vocabulary** stays what `turn.py` consumes today (`init`, `result`,
  `step_update` with `step_type` thinking/tool/subagent/subagent_child/agent_response).
  `acp_runner.translate_update` already maps ACP into it; formalise it in `base.py`
  and have each agent emit it.
- `FailureKind`: ok, quota, permanent, session_not_found, invalid_model, retryable,
  timeout, stopped. Core keeps the retry schedule (3 instant + 7 × 5 s) and the
  invalid-model fallback; agents only classify. agy's phrase lists move to
  `agents/agy/errors.py`.
- `QuotaWindow(name, used_fraction, resets_at)`. Core formats the footer and
  `/usage`; agy maps its buckets (by model family, as today), Claude maps
  `five_hour` / `seven_day`.

### Phase 1 — agy-only refactor (no behaviour change)

1. Create `src/core`, `src/acp`, `src/agents/{base,registry}.py`, `src/agents/agy/`;
   move files per the layout; leave `src/daemon.py` and `src/control.py` as shims
   (`from src.core.daemon import main` + `if __name__ == "__main__": main()`);
   update `pyproject.toml` scripts to the new paths.
2. `AcpClient` takes its argv (`agy acp --process-per-session` passed in by the agy
   agent); log/error wording becomes agent-neutral, parameterised by label.
3. Introduce `AgyAgent` implementing the protocol; `core/turn.py`, `core/daemon.py`,
   `core/commands.py` call the registry/agent instead of `run_agy`, `run_agy_acp`,
   `agy_usage`, `agy models`, the SQLite helpers and `agy conversations compact`.
   The registry has one agent; every chat resolves to it.
4. Update tests: imports and `monkeypatch` targets (e.g. `src.turn.run_agy` ×27,
   `src.daemon.execute_agy` ×20) to the new seams. Prefer patching the agent object
   over module paths so phase 2 doesn't churn them again.
5. Done when: full suite green with the same count (793 + 1 skipped; moved tests
   count the same), a grep shows no `agents.agy` import under `src/core`, and a live
   smoke turn through the bridge works in ACP and print backends.

### Phase 2 — Claude agent

**Config.** New keys only:

```json
"agent": "agy",                        // default agent for chats with none set
"claude": { "adapter_path": "", "model": "" }
```

`adapter_path` defaults to `claude-agent-acp` on PATH; env `CLAUDE_ACP_BIN`
overrides (mirrors `AGY_BIN`). Shared keys that live under `agy` today
(`chats_root`, `default_workdir`, `mode`, `permission_timeout`) stay there and apply
to both agents.

**State.** `ChatState` gains `agent` ("" → config default). Model, effort and
conversation become per-agent: `agents: {"agy": {model, effort, conversation_id,
has_session}, "claude": {...}}`. Folder, mode, timeout, photo toggle and turn count
stay shared. Loading old state maps the existing flat fields into `agents.agy`
(lossless; saving writes the new shape). Switching agent keeps the folder, keeps each
agent's model/effort, and **clears the target agent's conversation** (a new session
starts), because sessions don't transfer between agents.

**Settings UI.** New "Agent: agy / Claude" button on the Settings keyboard → picker
with both agents; an unavailable agent is shown disabled with its reason (e.g.
adapter not found). Model, effort, mode and Projects pickers show the current chat's
agent. Status shows the agent. User-facing strings that say "agy" take the agent
label; new strings are added for every language in `core/strings.py`.

**Claude transport.** One long-lived adapter process, started lazily on first Claude
use and kept running; many sessions on it (no `--process-per-session`). If it can't
start, Claude turns reply with the reason; there is no print fallback.

**Settings mapping (Claude).**

| Bridge | Claude ACP |
|---|---|
| mode `auto` | `bypassPermissions` |
| mode `accept-edits` | `acceptEdits` |
| mode `plan` | `plan` |
| mode `ask` | `default` (approvals → Telegram buttons) |
| model | config option `model` |
| effort | config option `effort` (category `thought_level`) |
| timeout | turn timeout → `session/cancel`, as agy ACP does |

Settings are applied on every new or resumed session (the adapter starts in the
user's Claude default mode, which may be `bypassPermissions`). Failure to enter
`plan` or `default` aborts the turn (never run more permissively), as agy does.

**Models.** From the `model` config option of the most recent `session/new`; at
adapter start the agent opens and closes one throwaway session to fill the cache
(no tokens are spent; no session file is written). Static fallback: default, opus,
sonnet, fable, haiku.

**Sessions / Projects picker.** `session/list` (no `cwd`), grouped by `cwd` for the
projects list and filtered per folder for the conversation list, newest first,
with titles. Terminal-started sessions appear too (that is parity with agy's DB,
which also lists sessions not started by the bridge).

**Session lifetime and freshness.** The bridge keeps a Claude session open
indefinitely — no idle timeout — so the Remote Control link keeps working. It closes
a session only on `/reset`, choosing another session or project, switching agent,
adapter crash, or bridge shutdown. Before each turn on an open session, the agent
compares the session's `updatedAt` from `session/list` with the value it recorded
after its own last turn; if newer (continued in the terminal or on the phone), it
`session/close`s and resumes it from disk, then applies settings and sends the
prompt. Docs tell the user to drive a session from one place at a time.

**Remote Control button (`agents/claude/remote.py`).** Detect the
"Remote Control connected" chunk (regex on the `claude.ai/code/session_…` URL),
strip it and its `/remote-control off` hint from the reply text, remember the URL
per chat in memory, and attach a "📱 Continue on phone" URL button to the reply that
first carries it, and to `/settings` status while the session is open. No URL → no
button (Remote Control off).

**Usage.** Footer tokens from the prompt result's `usage`; context window from
`usage_update.size` instead of the hard-coded table. Quota from the last
`_claude/rateLimit` snapshot (five-hour and seven-day windows). `/usage` shows that
snapshot with its age, or "No Claude usage seen yet — send a message first."

**`/compact`.** Sends `/compact` as a prompt to the chat's session; maps
`end_turn` → done, errors → failed, timeout → timed out (existing strings).

**Subagents.** Claude's Task/Agent tool calls map onto the `subagent` /
`subagent_child` events. Capture real frames into a test fixture first (as
`tests/fixtures/acp_subagent_frames.json` was for agy).

**Shared prompt features.** The skills gate (`skills_gate.py`) and OKF memory
(`okf_memory.py`) stay in core and apply to Claude turns unchanged: Claude Code loads
the same user plugins and SessionStart hooks, so the gate is equally needed. Their
"agy" wording takes the agent label.

**Install / docs.** `install.sh` / `install.ps1`: when Node is present, offer
`npm install -g @agentclientprotocol/claude-agent-acp@<pinned>`; otherwise print how
to enable Claude later. README, `docs/design.md`, `docs/operations.md` and
`CLAUDE.md`/agent docs gain the Claude setup (uv path primary; pip-in-venv and conda
routes for the Python side, per house rules) and the one-place-at-a-time note.

**Testing.** Extend `tests/fake_acp_agent.py` with a Claude profile (configOptions,
modes, rate-limit `usage_update`, Remote Control chunk). Unit tests for settings
mapping, state migration, freshness check, RC stripping/button, quota mapping. Live
checks with the real adapter for the verification items below.

## Left to the builder (verify before coding phase 2)

1. Claude subagent frame shape (Task/Agent tool, child `parentToolUseId`).
2. Permission request shape in `default` mode, and that answering it via ACP works.
3. `session/resume` after an external write picks up the new turns from disk.
4. `session/set_config_option` vs `session/set_model` for the model option.
5. `session/list` with a well-formed `cwd` filter (else filter client-side).
6. Whether the Remote Control URL survives a close/resume, or a new one is issued.
7. Where approvals for phone-originated turns go while the bridge holds the session.
   Not mirrored either way (non-goal); just document the observed behaviour.
8. Exact pinned adapter version at implementation time.

Calls made without the owner (correct if wrong): entry shims kept; tests stay flat in
`tests/`; folder is shared across agents but conversations are per agent; lazy adapter
start; throwaway session for the model list; `/usage` shows the last snapshot.

## Verification results (2026-12-06)

The eight "left to the builder" items were probed against the real adapter. Results and
their effect on the design are recorded in
`docs/superpowers/plans/2026-12-06-agents-phase2-claude.md` ("Verification results").
In short: subagents run in the background unless the adapter gets
`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` (now set, which matches agy's in-turn behaviour);
the model is a config option (`session/set_model` doesn't exist); close + resume picks
up turns taken elsewhere, as long as the bridge hasn't prompted its stale copy first; the
Remote Control URL survives a resume. Frames: `tests/fixtures/claude_acp_frames.json`.
