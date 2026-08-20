# Settings Projects & Chat Navigation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace `📁 Conversations` in the `/settings` menu with `📁 Projects`, displaying the 10 most recently used project directories in descending order of activity, and opening a sub-menu showing `➕ New chat` on top and the 5 most recent chats for the chosen directory.

**Architecture:**
SQLite `conversation_summaries.db` is queried to aggregate distinct workspace directories ordered by their most recent conversation activity timestamp. An 8-character deterministic MD5 hash token indexes each directory path to keep callback payloads strictly under Telegram's 64-byte limit. When a project is selected, the bot presents a project-specific view with `➕ New chat` as the topmost option and up to 5 most recent conversations. Selecting either a chat or new chat configures `ChatState` (`conversation_id`, `has_session`, and `chat_dir`) and navigates back to `/settings` with a confirmation toast.

**Architecture Diagram:**

```mermaid
graph TD
    Settings["/settings Menu"] -->|Taps '📁 Projects'| ProjectsList["Projects List (Top 10 Dirs)"]
    ProjectsList -->|Taps Directory Button (proj:hash)| ProjectView["Project View (proj:hash)"]
    ProjectView -->|Taps '➕ New chat'| NewChatAction["Reset Session & Set chat_dir to Project"]
    ProjectView -->|Taps Conversation (P:cid)| ChatAction["Set Session, conversation_id & chat_dir"]
    ProjectView -->|Taps '← Back to projects'| ProjectsList
    NewChatAction -->|Toast Confirmation| Settings
    ChatAction -->|Toast Confirmation| Settings
```

**Tech Stack:** Python 3.11+, SQLite3, pytest, Telegram Bot API.

---

### Task 1: Update Localization Strings (`src/strings.py`)

**Files:**
- Modify: [src/strings.py](file:///E:/Projects/Telegrammables/agyTele/src/strings.py)
- Test: [tests/test_strings.py](file:///E:/Projects/Telegrammables/agyTele/tests/test_strings.py)

- [ ] **Step 1: Write the failing test**

Add tests to `tests/test_strings.py` asserting the existence and expected content of new keys in all supported languages (`en` and `ru`):
```python
def test_projects_strings_defined_in_all_languages():
    for lang in ("en", "ru"):
        assert "btn_projects" in STRINGS[lang]
        assert "btn_new_chat" in STRINGS[lang]
        assert "btn_back_to_projects" in STRINGS[lang]
        assert "projects_title" in STRINGS[lang]
        assert "project_chats_title" in STRINGS[lang]
        assert "project_chats_none" in STRINGS[lang]
        assert "toast_new_chat_started" in STRINGS[lang]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_strings.py -k test_projects_strings_defined_in_all_languages`
Expected: FAIL with KeyError on missing strings.

- [ ] **Step 3: Implement string additions in `src/strings.py`**

Update `src/strings.py`:
- In English (`en`):
  - `"btn_projects": "📁 Projects",`
  - `"btn_new_chat": "➕ New chat",`
  - `"btn_back_to_projects": "← Back to projects",`
  - `"projects_title": "📁 **Select a project:**\n\nChoose a project directory used with agy:",`
  - `"project_chats_title": "📁 **Project:** `{project}`\n\nSelect a conversation or start a new chat:",`
  - `"project_chats_none": "No conversations found in this project.",`
  - `"toast_new_chat_started": "New chat started in {project}",`
- In Russian (`ru`):
  - `"btn_projects": "📁 Проекты",`
  - `"btn_new_chat": "➕ Новый диалог",`
  - `"btn_back_to_projects": "← Назад к проектам",`
  - `"projects_title": "📁 **Выберите проект:**\n\nВыберите рабочую папку проекта agy:",`
  - `"project_chats_title": "📁 **Проект:** `{project}`\n\nВыберите диалог или начните новый:",`
  - `"project_chats_none": "В этом проекте нет сохранённых диалогов.",`
  - `"toast_new_chat_started": "Начат новый диалог в {project}",`

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_strings.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/strings.py tests/test_strings.py
git commit -m "feat: add localization strings for projects and chat navigation"
```

---

### Task 2: Implement Project & Conversation Discovery (`src/commands.py`)

**Files:**
- Modify: [src/commands.py](file:///E:/Projects/Telegrammables/agyTele/src/commands.py)
- Test: [tests/test_commands.py](file:///E:/Projects/Telegrammables/agyTele/tests/test_commands.py)

- [ ] **Step 1: Write the failing tests**

Add unit tests to `tests/test_commands.py` with mock SQLite database:
```python
def test_get_recent_projects_from_db(tmp_path):
    db_file = tmp_path / "conversation_summaries.db"
    # Create test SQLite db with mock conversation rows
    ...
    projects = _get_recent_projects_from_db(str(db_file))
    assert len(projects) > 0
    assert "dir_path" in projects[0]
    assert "folder_name" in projects[0]
    assert "dir_hash" in projects[0]

def test_get_project_conversations_from_db(tmp_path):
    db_file = tmp_path / "conversation_summaries.db"
    ...
    chats = _get_project_conversations_from_db("E:/Projects/LinkedTrack", str(db_file), limit=5)
    assert len(chats) <= 5
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_commands.py -k "test_get_recent_projects_from_db or test_get_project_conversations_from_db"`
Expected: FAIL with AttributeError (`_get_recent_projects_from_db` not found).

- [ ] **Step 3: Implement discovery helpers in `src/commands.py`**

Implement helper functions:
- `_normalize_workspace_uri(uri: str) -> str`: Unquotes `file:///` and normalizes path separators.
- `_dir_hash(path: str) -> str`: Returns `hashlib.md5(path.lower().encode("utf-8")).hexdigest()[:8]`.
- `_get_recent_projects_from_db(db_path: str | None = None) -> list[dict]`: Queries `conversation_summaries.db`, extracts distinct directories sorted by `MAX(last_modified_time) DESC`, returns list of `{"dir_path": str, "folder_name": str, "dir_hash": str, "last_modified_time": str}`.
- `_get_project_conversations_from_db(target_dir: str, db_path: str | None = None, limit: int = 5) -> list[dict]`: Queries top `limit` rows matching the directory path, sorted by `last_modified_time DESC`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_commands.py -k "test_get_recent_projects_from_db or test_get_project_conversations_from_db"`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/commands.py tests/test_commands.py
git commit -m "feat: implement project directory and conversation discovery helpers"
```

---

### Task 3: Implement Projects & Project Chats Renderers (`src/commands.py`)

**Files:**
- Modify: [src/commands.py](file:///E:/Projects/Telegrammables/agyTele/src/commands.py)
- Test: [tests/test_commands.py](file:///E:/Projects/Telegrammables/agyTele/tests/test_commands.py)

- [ ] **Step 1: Write the failing tests**

Add tests verifying UI keyboards and layouts:
```python
def test_render_projects_picker(monkeypatch, tmp_path):
    # Mock DB with 12 directories
    ...
    reply = _render_projects_picker(cs, offset=0)
    # Check max 10 buttons on page 1, presence of '10 more' button
    ...

def test_render_project_chats_picker(monkeypatch, tmp_path):
    # Mock DB with conversations
    ...
    reply = _render_project_chats_picker(cs, dir_hash="abc12345")
    # Verify topmost button is "➕ New chat"
    assert reply.keyboard[0][0]["text"] == t("btn_new_chat")
    assert reply.keyboard[0][0]["callback_data"].startswith("newchat:")
    # Verify up to 5 chat buttons follow
    # Verify back button is "← Back to projects" with callback "nav:projects"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_commands.py -k "test_render_projects_picker or test_render_project_chats_picker"`
Expected: FAIL.

- [ ] **Step 3: Implement `_render_projects_picker` and `_render_project_chats_picker`**

In `src/commands.py`:
- `_render_projects_picker(cs: ChatState, offset: int = 0) -> BridgeReply`:
  - Retrieves projects via `_get_recent_projects_from_db()`.
  - Slices `[offset : offset + 10]`.
  - For each project, creates button `[●/○ 📁 <folder_name>]` with callback `proj:<dir_hash>`.
  - Appends navigation row (`[← Back to settings]`, `[⬅️ Prev]`, `[10 more ➡️]`).
- `_render_project_chats_picker(cs: ChatState, dir_hash: str) -> BridgeReply`:
  - Resolves `dir_path` from `dir_hash`.
  - Top row: `[{"text": t("btn_new_chat"), "callback_data": f"newchat:{dir_hash}"}]`.
  - Next rows: up to 5 chats, each labeled `[●/○ [DD.MM HH:MM] <title/preview>]` with callback `P:<cid>`.
  - Bottom row: `[{"text": t("btn_back_to_projects"), "callback_data": "nav:projects"}]`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_commands.py -k "test_render_projects_picker or test_render_project_chats_picker"`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/commands.py tests/test_commands.py
git commit -m "feat: implement renderers for projects list and project chats"
```

---

### Task 4: Wire Callbacks and State Management (`src/commands.py`, `src/state.py`)

**Files:**
- Modify: [src/commands.py](file:///E:/Projects/Telegrammables/agyTele/src/commands.py)
- Modify: [src/state.py](file:///E:/Projects/Telegrammables/agyTele/src/state.py)
- Test: [tests/test_commands.py](file:///E:/Projects/Telegrammables/agyTele/tests/test_commands.py)
- Test: [tests/test_state.py](file:///E:/Projects/Telegrammables/agyTele/tests/test_state.py)

- [ ] **Step 1: Write the failing tests**

Add callback query dispatch tests:
```python
def test_handle_callback_nav_projects():
    ...
def test_handle_callback_proj_picker():
    ...
def test_handle_callback_new_chat():
    ...
def test_handle_callback_select_conversation():
    ...
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_commands.py -k "test_handle_callback_nav_projects or test_handle_callback_new_chat"`
Expected: FAIL.

- [ ] **Step 3: Update `handle_callback` and `src/state.py`**

In `src/commands.py`:
- Handle `data == "nav:projects"` and `data.startswith("nav:projects:")` → `_render_projects_picker(cs, offset)`.
- Handle `data.startswith("proj:")` → `_render_project_chats_picker(cs, dir_hash)`.
- Handle `data.startswith("newchat:")` →
  - Resolve `dir_path` from `dir_hash`.
  - Set `cs.conversation_id = ""`.
  - Set `cs.has_session = False`.
  - Set `cs.chat_dir = dir_path` if path exists.
  - Return `BridgeReply(text=rep.text, keyboard=rep.keyboard, toast=t("toast_new_chat_started", project=folder_name))`.
- Handle `data.startswith("P:")` →
  - Lookup conversation in DB or cache to find associated `dir_path`.
  - Set `cs.conversation_id = choice`.
  - Set `cs.has_session = True`.
  - Set `cs.chat_dir = dir_path` if found.
  - Return `BridgeReply(text=rep.text, keyboard=rep.keyboard, toast=t("toast_dialog_selected"))`.

In `src/state.py`:
- Update `_safe_chat_state` to allow valid directories for `chat_dir` (handling both default `chats_root/<chat_id>` and valid absolute paths to selected project directories).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_commands.py tests/test_state.py`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/commands.py src/state.py tests/test_commands.py tests/test_state.py
git commit -m "feat: wire callbacks for project and chat selection and update state handling"
```

---

### Task 5: Full Regression Testing & Verification

**Files:**
- Test: [tests/test_commands.py](file:///E:/Projects/Telegrammables/agyTele/tests/test_commands.py)
- Test: [tests/test_strings.py](file:///E:/Projects/Telegrammables/agyTele/tests/test_strings.py)
- Test: [tests/test_state.py](file:///E:/Projects/Telegrammables/agyTele/tests/test_state.py)

- [ ] **Step 1: Run all test suites**

Run: `uv run pytest tests/test_commands.py tests/test_strings.py tests/test_state.py`
Expected: ALL PASS

- [ ] **Step 2: Verify settings keyboard in live flow**

Run a sanity check script or test verifying the complete cycle:
`/settings` -> `📁 Projects` -> Pick directory -> View `➕ New chat` + 5 chats -> Click `➕ New chat` or chat -> Return to `/settings` with updated state and toast.

- [ ] **Step 3: Commit**

```bash
git add .
git commit -m "chore: complete test verification for projects navigation feature"
```
