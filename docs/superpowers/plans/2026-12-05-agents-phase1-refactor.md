# Agents Phase 1 — agy-only refactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Restructure the bridge into `src/core/`, `src/acp/` and `src/agents/agy/` behind one `Agent` interface, with zero user-visible behaviour change, so a Claude agent can be added in Phase 2.

**Architecture:** Shared code moves to `src/core/`; the ACP protocol client to `src/acp/`; everything agy-specific to `src/agents/agy/`. Core reaches agy only through `src/agents/base.py` types and `src/agents/registry.py`. Mechanical moves come first (each task ends green), then the seams (`AgyAgent`, registry) are introduced and core is rewired.

**Tech Stack:** Python ≥ 3.11, uv, pytest + pytest-asyncio, hatchling.

**Spec:** `docs/superpowers/specs/2026-12-05-per-chat-agents-design.md` (section "Phase 1").

## Global Constraints

- No user-visible behaviour change: same replies, strings, buttons, callback data, footer text, config keys, state.json shape, exit codes.
- Baseline `uv run pytest -q` = **793 passed, 1 skipped**. Every task ends green. Existing tests are relocated or retargeted, never deleted; the final count is 793 + the new tests added here.
- `python -m src.daemon` and `python -m src.control` must keep working (installed systemd units and `bin/` launchers call them).
- `src/core/**` may import only `src.core.*`, `src.acp.*`, `src.agents.base`, `src.agents.registry` — never `src.agents.agy` (or a future `src.agents.claude`).
- Inline comments: 2 brief sentences max, say *why*.
- Work on a branch off `develop` (e.g. `refactor/agents-phase1`); commit after each task.

## Review Focus

1. **Installed service start** — `python -m src.daemon` with a missing config must fail with the config error, not `ModuleNotFoundError` (test in Task 1).
2. **ACP fails to start** — with `backend: "acp"` and a broken agy, turns must still run in print mode (test in Task 6).
3. **`backend: "print"`** — the agent must not start `agy acp` at all (test in Task 6).
4. **Plugin launcher path** — `python -m src.control` must still dispatch (test in Task 1).
5. **Core/agy boundary** — a later edit importing `src.agents.agy` from core must fail CI (test in Task 7).

---

## Module map (used by Tasks 1–5)

| Old | New |
|---|---|
| `src/{daemon,telegram,queue,state,commands,turn,config,media,strings,health,webhook,control,skills_gate,okf_exporter,okf_memory,okf_validator}.py`, `src/platform_compat/` | `src/core/<same name>` |
| `src/acp_client.py` | `src/acp/client.py` |
| `src/acp_permissions.py` | `src/acp/permissions.py` |
| `_iter_lines`, `_kill` from `src/agy_runner.py` | `src/acp/proc.py` (as `iter_lines`, `kill_tree`) |
| `src/agy_options.py` | split: `src/core/options.py` + `src/agents/agy/options.py` |
| `src/agy_runner.py` | `src/agents/agy/print_runner.py` |
| `src/acp_runner.py` | `src/agents/agy/acp.py` (generic helpers → `src/acp/turn.py`) |
| `src/models.py` | `src/agents/agy/models.py` |
| `src/agy_usage.py` | `src/agents/agy/usage.py` |
| `AgyResult` | `src.agents.base.TurnResult` |

Import rewrites are mechanical: write a throwaway script in the scratchpad that, for a given `{old_dotted: new_dotted}` map, rewrites `from X import`, `import X`, `X.attr` and quoted patch targets (`"X.attr"`) across `src/` and `tests/` with a word-boundary regex (`\bsrc\.turn\b` etc.), skipping the two shims. Each task runs it with its slice of the map.

---

### Task 1: Move shared modules into `src/core/` + entry shims

**Files:**
- Move (git mv): the core row of the module map into `src/core/`; create `src/core/__init__.py`
- Create: `src/daemon.py`, `src/control.py` (shims)
- Modify: `pyproject.toml` (`[project.scripts]`), every importer in `src/` and `tests/`
- Test: `tests/test_layout.py`

**Interfaces:**
- Produces: `src.core.daemon.main`, `src.core.control.main` (unchanged bodies); shims re-export `main`.

- [ ] **Step 1: Write the failing tests** in `tests/test_layout.py`:

```python
def test_daemon_shim_runs_core_main(tmp_path):
    env = {**os.environ, "AGY_BRIDGE_CONFIG": str(tmp_path / "missing.json")}
    r = subprocess.run([sys.executable, "-m", "src.daemon"], capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode != 0
    assert "config not found" in r.stderr
    assert "ModuleNotFoundError" not in r.stderr

def test_control_shim_exposes_core_main():
    import src.control, src.core.control
    assert src.control.main is src.core.control.main

def test_daemon_shim_exposes_core_main():
    import src.daemon, src.core.daemon
    assert src.daemon.main is src.core.daemon.main
```

- [ ] **Step 2: Run** `uv run pytest tests/test_layout.py -v` — Expected: the two `is` tests FAIL (`src.core` missing).
- [ ] **Step 3: git mv the core modules, run the rewrite script** with the core slice (`src.daemon`→`src.core.daemon`, …, and `from src import platform_compat` → `from src.core import platform_compat`).
- [ ] **Step 4: Create the shims.** Each is exactly `from src.core.<name> import main` plus `if __name__ == "__main__": main()` — no other code. Point `pyproject.toml` scripts at `src.core.daemon:main` / `src.core.control:main`.
- [ ] **Step 5: Run** `uv run pytest -q` — Expected: 796 passed, 1 skipped.
- [ ] **Step 6: Commit** `refactor(core): move shared modules into src/core with entry shims`

### Task 2: `src/acp/` package

**Files:**
- Move: `src/acp_client.py` → `src/acp/client.py`, `src/acp_permissions.py` → `src/acp/permissions.py`; create `src/acp/__init__.py`
- Create: `src/acp/proc.py`
- Modify: `src/agy_runner.py` (imports helpers back), `tests/test_acp.py`
- Test: `tests/test_acp.py`

**Interfaces:**
- Produces: `src.acp.proc.iter_lines(stream, ...)`, `src.acp.proc.kill_tree(process)` (bodies of `_iter_lines` / `_kill` unchanged); `AcpClient(command: str = "agy", *, args=DEFAULT_ARGS, label: str = "agy acp", cwd=None, ...)`. `self.agy_path` becomes `self.command`; every log/exception string that says "agy acp" uses `self.label` (the default keeps them byte-identical). `AcpConnection` receives the label from the client.

- [ ] **Step 1: Write the failing test** in `tests/test_acp.py`:

```python
async def test_client_uses_injected_command_and_label(...):
    client = AcpClient(sys.executable, args=[FAKE_AGENT], label="fake agent")
    await client.start()
    assert client.command == sys.executable
    await client.close()
    # a start failure names the label
    bad = AcpClient(str(tmp_path / "nope"), label="fake agent", max_starts=1)
    with pytest.raises(AcpStartError, match="fake agent"):
        await bad.start()
```
(Use the module's existing fake-agent fixture/launch helper for `FAKE_AGENT`.)

- [ ] **Step 2: Run** `uv run pytest tests/test_acp.py -v -k injected` — Expected: FAIL (`unexpected keyword 'label'`).
- [ ] **Step 3: git mv + rewrite script** (`src.acp_client`→`src.acp.client`, `src.acp_permissions`→`src.acp.permissions`); move `_iter_lines`/`_kill` into `src/acp/proc.py` under the new names; `agy_runner` and `acp/client.py` import them from there. Rename the constructor parameter; update `tests/test_acp.py` keyword uses of `agy_path=`.
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 797 passed, 1 skipped.
- [ ] **Step 5: Commit** `refactor(acp): protocol client package with injected command`

### Task 3: Split `agy_options.py`

**Files:**
- Create: `src/core/options.py`, `src/agents/__init__.py`, `src/agents/agy/__init__.py`, `src/agents/agy/options.py`
- Delete: `src/agy_options.py`
- Modify: all importers; `tests/test_agy_options.py` (imports only)

**Interfaces (where each name goes; bodies unchanged):**
- `src.core.options`: `EFFORT_LEVELS`, `is_valid_effort`, `ASK_MODE`, `BRIDGE_MODES`, `MODE_ALIASES`, `ACCEPTED_MODES`, `normalize_mode`, `DEFAULT_PRINT_TIMEOUT`, `DEFAULT_PERMISSION_TIMEOUT`, `is_valid_duration`, `parse_duration_seconds`, `is_valid_conversation_id`, plus `dir_hash(path: str) -> str` moved from `commands._dir_hash` (body unchanged; `commands` keeps calling it).
- `src.agents.agy.options`: `split_effort_suffix`, `is_orchestrator_model`, `CLI_MODES`, `resolve_cli_mode`, `skips_permissions`, `ACP_MODE_IDS`, `resolve_acp_mode`, `OUTER_TIMEOUT_GRACE_S`, `normalize_duration_flag`, `outer_timeout_seconds`.
- `src.agents.agy.options` may import from `src.core.options` (`BRIDGE_MODES` etc.); never the reverse.

- [ ] **Step 1: Create both modules, delete the old one, rewrite importers** (name-by-name: a module importing names from both gets two import lines).
- [ ] **Step 2: Run** `uv run pytest -q` — Expected: 797 passed, 1 skipped (the moved functions' existing tests now import from the new modules).
- [ ] **Step 3: Commit** `refactor(options): split bridge contracts from agy CLI options`

### Task 4: `agents/base.py` types + move agy modules

**Files:**
- Create: `src/agents/base.py`, `src/acp/turn.py`
- Move: `src/agy_runner.py` → `src/agents/agy/print_runner.py`; `src/acp_runner.py` → `src/agents/agy/acp.py`; `src/models.py` → `src/agents/agy/models.py`; `src/agy_usage.py` → `src/agents/agy/usage.py`
- Modify: importers in `src/` and `tests/`
- Test: `tests/test_agents_base.py`

**Interfaces — `src/agents/base.py` produces:**

```python
@dataclass
class TurnResult:            # former AgyResult, fields/defaults unchanged
    ...

@dataclass(frozen=True)
class TurnRequest:
    prompt: str
    chat_dir: str
    has_session: bool
    session_id: str          # "" when none
    model: str               # resolved: chat override, else config default, else ""
    mode: str
    effort: str
    timeout: str             # chat /timeout value ("" → default)
    cfg: "Config"

@dataclass
class TurnHooks:
    stop_event: asyncio.Event
    on_event: Callable[[dict], Awaitable[None]] | None = None
    on_permission: Callable[[dict], Awaitable[dict]] | None = None

FailureKind = Literal["final", "retryable", "session_not_found", "invalid_model"]

@dataclass(frozen=True)
class QuotaWindow:           # one /usage line
    group: str
    name: str
    remaining_fraction: float | None
    reset_time: str          # ISO-8601 or ""

class ProjectInfo(TypedDict):   # keys exactly as commands uses them today
    dir_path: str; folder_name: str; dir_hash: str; last_modified_time: str

class SessionInfo(TypedDict):
    conversation_id: str; title: str; preview: str; snippet: str
    last_modified_time: str; workspace_uris: object

@runtime_checkable
class Agent(Protocol):
    name: str
    label: str
    async def start(self, cfg: "Config") -> None: ...
    async def close(self) -> None: ...
    def version(self) -> str: ...                               # blocking; call via to_thread
    async def run_turn(self, req: TurnRequest, hooks: TurnHooks) -> TurnResult: ...
    def classify(self, result: TurnResult) -> FailureKind: ...
    async def list_models(self) -> list[tuple[str, str]]: ...
    fallback_models: list[tuple[str, str]]
    default_model: str
    def list_projects(self) -> list[ProjectInfo]: ...           # blocking
    def list_sessions(self, cwd: str, limit: int = 5) -> list[SessionInfo]: ...
    def session_workspace(self, session_id: str) -> tuple[bool, list[str]]: ...
    def find_session_by_hash(self, h: str) -> str | None: ...
    async def compact(self, session_id: str, cwd: str | None) -> tuple[str, int | None]: ...
    async def usage_report(self) -> list[QuotaWindow] | None: ...
    async def footer_quota(self, model: str) -> str: ...         # "" when none
```

`src.acp.turn` produces `map_usage`, `join_replies`, `REPLY_SEPARATOR`, `text_of` (moved from `acp_runner`, bodies unchanged). The rest of `acp_runner` (`run_agy_acp`, `plan_model`, `apply_settings`, `translate_update`, subagent helpers, `UnknownModelError`) moves whole to `src/agents/agy/acp.py`. Generalising the turn driver waits for Phase 2, when Claude is a second consumer (spec: "builder may refine").

- [ ] **Step 1: Write the failing test** `tests/test_agents_base.py`:

```python
def test_turn_result_defaults_match_former_agyresult():
    r = TurnResult(text="hi", exit_code=0)
    assert (r.stderr, r.usage, r.error, r.finished_reason, r.denied_actions) == ("", None, "", "", ())

def test_turn_request_is_frozen(cfg):
    req = TurnRequest("p", "/d", False, "", "", "auto", "", "", cfg)
    with pytest.raises(dataclasses.FrozenInstanceError):
        req.prompt = "x"

def test_turn_hooks_defaults():
    h = TurnHooks(stop_event=asyncio.Event())
    assert h.on_event is None and h.on_permission is None
```
(Adjust the first assert to `AgyResult`'s actual field defaults.)

- [ ] **Step 2: Run** `uv run pytest tests/test_agents_base.py -v` — Expected: FAIL (module missing).
- [ ] **Step 3: Create `base.py`**, moving `AgyResult` there as `TurnResult`; git mv the four agy modules; create `acp/turn.py`; run the rewrite script (module paths + the `AgyResult`→`TurnResult` rename).
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 800 passed, 1 skipped.
- [ ] **Step 5: Commit** `refactor(agents): base types and agy modules under src/agents/agy`

### Task 5: Extract agy sessions, error classification and quota from core

**Files:**
- Create: `src/agents/agy/sessions.py`, `src/agents/agy/errors.py`
- Modify: `src/agents/agy/usage.py`, `src/core/commands.py`, `src/core/turn.py`
- Test: `tests/test_agy_sessions.py` (relocated DB tests), `tests/test_agy_errors.py` (new), `tests/test_agy_usage.py` (relocated quota tests)

**Interfaces:**
- `src.agents.agy.sessions` (moved from `commands`, bodies unchanged, made public): `default_db_path() -> str`, `recent_projects(db_path: str | None = None) -> list[ProjectInfo]`, `project_conversations(target_dir: str, db_path: str | None = None, limit: int = 5) -> list[SessionInfo]`, `conversation_workspace(cid: str, db_path: str | None = None) -> tuple[bool, list[str]]`, `find_conversation_by_hash(h: str, db_path: str | None = None) -> str | None`, plus the private helpers they use (`_normalize_workspace_uri`, `_extract_workspace_paths`, `_open_db_readonly`, `_top_level_where`, `_query_summaries`).
- `src.agents.agy.errors`: `classify(result: TurnResult) -> FailureKind` built from the phrase lists/regexes and `_NON_RETRYABLE_EXIT_CODES` now in `core/turn.py` (move them). Priority, matching today's loop: `session_not_found` (exit ≠ 0 and conversation-not-found regex) → `invalid_model` (exit ≠ 0 and invalid-model regex) → `final` (non-retryable exit code, `print_timeout`, quota, permanent) → `retryable`.
- `src.agents.agy.usage` gains (moved from `core/turn.py`, bodies unchanged): `quota_from_buckets`, `quota_from_cache_file`, `model_family`, `format_reset_countdown`, `quota_text`, `remaining_pct`, and `to_windows(buckets) -> list[QuotaWindow]` (`name = b.name or b.id or "?"`).
- `core/turn.py` keeps `format_usage_footer(usage, *, llm_calls: int = 1, quota_text: str = "") -> str` (token part unchanged; appends `` • `{quota_text}` `` when non-empty). `core/commands._render_usage` takes `list[QuotaWindow] | None`.

- [ ] **Step 1: Write the failing tests** — relocate the DB tests from `tests/test_commands.py` (lines ~205–560) into `tests/test_agy_sessions.py` calling the new public names; relocate the quota-from-buckets/cache-file assertions of `tests/test_turn.py::test_format_usage_footer` into `tests/test_agy_usage.py` (the token-only assertions stay in `test_turn.py`, calling the new signature). New `tests/test_agy_errors.py`:

```python
@pytest.mark.parametrize("result,kind", [
    (TurnResult("", 1, stderr="conversation abc not found"), "session_not_found"),
    (TurnResult("", 1, stderr="invalid model selection"), "invalid_model"),
    (TurnResult("", 1, stderr="quota exceeded"), "final"),
    (TurnResult("", 1, stderr="UNAUTHENTICATED"), "final"),
    (TurnResult("", 3), "final"),
    (TurnResult("", 1, finished_reason="print_timeout"), "final"),
    (TurnResult("ok", 0), "final"),
    (TurnResult("", 1, stderr="server busy"), "retryable"),
    (TurnResult("", 0, stderr="conversation abc not found"), "final"),
])
def test_classify(result, kind):
    assert classify(result) == kind
```

- [ ] **Step 2: Run** the three test files — Expected: FAIL (names missing).
- [ ] **Step 3: Move the code** per the Interfaces; `core/turn.py`'s retry loop calls `errors.classify` directly for now (rewired through the agent in Task 6); `core/commands.py` calls the `sessions` functions directly for now.
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 809 passed, 1 skipped.
- [ ] **Step 5: Commit** `refactor(agy): sessions, error classification and quota out of core`

### Task 6: `AgyAgent`, registry, and rewiring core

**Files:**
- Create: `src/agents/agy/agent.py`, `src/agents/registry.py`
- Modify: `src/core/turn.py`, `src/core/daemon.py`, `src/core/commands.py`, `tests/conftest.py`, tests that patch moved names
- Test: `tests/test_agy_agent.py`, `tests/test_registry.py`

**Interfaces:**
- `src.agents.registry`: `install(agents: Mapping[str, Agent]) -> None`, `get(name: str) -> Agent` (KeyError if absent), `agent_for(cs: ChatState, cfg: Config) -> Agent` (Phase 1: always `get("agy")`), `all_agents() -> list[Agent]`, `reset() -> None`.
- `src.agents.agy.agent.AgyAgent(agy_path: str = "agy", *, chats_root: Path | None = None)` implements `Agent` with `name = "agy"`, `label = "agy"`:
  - `start(cfg)`: today's `_start_acp_backend` (start `AcpClient(agy_path, cwd=chats_root)` only when `cfg.agy.backend == "acp"`; on `AcpStartError` log and continue without it; `set_active_client`). `close()`: today's `_stop_acp_backend`.
  - `run_turn(req, hooks)`: one attempt = today's loop body before classification — ACP via `run_agy_acp` when `cfg.agy.backend == "acp"` and `acp_client.get_active_client()`; on `AcpStartError` or no client, `run_agy` with the same kwargs as today (print timeout normalised with `normalize_duration_flag`, outer timeout with `outer_timeout_seconds`). Call `run_agy` / `run_agy_acp` / `get_available_models_async` as module-level names imported into `agent.py`, and `usage.fetch_usage` through the module, so tests can patch them there.
  - `classify` = `errors.classify`; `list_models` = `get_available_models_async(agy_path)`; `fallback_models = FALLBACK_MODELS`; `default_model = DEFAULT_MODEL`; session methods delegate to `sessions`; `compact` = today's `_run_compact`; `usage_report` = `to_windows(await usage.fetch_usage(agy_path))` (None stays None); `footer_quota(model)` = today's footer quota logic (buckets via `_fetch_usage_buckets` with its short budget, else legacy cache file); `version()` = today's `_detect_agy_version`.
- `core/turn.py`: `execute_agy` → `execute_turn(tg, chat_id, prompt, msg, cs, cfg)`; `_run_agy_with_retry` → `_run_with_retry(prompt, *, cs, cfg, agent, stop_event, on_event, updater, on_permission)`, keeping the retry schedule, stale-ID clearing and invalid-model fallback, branching on `agent.classify(result)`. The footer uses `await agent.footer_quota(model_name)`.
- `core/commands.py`: `handle_text_command(msg, cs, cfg, *, bot_username=...)` and `handle_callback(cq, cs, cfg)` lose `agy_path` and resolve `agent = registry.agent_for(cs, cfg)`; `_model_keyboard`/`_render_model_picker` take `models` as required (both call sites already pass it); `_effective_model` uses `agent.default_model`; `_resolve_model_hash` uses `agent.list_models()` + `agent.fallback_models`.
- `core/daemon.py`: `main()` builds `AgyAgent(_resolve_agy_path(), chats_root=chats_root)`, `registry.install({"agy": agent})`, `await agent.start(cfg)` where `_start_acp_backend` was, `await agent.close()` where `_stop_acp_backend` was; `agy_path` disappears from `_do_turn`, `_run_turn_locked`, `_drain_queue`, `_process_text`, `run()` and `DaemonInfo` (keep `agy_version`, from `agent.version()`).
- `tests/conftest.py`: autouse fixture → `registry.reset(); registry.install({"agy": AgyAgent("agy")})`, `registry.reset()` on teardown.
- Test retargets: `"src.core.turn.run_agy"`→`"src.agents.agy.agent.run_agy"`, `"src.core.turn.run_agy_acp"`→`"src.agents.agy.agent.run_agy_acp"`, `"src.core.daemon.execute_agy"`→`"src.core.daemon.execute_turn"`, `src.agents.agy.usage.fetch_usage` stays, `src.core.commands.get_available_models_async`→`src.agents.agy.agent.get_available_models_async`; drop `agy_path=` arguments; fake `execute_turn`s lose their `agy_path` parameter; the one sync-`get_available_models` patch in `test_commands.py` passes `models=` instead.

- [ ] **Step 1: Write the failing tests.** `tests/test_registry.py`:

```python
def test_agent_for_returns_installed_agy(cs, cfg):
    a = AgyAgent("agy"); registry.install({"agy": a})
    assert registry.agent_for(cs, cfg) is a

def test_get_unknown_raises():
    registry.reset()
    with pytest.raises(KeyError):
        registry.get("claude")

def test_agy_agent_satisfies_protocol():
    assert isinstance(AgyAgent("agy"), Agent)
```

`tests/test_agy_agent.py`:

```python
async def test_run_turn_falls_back_to_print_when_acp_start_fails(monkeypatch, cfg_acp, req, hooks):
    monkeypatch.setattr(acp_client, "get_active_client", lambda: object())
    async def boom(*a, **k): raise AcpStartError("down")
    printed = TurnResult("from print", 0)
    async def fake_print(**k): return printed
    monkeypatch.setattr("src.agents.agy.agent.run_agy_acp", boom)
    monkeypatch.setattr("src.agents.agy.agent.run_agy", fake_print)
    assert await AgyAgent("agy").run_turn(req, hooks) is printed

async def test_start_with_print_backend_spawns_nothing(monkeypatch, cfg_print):
    monkeypatch.setattr("src.agents.agy.agent.AcpClient", lambda *a, **k: pytest.fail("ACP started"))
    agent = AgyAgent("agy"); await agent.start(cfg_print); await agent.close()
    assert acp_client.get_active_client() is None

async def test_usage_report_none_when_agy_usage_unavailable(monkeypatch):
    async def none(*a, **k): return None
    monkeypatch.setattr("src.agents.agy.usage.fetch_usage", none)
    assert await AgyAgent("agy").usage_report() is None
```

- [ ] **Step 2: Run** both files — Expected: FAIL (modules missing).
- [ ] **Step 3: Implement `registry.py` and `agent.py`** per the Interfaces.
- [ ] **Step 4: Rewire `core/turn.py`, `core/commands.py`, `core/daemon.py`, `conftest.py`, and retarget tests** per the Interfaces.
- [ ] **Step 5: Run** `uv run pytest -q` — Expected: 815 passed, 1 skipped.
- [ ] **Step 6: Commit** `refactor(core): route agy through AgyAgent and the agent registry`

### Task 7: Boundary test, docs, live smoke

**Files:**
- Test: `tests/test_layout.py` (add boundary test)
- Modify: `docs/design.md`, `CONTRIBUTING.md`, `README.md` and any other doc naming old `src/<module>.py` paths (find with `grep -rn "src/[a-z_]*\.py" docs README.md CONTRIBUTING.md SECURITY.md skills`)

- [ ] **Step 1: Write the boundary test:**

```python
def test_core_never_imports_concrete_agents():
    allowed = ("src.core", "src.acp", "src.agents.base", "src.agents.registry")
    for path in Path("src/core").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                   [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for m in mods:
                if m.startswith("src.agents"):
                    assert m.startswith(allowed), f"{path} imports {m}"

def test_no_stale_top_level_modules():
    stale = {"agy_runner", "acp_runner", "acp_client", "acp_permissions", "agy_options", "agy_usage", "models", "turn", "commands"}
    assert not [p.stem for p in Path("src").glob("*.py") if p.stem in stale]
```

- [ ] **Step 2: Run** `uv run pytest tests/test_layout.py -v` — Expected: PASS (if it fails, fix the offending import, not the test).
- [ ] **Step 3: Update docs** to the new paths and add a short "Code layout" section to `docs/design.md`: core / acp / agents, the boundary rule, and that Phase 2 adds `src/agents/claude/`.
- [ ] **Step 4: Run** `uv run pytest -q` — Expected: 817 passed, 1 skipped.
- [ ] **Step 5: Live smoke (needs the owner).** The bridge runs live for the owner, so ask before restarting it. Then `restart.ps1`, send one Telegram message in an existing chat (ACP backend), and confirm: status updates, reply, usage footer, `/settings` → Projects lists agy projects, `/usage` renders. Report results verbatim.
- [ ] **Step 6: Commit** `test(layout): enforce core/agent boundary; docs: new code layout`

---

## Self-review notes

- Spec Phase 1 items 1–5 map to Tasks 1–7. Deviation, flagged to the owner: the generic ACP turn driver (`acp/turn.py`) only gets the shared helpers in Phase 1. The full split waits for Phase 2, when Claude's frames are known.
- `src/core/control.py` keeps its agy doctor checks. It imports nothing from `src.agents`, so the boundary holds; Phase 2 moves those checks behind the agent.
- Expected counts assume the new tests listed: Task 1 +3, Task 2 +1, Task 4 +3, Task 5 +9 (parametrised), Task 6 +6, Task 7 +2. If a relocated test is merged or split, keep the total of original assertions and note the delta in the commit message.
