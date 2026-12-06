# Agents Phase 2 — Claude agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (inline; the owner's default; subagent-driven only if the owner asks) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let each Telegram chat run either agy or Claude Code (via `claude-agent-acp`), chosen in Settings, with Claude matching what agy does today plus a "Continue on phone" button for the Remote Control link.

**Architecture:** The agy ACP turn loop becomes a generic driver in `src/acp/turn.py` that takes a per-agent `AcpProfile`. A new `src/agents/claude/` package implements the `Agent` protocol on top of it. Chat state becomes per-agent (model, effort, session) behind properties, so most of core keeps reading `cs.model` etc. unchanged. Core picks the agent per chat through `src/agents/registry.py`.

**Tech Stack:** Python ≥ 3.11, uv, pytest + pytest-asyncio; Node + `@agentclientprotocol/claude-agent-acp@0.115.0` (Claude Code 2.1.337).

**Spec:** `docs/superpowers/specs/2026-12-05-per-chat-agents-design.md` (Phase 2, plus "Verification results" below, which supersede the spec's "Left to the builder" list).

## Global Constraints

- agy chats behave as before. The only visible changes for them are the new Agent button and the status line naming the agent. Every agy string still reads "agy".
- Baseline `uv run pytest -q` = **820 passed, 1 skipped**; every task ends green.
- `src/core/**` never imports `src.agents.agy` or `src.agents.claude` (the boundary test in `tests/test_layout.py` enforces this).
- Config: new keys only (`agent`, `claude.adapter_path`, `claude.model`); existing configs load unchanged.
- The adapter is launched with env `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` (subagents then finish inside the turn, like agy).
- The Claude session stays open with no idle limit. It is closed only on `/reset`, choosing another session or project, switching agent, adapter crash, or shutdown. Task 5 wires the first three through `Agent.release_session`; an adapter crash or shutdown already drops every session (`AcpClient` clears them on restart and close).
- Inline comments: 2 brief sentences max, say *why*.
- New user-facing strings get `en` and `ru` entries in `src/core/strings.py`.
- Branch off `develop` (e.g. `feat/claude-agent`); commit after each task.

## Verification results (probed 2026-12-05/06, real adapter)

1. **Subagents:** by default Claude runs them in the background, and the result arrives as an out-of-turn message (ending with a `usage_update` whose `_meta._claude/origin.kind == "task-notification"`). With `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` they run inside the turn. Spawn = `tool_call` with `_meta.claudeCode.toolName == "Agent"` (title "Task", `rawInput` filled by later updates: `description`, `subagent_type`). Child calls carry `_meta.claudeCode.parentToolUseId`. Frames: `tests/fixtures/claude_acp_frames.json`.
2. **Approvals (`default` mode):** `session/request_permission` with options `allow-once` (`allow_once`), `allow-with-updates` (`allow_always`), `reject` (`reject_once`); `toolCall` has `name` (e.g. `Write`), `title`, `rawInput`, `kind`. `src/acp/permissions.py` already handles this unchanged.
3. **Reopen after an outside turn:** `session/close` + `session/resume` sees turns written by `claude --resume` in a terminal, in the same adapter process and in a fresh one. If the bridge prompts its stale copy first, it writes a newer branch and the outside turn is lost to it. So the freshness check must run **before** prompting.
4. **Model:** `session/set_model` → `-32601 Method not found`. The model is config option `id: "model"` (category `model`); set it with `session/set_config_option`. `session/new` has no `models` field. Effort is config option `id: "effort"` (category `thought_level`).
5. **`session/list {"cwd": ...}`** filters correctly with a well-formed path; `updatedAt` changes after an outside turn.
6. **Remote Control URL** is the same before and after close/resume. The "Remote Control connected" chunk is the first reply chunk of the first prompt after each new/resume. **Corrected in live verification (2026-12-06):** the chunk arrives right after `session/new`/`session/resume` answers, before any prompt, so the agent reads it from updates outside a turn.
7. **Phone-originated turns:** not testable here; their updates reach the bridge with no subscriber and are dropped (`AcpClient._on_notification`). Document only.
8. **Pinned adapter:** `@agentclientprotocol/claude-agent-acp@0.115.0` (npm latest on 2026-12-06).

## Review Focus

1. **Adapter not installed / Node missing:** Claude shows as unavailable in the picker with the reason; agy chats are unaffected (test in Task 7).
2. **Agent switched mid-turn:** the switch is refused while a turn runs, so the finishing turn can't write into the other agent's settings (test in Task 3).
3. **Session continued on phone/terminal while the bridge holds it:** the next Telegram turn reopens it before prompting (test in Task 5).
4. **Remote Control off:** no chunk, no button, reply text untouched (test in Task 4).
5. **Claude login expired:** classified `final`, not retried 10 times (test in Task 4).
6. **Session dropped (`/reset`, other session, agent switch) while a turn runs:** the close is skipped, so it never cuts the running prompt; ids are still cleared (test in Task 5).

---

### Task 1: Generic ACP turn driver + category-aware config options

**Files:**
- Modify: `src/acp/turn.py`, `src/acp/client.py`, `src/agents/agy/acp.py`
- Test: `tests/test_acp.py`

**Interfaces:**
- Produces in `src/acp/turn.py`:
  - `class UnknownModelError(Exception)` (moved from `agents/agy/acp.py`; agy re-imports it).
  - `class AcpProfile(Protocol)`: `label: str` (used in error text, agy = `"agy acp"`); `async def open(self, client: AcpClient, *, chat_dir: str, has_session: bool, session_id: str) -> SessionRecord`; `async def apply(self, client: AcpClient, rec: SessionRecord, *, model: str, mode: str, effort: str) -> None` (may raise `UnknownModelError`); `def translate(self, update: dict, seen_tools: set[str]) -> dict | None`.
  - `async def run_acp_turn(client, profile, prompt, *, chat_dir, has_session, model, mode, effort="", session_id="", timeout=None, on_event=None, stop_event=None, on_permission=None) -> TurnResult`. This is the body of today's `run_agy_acp`, with `_open`/`apply_settings`/`translate_update` replaced by the profile's methods and every `"agy acp …"` string built from `profile.label` (`f"{profile.label} error: …"`, `f"invalid model selection (--model {m}): not offered by {profile.label}"`, etc.). With `label="agy acp"` the text is byte-identical to today's.
- `src/agents/agy/acp.py`: `AgyAcpProfile` (label `"agy acp"`, wraps today's `_open`, `apply_settings`, `translate_update`); `run_agy_acp(...)` keeps its signature and calls `run_acp_turn(client, AgyAcpProfile(), ...)`.
- `src/acp/client.py`:
  - `SessionRecord` gains `model_option_id: str = ""` and `thought_level_option_id: str = ""`.
  - `_apply_config_options` matches by `id` **or** `category`. `category == "model"` (or id `model`) fills `available_models` (option values), `current_model`, `default_model` (if empty) and `model_option_id`. `category == "thought_level"` (or id `thought_level`) fills `thought_level`, `thought_levels` and `thought_level_option_id`.
  - `set_model` sends `session/set_config_option {configId: rec.model_option_id, value}` when `model_option_id` is set, else `session/set_model` as today. `set_thought_level` uses `rec.thought_level_option_id or "thought_level"`.

- [ ] **Step 1: Write the failing tests** in `tests/test_acp.py`:

```python
FIXTURES = Path(__file__).parent / "fixtures"
CLAUDE = json.loads((FIXTURES / "claude_acp_frames.json").read_text(encoding="utf-8"))["frames"]

def test_session_record_reads_claude_config_options():
    res = CLAUDE[1]["msg"]["result"]
    rec = session_record_from(res, session_id="", cwd="C:/work", generation=1)
    assert rec.model_option_id == "model" and rec.thought_level_option_id == "effort"
    assert {"default", "opus", "sonnet", "haiku"} <= set(rec.available_models)
    assert rec.current_model == "opus"
    assert "max" in rec.thought_levels and rec.thought_level == "high"
    assert rec.current_mode == "bypassPermissions"

async def test_set_model_uses_config_option_when_offered(monkeypatch):
    client, sent = AcpClient("x"), []
    async def fake_request(method, params, **k): sent.append((method, params)); return {}
    monkeypatch.setattr(client, "request", fake_request)
    rec = SessionRecord("s1", "C:/work", 1, model_option_id="model")
    await client.set_model(rec, "haiku")
    assert sent == [("session/set_config_option", {"sessionId": "s1", "configId": "model", "value": "haiku"})]

async def test_run_acp_turn_errors_use_profile_label(fake_client):
    class P:
        label = "fake"
        async def open(self, client, **k): raise AcpError("boom")
        async def apply(self, *a, **k): ...
        def translate(self, u, seen): return None
    r = await run_acp_turn(fake_client, P(), "hi", chat_dir="C:/w", has_session=False, model="", mode="auto")
    assert r.exit_code == 1 and r.stderr == "fake error: boom"
```
(`fake_client` = any client object; `open` raises before it's used. `test_acp.py` builds its fixture paths inline today, so add the `FIXTURES` constant shown.)

- [ ] **Step 2: Run** `uv run pytest tests/test_acp.py -v -k "claude_config or config_option or profile_label"` — Expected: 3 FAIL.
- [ ] **Step 3: Implement** per the Interfaces.
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 823 passed, 1 skipped (all existing agy ACP tests unchanged).
- [ ] **Step 5: Commit** `refactor(acp): generic turn driver with agent profiles; config options by category`

### Task 2: Config, per-agent chat state, registry resolution

**Files:**
- Modify: `src/core/options.py`, `src/core/config.py`, `src/core/state.py`, `src/agents/base.py`, `src/agents/agy/agent.py`, `src/agents/registry.py`, `src/core/daemon.py` (`_peek_chat_state`), `src/core/turn.py` and `src/core/commands.py` (`cfg.agy.model` sites), `config.example.json`
- Test: `tests/test_config.py`, `tests/test_state.py`, `tests/test_registry.py`, `tests/test_daemon.py`, `tests/fake_agent.py` (new helper, not a test file)

**Interfaces:**
- `src.core.options.AGENT_NAMES: tuple[str, ...] = ("agy", "claude")`.
- Config: `Config.agent: str = "agy"` (top-level key `agent`, must be in `AGENT_NAMES`, else `ConfigError("agent must be one of ['agy', 'claude'], got …")`). `ClaudeConfig(adapter_path: str = "", model: str = "")` as `Config.claude`, from section `claude`. `model` is validated with the same argv-safe regex as `agy.model`. The default `ClaudeConfig()` is used when the section is absent.
- `src/core/state.py`:

```python
@dataclass
class AgentSettings:
    model: str = ""
    effort: str = ""
    conversation_id: str = ""
    has_session: bool = False
    projects: list[dict[str, str]] = field(default_factory=list)
```
  `ChatState(chat_dir, *, agent="agy", mode="", photo_enabled=True, turn_count=0, print_timeout="", agents=None, model="", effort="", conversation_id="", has_session=False, projects=None)`. The legacy keyword arguments seed `agents[agent]`. `agent` is always a concrete name. `model`, `effort`, `conversation_id`, `has_session` and `projects` are read/write properties on `agents[self.agent]` (created on first access). Write `__init__`, `__eq__` and `__repr__` by hand, or use `@dataclass(init=False)` with an explicit `__init__`. Either is fine as long as the constructor above works.
  - Save: `{"chat_dir", "agent", "mode", "photo_enabled", "turn_count", "print_timeout", "agents": {name: asdict(settings)}}`, without top-level `model`/`effort`/`conversation_id`/`has_session`/`projects`.
  - Load: if `agents` is a dict, validate each known name's entry with the existing `_safe_*` helpers (unknown names dropped). Otherwise legacy flat fields → `agents["agy"]`. `agent` not in `AGENT_NAMES` → `"agy"`.
- `Agent` protocol gains `def configured_model(self, cfg: Config) -> str` and `def available(self) -> tuple[bool, str]`. `AgyAgent`: `cfg.agy.model` and `(True, "")`.
- `registry.agent_for(cs, cfg)`: `get(cs.agent)` if installed, else `get("agy")`.
- Core: every `cfg.agy.model` in `core/turn.py` and `core/commands.py` → `agent.configured_model(cfg)`, where `agent = registry.agent_for(cs, cfg)` is already in scope or is resolved.
- `daemon._peek_chat_state(state, chat_id, chats_root, cfg)` creates new chats with `agent=cfg.agent` (thread `cfg` through its callers).
- `tests/fake_agent.py`: `FakeAgent(name="claude", label="Claude", ok=True, reason="")`, a minimal `Agent` implementation (canned `run_turn` result, empty lists, `available()` → `(ok, reason)`) for Tasks 2–3.

- [ ] **Step 1: Write the failing tests:**

```python
# tests/test_state.py
def test_legacy_flat_state_loads_into_agy_settings(tmp_path): ...
    # flat {"chat_dir", "model": "gemini-x", "effort": "high", "conversation_id": "c1", "has_session": true}
    # → cs.agent == "agy"; cs.agents["agy"].model == "gemini-x"; cs.model == "gemini-x"; cs.has_session is True
def test_per_agent_settings_round_trip(tmp_path): ...
    # agent="claude", agents={"agy": AgentSettings(model="g"), "claude": AgentSettings(model="opus", conversation_id="u1")}
    # save → load equal; saved JSON has no top-level "model"
def test_properties_follow_active_agent():
    cs = ChatState("d"); cs.model = "a"; cs.agent = "claude"
    assert cs.model == ""; cs.model = "b"; cs.agent = "agy"; assert cs.model == "a"
def test_unknown_agent_in_state_loads_as_agy(tmp_path): ...

# tests/test_config.py
def test_agent_defaults_to_agy(config_file): assert load_config(config_file).agent == "agy"
def test_unknown_agent_rejected(...): with pytest.raises(ConfigError, match="agent must be one of"): ...
def test_claude_section_parsed(...): ...  # adapter_path "C:/x/claude-agent-acp.cmd", model "sonnet"
def test_claude_model_rejects_leading_dash(...): ...

# tests/test_registry.py
def test_agent_for_uses_chat_agent(cfg): ...      # install agy + FakeAgent("claude"); cs.agent="claude" → FakeAgent
def test_agent_for_falls_back_to_agy(cfg): ...    # cs.agent="claude", only agy installed → agy

# tests/test_daemon.py
def test_new_chat_uses_config_default_agent(...): ...  # cfg.agent="claude" → _peek_chat_state(...).agent == "claude"
```

- [ ] **Step 2: Run** those tests — Expected: 11 FAIL.
- [ ] **Step 3: Implement** per the Interfaces; update `config.example.json` (`"agent": "agy"`, `"claude": {"adapter_path": "", "model": ""}`).
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 834 passed, 1 skipped.
- [ ] **Step 5: Commit** `feat(state): per-agent chat settings, agent config and registry resolution`

### Task 3: Agent picker, agent-aware strings, mid-turn switch guard

**Files:**
- Modify: `src/core/commands.py`, `src/core/strings.py`, `src/core/turn.py`, `src/core/okf_memory.py`, callers of the reworded keys
- Test: `tests/test_commands.py`, `tests/test_strings.py`

**Interfaces:**
- `src.core.turn.is_turn_active(chat_id: int) -> bool` (a turn is active when `ACTIVE_STOPS` has the chat).
- Settings keyboard gets a first row `[{"text": t("btn_change_agent", agent=agent.label), "callback_data": "nav:agent"}]`.
- `nav:agent` → `t("agent_picker", current=agent.label)` with one button per `registry.all_agents()` in `AGENT_NAMES` order: `"✅ {label}"` for the current one, `"🚫 {label}"` when `available()[0]` is false, otherwise the plain label. `callback_data = f"A:{name}"`, plus a back row to `nav:settings`.
- `A:<name>`, in this order: not in `AGENT_NAMES` or not installed → `toast_unknown_choice`; `is_turn_active(chat_id)` → `toast_agent_busy`; same as `cs.agent` → re-render Settings; not available → `t("toast_agent_unavailable", agent=label, reason=reason)`; otherwise `cs.agent = name`, then `cs.has_session = False` and `cs.conversation_id = ""` (they now hit the new agent's settings), then `t("toast_agent_switched", agent=label)`.
- `render_status` gains `agent=agent.label`, and the `status` template shows it on its own line.
- Every catalogue value containing "agy" becomes `{agent}`. That includes `welcome`, `help`, `projects_title`, `usage_title`, `usage_unavailable`, `usage_empty`, `permission_request` and `agy_failed`; keep the key names. Every `t()` call for those keys passes `agent=registry.agent_for(cs, cfg).label`. `acp/permissions.py` receives the label from `execute_turn` (new keyword argument `agent_label` on `ask`). OKF memory text takes the label the same way.
- New keys (en, ru): `btn_change_agent` ("🤖 Agent: {agent}"), `agent_picker` ("🤖 **Choose the agent for this chat** (now: {current}):"), `toast_agent_switched` ("Switched to {agent}. A new session starts with your next message."), `toast_agent_unavailable` ("{agent} is unavailable: {reason}"), `toast_agent_busy` ("Finish or stop the current turn before switching agents.").

- [ ] **Step 1: Write the failing tests** (`FakeAgent("claude", "Claude")` installed next to agy):

```python
def test_settings_keyboard_has_agent_button(cs, cfg): ...   # first row text "🤖 Agent: agy", data "nav:agent"
def test_agent_picker_marks_current_and_unavailable(...): ... # FakeAgent(ok=False) → "🚫 Claude"; agy → "✅ agy"
def test_switch_agent_clears_only_target_session(...):
    # cs.agy: conversation_id "a1", has_session True; claude: conversation_id "c1"
    # tap "A:claude" → cs.agent == "claude", cs.conversation_id == "", cs.agents["agy"].conversation_id == "a1"
def test_switch_agent_refused_during_turn(...): ...         # monkeypatch is_turn_active → True; agent unchanged; busy toast
def test_switch_to_unavailable_agent_shows_reason(...): ... # FakeAgent(ok=False, reason="adapter not found")
def test_status_names_agent(...): ...                       # render_status contains "agy"; after switch, "Claude"
# tests/test_strings.py
def test_no_catalogue_value_hardcodes_agy():  # from src.core.strings import STRINGS
    for lang, cat in STRINGS.items():
        assert not [k for k, v in cat.items() if re.search(r"\bagy\b", v.replace("{agent}", ""))], lang
```

- [ ] **Step 2: Run** — Expected: 7 FAIL.
- [ ] **Step 3: Implement** per the Interfaces (the agy label is "agy", so agy chats read exactly as before).
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 841 passed, 1 skipped.
- [ ] **Step 5: Commit** `feat(ui): per-chat agent picker and agent-aware strings`

### Task 4: Claude ACP profile — settings, translation, Remote Control, rate limits, errors

**Files:**
- Create: `src/agents/claude/__init__.py`, `src/agents/claude/options.py`, `src/agents/claude/acp.py`, `src/agents/claude/errors.py`
- Test: `tests/test_claude_acp.py`

**Interfaces:**
- `options.py`:
  - `CLAUDE_MODE_IDS = {"auto": "bypassPermissions", "accept-edits": "acceptEdits", "plan": "plan", "ask": "default"}`; `resolve_claude_mode(mode) -> str` (unset/invalid → `"bypassPermissions"`, via `core.options.normalize_mode`).
  - `DEFAULT_ADAPTER = "claude-agent-acp"`; `ADAPTER_ENV = {"CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1"}`; `ADAPTER_PACKAGE = "@agentclientprotocol/claude-agent-acp@0.115.0"`.
  - `FALLBACK_MODELS = [("default", "Default"), ("opus", "Opus"), ("sonnet", "Sonnet"), ("fable", "Fable"), ("haiku", "Haiku")]`; `DEFAULT_MODEL = "default"`.
- `acp.py`:
  - `class ClaudeAcpProfile` (one instance per turn), `label = "claude"`.
  - `open`: with a session id → `client.open_session(id, chat_dir)`, re-raising `AcpSessionNotFound(f"Claude session {id} not found ({exc.message})")`; without one → `client.new_session(chat_dir)`. The freshness check lives in the agent (Task 5), not here.
  - `apply`:
    - model `""` → leave it. Not in `rec.available_models` (when that list is non-empty) → `UnknownModelError(model)`. Else `client.set_model` when it differs from `rec.current_model`.
    - effort `""` → leave it. If in `rec.thought_levels` and different → `client.set_thought_level`.
    - mode → `resolve_claude_mode`, `client.set_mode` when it differs. If that fails for `plan` or `default`, re-raise (never run more permissively); otherwise log a warning.
  - `translate(update, seen_tools)`:
    - The tool name is `_meta.claudeCode.toolName`, else `name`, else `title`, else `"unknown"`.
    - `toolName == "Agent"` → `step_type "subagent"` with `subagent_info = {"subagents": [{"role": rawInput.description or "", "type_name": rawInput.subagent_type or ""}]}`. Emit ACTIVE on the first frame, and again whenever `(role, type_name)` changes for an already-seen call. Emit DONE on `completed`/`failed`.
    - A non-empty `_meta.claudeCode.parentToolUseId` → `step_type "subagent_child"`, ACTIVE once, never DONE.
    - Other tools → `step_type "tool"` with `tool_info.parameters = rawInput`.
    - `status` None on an already-seen call → no event.
    - `agent_thought_chunk` → `thinking`.
    - `agent_message_chunk` → `agent_response` with the text after Remote Control stripping. If nothing is left, return `None`.
  - Remote Control: when a chunk contains "Remote Control connected", record `self.remote_url` from `https://claude\.ai/code/session_[A-Za-z0-9]+`, and drop the lines starting `> **Remote Control connected` and `> Run /remote-control` plus the blank lines around them.
  - Rate limits: on every `usage_update`, record `self.rate_limits: dict[str, tuple[float, int]]` from `_meta["_claude/rateLimit"]["unifiedWindows"]` (window → `(utilization, resetsAt)`), when present.
- `errors.py`: `classify(result) -> FailureKind`, same shape as agy's:
  - `session_not_found` when exit ≠ 0 and `Claude session … not found`;
  - `invalid_model` when exit ≠ 0 and `invalid model selection`;
  - `final` for exit codes `(0, 2, 3, 124, 130)`, `finished_reason == "print_timeout"`, and phrases `("not logged in", "authentication", "unauthorized", "please run /login", "usage limit", "rate limit reached", "credit balance is too low")`;
  - otherwise `retryable`.

- [ ] **Step 1: Write the failing tests** `tests/test_claude_acp.py` (replay `tests/fixtures/claude_acp_frames.json` frames 5–24 through `translate`):

```python
FRAMES = json.loads((Path(__file__).parent / "fixtures" / "claude_acp_frames.json").read_text(encoding="utf-8"))["frames"]
UPDATES_BY_INDEX = {i: f["msg"]["params"]["update"] for i, f in enumerate(FRAMES)
                    if f["msg"].get("method") == "session/update"}
UPDATES = [UPDATES_BY_INDEX[i] for i in range(5, 25)]  # one subagent turn: RC chunk .. final usage_update

def test_fixture_turn_translates_to_agy_event_shapes():
    p, seen = ClaudeAcpProfile(), set()
    events = [e for e in (p.translate(u, seen) for u in UPDATES) if e]
    steps = [(e["step_update"]["step_type"], e["step_update"]["state"]) for e in events]
    assert steps[:4] == [("subagent", "ACTIVE"), ("subagent", "ACTIVE"), ("subagent", "ACTIVE"), ("subagent_child", "ACTIVE")]
    assert ("subagent", "DONE") in steps and ("subagent_child", "DONE") not in steps
    assert events[1]["step_update"]["subagent_info"]["subagents"][0]["role"] == "Run echo sub via Bash"
    assert events[2]["step_update"]["subagent_info"]["subagents"][0]["type_name"] == "general-purpose"
    text = "".join(e["step_update"].get("text_delta", "") for e in events)
    assert text == "The subagent ran `echo sub` and reported the output `sub`."

def test_remote_control_chunk_stripped_and_url_recorded():
    p = ClaudeAcpProfile()
    assert p.translate(UPDATES_BY_INDEX[5], set()) is None
    assert p.remote_url == "https://claude.ai/code/session_01TESTFIXTURE0000000000000"

def test_plain_chunk_untouched_without_remote_control():
    p = ClaudeAcpProfile()
    e = p.translate({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "> quote\nhi"}}, set())
    assert e["step_update"]["text_delta"] == "> quote\nhi" and p.remote_url is None

def test_rate_limits_recorded_from_usage_update():
    p = ClaudeAcpProfile(); p.translate(UPDATES_BY_INDEX[7], set())
    assert p.rate_limits == {"five_hour": (0.95, 1796493000), "seven_day": (0.72, 1796706000)}

@pytest.mark.parametrize("mode,expected", [("auto", "bypassPermissions"), ("accept-edits", "acceptEdits"),
                                           ("plan", "plan"), ("ask", "default"), ("", "bypassPermissions")])
def test_mode_mapping(mode, expected): assert resolve_claude_mode(mode) == expected

async def test_apply_rejects_unknown_model(): ...   # rec.available_models ["opus"], model "gpt-9" → UnknownModelError
async def test_apply_refuses_permissive_fallback_for_ask(): ...  # set_mode raises AcpRpcError for "default" → re-raised

@pytest.mark.parametrize("result,kind", [
    (TurnResult("", 1, "Claude session u1 not found (x)"), "session_not_found"),
    (TurnResult("", 1, "invalid model selection (--model x): not offered by claude"), "invalid_model"),
    (TurnResult("", 1, "claude error: Not logged in · Please run /login"), "final"),
    (TurnResult("", 1, "claude connection lost: exited"), "retryable"),
    (TurnResult("", 130, "[stopped by user]"), "final"),
])
def test_classify(result, kind): assert classify(result) == kind
```
(If the exact `steps[:4]` differs because of how the fixture orders its frames, fix the expectation from the fixture, not the code; the role/type/text/DONE asserts are the contract.)

- [ ] **Step 2: Run** `uv run pytest tests/test_claude_acp.py -v` — Expected: FAIL (package missing).
- [ ] **Step 3: Implement** per the Interfaces.
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 857 passed, 1 skipped.
- [ ] **Step 5: Commit** `feat(claude): ACP profile, settings mapping, Remote Control and rate-limit capture`

### Task 5: `ClaudeAgent` — lifecycle, turns, freshness, sessions (async session methods)

**Files:**
- Create: `src/agents/claude/agent.py`, `src/agents/claude/sessions.py`
- Modify: `src/agents/base.py`, `src/agents/agy/agent.py`, `src/core/commands.py` (session-method callers, session release), `tests/fake_acp_agent.py` (Claude profile), `tests/fake_agent.py` (`release_session`)
- Test: `tests/test_claude_agent.py`, `tests/test_agy_agent.py`, `tests/test_commands.py`

**Interfaces:**
- **Protocol change (both agents):** `list_projects`, `list_sessions`, `session_workspace` and `find_session_by_hash` become `async`. `AgyAgent` wraps its sync `sessions.*` calls in `asyncio.to_thread`. In core, the project/conversation pickers become `async def` and the `asyncio.to_thread(agent.…)` calls become plain `await agent.…`.
- `ClaudeAgent(adapter_path: str = DEFAULT_ADAPTER, *, chats_root: Path | None = None)`, `name = "claude"`, `label = "Claude"`, `fallback_models = FALLBACK_MODELS`, `default_model = DEFAULT_MODEL`:
  - `start(cfg)`: store `cfg` only (lazy). `_ensure() -> AcpClient`: on first use, build `AcpClient(resolved_path, args=(), label="claude", cwd=chats_root, env={**os.environ, **ADAPTER_ENV})` and start it. Add the `env: Mapping[str, str] | None = None` parameter to `AcpClient`/`AcpConnection` and pass it to the subprocess. Then open one throwaway `session/new` in `chats_root` to cache `available_models` (value + option `name` as the label), and close it. On `AcpStartError`, remember the reason for `available()` and re-raise.
  - `available()`: `(False, "claude-agent-acp not found (install it or set claude.adapter_path / CLAUDE_ACP_BIN)")` when the path doesn't resolve with `shutil.which`; `(False, "<last start error>")` after a failed start; else `(True, "")`. `resolved_path` order: `CLAUDE_ACP_BIN` env, then `cfg.claude.adapter_path`, then `DEFAULT_ADAPTER`.
  - `close()`: close the client.
  - `configured_model(cfg)` = `cfg.claude.model`; `version()` = the adapter's `agentInfo.version` once started, else `"not started"`.
  - `run_turn(req, hooks)`:
    1. `client = await self._ensure()`; an `AcpStartError` becomes `TurnResult(text="", exit_code=1, stderr=f"claude unavailable: {exc}", error=…)`.
    2. Freshness: when `req.session_id` is attached on the client, compare `updatedAt` from `session/list {"cwd": req.chat_dir}` with `self._seen[req.session_id]`. If they differ, `await client.close_session(id)` so `open` resumes from disk.
    3. `profile = ClaudeAcpProfile()`; `result = await run_acp_turn(client, profile, …)` with the timeout parsed as agy ACP does today.
    4. Afterwards: record `self._seen[sid]` from a fresh `session/list`, `self._remote[sid] = profile.remote_url` when set, and `self._rate = (time.time(), profile.rate_limits)` when non-empty.
  - `classify` = `errors.classify`. `list_models()` = cached list or `fallback_models`.
- `sessions.py`, built on `client.request("session/list", {})`:
  - `recent_projects(client) -> list[ProjectInfo]`: group by `cwd`, newest `updatedAt` first, `dir_hash` via `core.options.dir_hash`. Skip cwds under the OS temp dir.
  - `project_sessions(client, cwd, limit) -> list[SessionInfo]`: the same `dir_hash`; `snippet` = `"[dd.mm HH:MM] title"`, as agy formats it; `workspace_uris` = `[cwd]`.
  - `session_workspace(client, sid)`; `find_session_by_hash(client, h)` using `commands`' short-hash rule (see the Interfaces of `_conversation_callback_data`).
  - Only ids passing `is_valid_conversation_id` are offered.
- `ClaudeAgent.remote_url(session_id: str) -> str` (`""` if none) is added to the protocol; `AgyAgent` returns `""`.
- **Session release.** The protocol gains `async def release_session(self, session_id: str) -> None`:
  - `AgyAgent`: no-op (agy behaves as today).
  - `ClaudeAgent`: when the client is running and the session is attached, `client.close_session(id)`; then drop `_seen[id]` and `_remote[id]`. An `AcpError` is logged as a warning, never raised. It does not touch chat state.
  - Core, `src/core/commands.py`: `async def _drop_session(cs, cfg, chat_id) -> None` clears `cs.has_session`/`cs.conversation_id` (as the sites do today), then awaits `registry.agent_for(cs, cfg).release_session(old_id)` when `old_id` is non-empty and `not is_turn_active(chat_id)`. Commands run outside the chat lock, so closing under a running prompt would fail it.
  - Call sites: `/reset`, callback `R`, `newchat:` → `_drop_session`. `_select_conversation` (takes `chat_id`) releases the previous id when it differs from the chosen one. The `A:<name>` switch (Task 3) releases the **old** agent's session before switching, under the same turn guard, and keeps that agent's stored id so switching back resumes it from disk.
  - `tests/fake_agent.py`: `FakeAgent.release_session` appends to `self.released`.
- `tests/fake_acp_agent.py` gains a `--profile claude` mode: `configOptions` model/effort as in the fixture, `session/set_model` → `-32601`, `session/list` with a settable `updatedAt`, and an optional Remote Control first chunk.

- [ ] **Step 1: Write the failing tests** `tests/test_claude_agent.py` (agent pointed at the fake agent via `adapter_path=sys.executable` + args, or by monkeypatching `_ensure` to return a client on the fake; pick one and use it throughout):

```python
async def test_turn_round_trip_records_remote_url_and_rate_limits(claude_agent, req, hooks): ...
    # fake emits RC chunk + text "hi" + rate-limit usage_update → result.text == "hi";
    # claude_agent.remote_url(sid).startswith("https://claude.ai/code/session_")
async def test_freshness_reopens_session_changed_elsewhere(claude_agent, fake): ...
    # turn 1 on sid; fake bumps updatedAt; turn 2 → fake saw session/close then session/resume before session/prompt
async def test_no_reopen_when_unchanged(claude_agent, fake): ...  # turn 2 without bump → no session/close
async def test_model_set_via_config_option(claude_agent, fake): ...  # req.model "haiku" → fake saw set_config_option model=haiku
async def test_unavailable_when_adapter_missing(tmp_path):
    a = ClaudeAgent(str(tmp_path / "nope")); ok, reason = a.available(); assert not ok and "not found" in reason
async def test_start_failure_turn_is_readable(...): ...  # broken path → exit 1, stderr starts "claude unavailable:"
async def test_recent_projects_groups_by_cwd_skipping_temp(...): ...  # three sessions, two cwds + one under tempfile.gettempdir()
async def test_agy_session_methods_are_async(): ...  # inspect.iscoroutinefunction(AgyAgent.list_projects) etc.
async def test_release_session_closes_and_forgets(claude_agent, fake): ...
    # turn 1 on sid (RC chunk on); release_session(sid) → fake saw session/close; remote_url(sid) == ""

# tests/test_commands.py (FakeAgent("claude") installed, cs.agent = "claude")
async def test_reset_releases_session(...): ...           # cs.conversation_id "c1"; /reset and callback "R" → released == ["c1"] each
async def test_selecting_other_conversation_releases_previous(...): ...  # "c1" open, pick "c2" → released == ["c1"]
async def test_agent_switch_releases_old_session_keeps_id(...): ...      # agy "a1" → tap "A:claude" → agy released ["a1"]; agents["agy"].conversation_id == "a1"
async def test_no_release_during_active_turn(...): ...    # is_turn_active → True; /reset clears ids, released == []
```

- [ ] **Step 2: Run** — Expected: 13 FAIL.
- [ ] **Step 3: Implement** per the Interfaces.
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 870 passed, 1 skipped.
- [ ] **Step 5: Commit** `feat(claude): ClaudeAgent with lazy adapter, freshness check, session listing and release`

### Task 6: Continue-on-phone button, Claude usage/footer, `/compact`

**Files:**
- Create: `src/core/quota.py`
- Modify: `src/agents/agy/usage.py` (import shared helpers), `src/agents/claude/agent.py`, `src/agents/base.py`, `src/core/turn.py`, `src/core/daemon.py`, `src/core/commands.py`, `src/core/strings.py`
- Test: `tests/test_claude_agent.py`, `tests/test_turn.py`, `tests/test_commands.py`

**Interfaces:**
- `src/core/quota.py`: `format_reset_countdown` and `quota_text`, moved from `agents/agy/usage.py` (agy re-imports them; bodies unchanged).
- `Agent` gains `usage_unavailable_key: str` (agy `"usage_unavailable"`, claude `"usage_claude_not_seen"`), used by `/usage` when `usage_report()` returns `None`: `t(agent.usage_unavailable_key, agent=agent.label)`.
- Claude:
  - `usage_report()` → `None` without a snapshot. Otherwise `[QuotaWindow(group, "5-hour limit", 1 - u5, iso(reset5)), QuotaWindow(group, "Weekly limit", 1 - u7, iso(reset7))]` for the windows present (`iso` = UTC `…Z`). `group = t("usage_claude_group", agent=self.label, age=age)` shows how old the snapshot is (the spec asks for its age); `age` is whole minutes, `"12m"`, or `"2h5m"` from an hour up.
  - `footer_quota(model)` → `""` without a snapshot or when it's older than 30 minutes. Otherwise the most-used window as `quota_text(round(u*100), format_reset_countdown(iso(reset)), "Claude 5-hour quota" | "Claude weekly quota")`.
  - `compact(session_id, cwd)`: `_ensure`, open the session if needed (same freshness rule), `client.prompt(sid, [{"type": "text", "text": "/compact"}])`, with a 120 s timeout. `stopReason == "end_turn"` → `("ok", 0)`; timeout → `("timeout", None)`; `AcpError` → `("failed", 1)`; `AcpStartError` → `("spawn_failed", None)`.
- Continue-on-phone:
  - `execute_turn` returns `(text, code, remote_url)`, with `remote_url = agent.remote_url(sid)` after a successful turn. `daemon._do_turn` attaches `[[{"text": t("btn_continue_on_phone"), "url": remote_url}]]` to the reply when `remote_url` is non-empty and differs from the chat's in-memory `_shown_remote_url[chat_id]`, then records it.
  - `/settings` status adds the same URL button row while `agent.remote_url(cs.conversation_id)` is non-empty.
  - `/reset`, a session or project change, and an agent switch clear `_shown_remote_url[chat_id]`.
- New strings (en, ru): `btn_continue_on_phone` ("📱 Continue on phone"), `usage_claude_not_seen` ("📊 No {agent} quota seen yet. Send a message first, then try /usage again."), `usage_claude_group` ("{agent} (seen {age} ago)").

- [ ] **Step 1: Write the failing tests:**

```python
async def test_claude_footer_uses_most_used_window(claude_agent_with_snapshot):
    # snapshot {"five_hour": (0.95, now+2h10m), "seven_day": (0.72, now+3d)}
    assert await claude_agent_with_snapshot.footer_quota("opus") == "Claude 5-hour quota: 95% used (resets in 2h10m)"
async def test_claude_footer_empty_when_snapshot_stale(...): ...   # 31 minutes old → ""
async def test_claude_usage_report_windows(...): ...               # snapshot 12 min old: two windows, remaining 0.05 / 0.28, names as above, group "Claude (seen 12m ago)"
async def test_usage_command_without_snapshot_says_send_first(...): ... # FakeAgent usage_report None, key usage_claude_not_seen
async def test_compact_sends_slash_compact(claude_agent, fake): ...    # fake saw prompt text "/compact"; returns ("ok", 0)
async def test_reply_gets_phone_button_once(...): ...   # two turns, same URL → button only on the first reply
async def test_no_phone_button_without_remote_url(...): ...
async def test_settings_shows_phone_button_while_session_open(...): ...
```

- [ ] **Step 2: Run** — Expected: 8 FAIL.
- [ ] **Step 3: Implement** per the Interfaces.
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 878 passed, 1 skipped.
- [ ] **Step 5: Commit** `feat(claude): continue-on-phone button, quota footer and /usage, /compact`

### Task 7: Daemon wiring, install, doctor, docs, live verification

**Files:**
- Modify: `src/agents/registry.py` (`default_agents`), `src/core/daemon.py`, `src/core/control.py`, `install.sh`, `install.ps1`, `README.md`, `docs/design.md`, `docs/operations.md`, `docs/deployment.md`
- Test: `tests/test_registry.py`, `tests/test_daemon.py`, `tests/test_control.py`

**Interfaces:**
- `registry.default_agents(agy_path, *, chats_root=None) -> dict[str, Agent]` returns `{"agy": AgyAgent(...), "claude": ClaudeAgent(<resolved adapter path>, chats_root=chats_root)}`. Adapter path: `CLAUDE_ACP_BIN` env, else `cfg.claude.adapter_path` (pass `cfg` in), else `DEFAULT_ADAPTER`.
- `daemon.main`: `await agent.start(cfg)` for every installed agent (Claude's start is lazy and cheap), and `await agent.close()` for all on shutdown, each in its own `try` so one failure doesn't stop the rest. The startup log line adds `claude_adapter=<path> available=<bool>`.
- `control.py` doctor: `_check_claude_adapter(report)` → `✓ claude-agent-acp: <path>`, or `• claude-agent-acp not found — Claude chats disabled (npm install -g @agentclientprotocol/claude-agent-acp@0.115.0)`. Informational: it never fails the doctor.
- Installers: if `node`/`npm` are on PATH, ask "Enable Claude Code chats? (installs claude-agent-acp globally) [y/N]" and on yes run `npm install -g @agentclientprotocol/claude-agent-acp@0.115.0`. Otherwise print the same command as a later step.
- Docs:
  - Setup: Node, the npm command, `claude` logged in, `agent`/`claude.*` config keys, `CLAUDE_ACP_BIN`. The Python side keeps uv primary with the pip-in-venv and conda routes.
  - Per-chat Agent button.
  - "Use one place at a time" (Telegram / phone / terminal) with the `claude --resume` hint.
  - Why `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` is set.
  - Phone-originated turns aren't mirrored to Telegram.

- [ ] **Step 1: Write the failing tests:**

```python
def test_default_agents_include_claude(tmp_path, cfg): ...   # keys == {"agy", "claude"}; claude is ClaudeAgent
def test_claude_adapter_path_env_overrides_config(monkeypatch, cfg): ...  # CLAUDE_ACP_BIN wins
async def test_daemon_closes_all_agents_even_if_one_fails(...): ...       # agy.close raises → claude.close still awaited
def test_doctor_reports_missing_adapter_without_failing(...): ...         # report has "claude-agent-acp not found", exit 0
```

- [ ] **Step 2: Run** — Expected: 4 FAIL.
- [ ] **Step 3: Implement** per the Interfaces; update installers and docs.
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 882 passed, 1 skipped.
- [ ] **Step 5: Live verification (needs the owner; it restarts the live bridge and uses Claude quota).** Ask first. Install the adapter, `restart.ps1`, then in a Telegram chat:
  1. Settings → Agent → Claude, then send a message: status updates, a reply, a footer with Claude quota, and a 📱 button.
  2. Open the button on the phone and send a turn there. Back in Telegram, send a message: it continues from the phone turn.
  3. `claude --resume` in the project folder shows the session; send a turn there. Telegram's next message sees it.
  4. Mode `ask` → an approval button appears for a file write.
  5. A subagent request shows subagent status and the result in the same reply.
  6. `/usage` (shows the snapshot age), `/compact`, Projects picker (Claude sessions), Agent → agy and back.
  7. Send a photo and a document: Claude reads them from the chat's inbox and answers about them (no task unit-tests media for Claude).
  8. `/reset`, then open the old 📱 link and record what the phone shows (expected: disconnected; not probed yet).

  Report each result verbatim; anything failing goes back to the owning task.
- [ ] **Step 6: Commit** `feat(claude): wire Claude agent into the daemon; install, doctor and docs`

---

## Self-review notes

- **Spec coverage:**
  - Goals 1–4 → Tasks 2–3 (per-chat choice), 4–6 (parity), 6 (phone button, resumable), 1+5 (layout and generic driver).
  - Spec items "Shared prompt features" → Task 3 (labels); skills gate unchanged.
  - "Install/docs" → Task 7.
  - "Testing" → the fixture, `fake_acp_agent --profile claude`, unit tests per task, and live checks in Task 7.
- **Deviations from the spec, from verification:** background subagents disabled via env (spec assumed in-turn); model set via config option (spec left open); the agent's session methods became async (Claude's session list is an ACP call); the context-window idea is dropped (the footer never shows context, and `get_context_window_size` is unused); Remote Control handling lives in `claude/acp.py` rather than a separate `remote.py`.
- **Counts:** +3, +11, +7, +16 (6 + 5 mode + 5 classify parametrised), +13, +8, +4 → 882.
- **Known flaky (pre-existing):** `tests/test_okf.py::test_attach_memory_isolates_chats` failed once in ~5 runs on 2026-12-06; rerun before blaming a task.
