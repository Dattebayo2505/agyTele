# Specification: Projects & Chat Selector in /settings

## Overview
This specification details replacing the existing `📁 Conversations` option in `/settings` with `📁 Projects`. The feature introduces a 2-level navigation flow:
1. **Projects List**: Displays the 10 most recently visited project directories used with `agy` in descending order of activity.
2. **Project Conversations List**: When a directory is clicked, displays `➕ New chat` on the topmost row followed by the 5 most recent conversations within that project.

---

## 1. User Interface & Workflow

### 1.1 /settings Menu
- The button `btn_projects` is updated from `📁 Conversations` to `📁 Projects` (`"📁 Проекты"` in Russian).
- Tapping `📁 Projects` triggers callback `nav:projects`.

### 1.2 Projects List (`nav:projects`)
- Queries `~/.gemini/antigravity-cli/conversation_summaries.db` to identify unique workspace directory paths.
- Groups conversations by normalized directory path, finding `MAX(last_modified_time)` for each project.
- Sorts directories descending by recent activity and displays the top 10.
- **Button label format**: Folder name only (e.g. `📁 LinkedTrack`), marked with `● ` if it is the current chat's active folder, or `○ ` otherwise.
- **Callback data**: Deterministic 8-character hash `proj:<dir_hash>` to stay well below Telegram's 64-byte `callback_data` limit.
- **Footer**:
  - `[← Back to settings]` (`nav:settings`).
  - Pagination buttons (`[⬅️ Prev]`, `[10 more ➡️]`) if more than 10 project directories exist.

### 1.3 Project Conversations List (`proj:<dir_hash>`)
- Displays message text showing the project path and prompt to select a chat or start new.
- **Topmost row**:
  - `[➕ New chat]` with callback `newchat:<dir_hash>`.
- **Next rows (up to 5)**:
  - 5 most recent conversations in this project directory ordered by `last_modified_time DESC`.
  - Button text: `[DD.MM HH:MM] <Title or Preview>` (truncated to fit button width), marked with `● ` if it is `cs.conversation_id`.
  - Callback: `P:<conversation_id>`.
- If no prior chats exist in the directory:
  - Displays placeholder text and the `➕ New chat` button.
- **Footer**:
  - `[← Back to projects]` (`nav:projects`).

### 1.4 Selection Actions
1. **Selecting a conversation (`P:<conversation_id>`)**:
   - Sets `cs.conversation_id = cid`.
   - Sets `cs.has_session = True`.
   - Sets `cs.chat_dir` to the associated project directory.
   - Returns to `/settings` view with toast `"Conversation selected"`.
2. **Selecting `➕ New chat` (`newchat:<dir_hash>`)**:
   - Sets `cs.conversation_id = ""`.
   - Sets `cs.has_session = False`.
   - Sets `cs.chat_dir` to the associated project directory.
   - Returns to `/settings` view with toast `"New chat started in <folder_name>"`.

---

## 2. Technical Design & Architecture

### 2.1 Directory & Conversation Discovery (`src/commands.py`)
- SQLite query against `conversation_summaries.db`:
  - `SELECT conversation_id, preview, title, workspace_uris, last_modified_time FROM conversation_summaries ORDER BY last_modified_time DESC`
- Helper functions:
  - `_get_recent_projects() -> list[dict]`: Parses `workspace_uris` JSON strings, unquotes `file:///` URLs, normalizes OS paths, groups by path, computes latest activity timestamp, and returns sorted projects with deterministic 8-char MD5/SHA256 hashes.
  - `_get_project_conversations(dir_path: str, limit: int = 5) -> list[dict]`: Retrieves the top `limit` most recent conversations for a specific directory.
  - `_render_projects_picker(cs: ChatState, offset: int = 0) -> BridgeReply`: Builds the Projects keyboard.
  - `_render_project_chats_picker(cs: ChatState, dir_hash: str) -> BridgeReply`: Builds the Project Chats keyboard (`➕ New chat` + 5 chats).

### 2.2 Callback Handling (`handle_callback`)
- `nav:projects` / `nav:projects:<offset>` → `_render_projects_picker(cs, offset)`
- `proj:<dir_hash>` → `_render_project_chats_picker(cs, dir_hash)`
- `newchat:<dir_hash>` → Resolves directory from `dir_hash`, sets `cs.chat_dir = dir_path`, `cs.conversation_id = ""`, `cs.has_session = False`, returns `_render_settings` with confirmation toast.
- `P:<conversation_id>` → Finds conversation's project directory, sets `cs.chat_dir = dir_path`, `cs.conversation_id = cid`, `cs.has_session = True`, returns `_render_settings` with confirmation toast.

### 2.3 State Management & Path Safety (`src/state.py`)
- Update `_safe_chat_state` in `src/state.py` to allow valid absolute directories for `chat_dir` when projects are switched (preserving path validation to ensure directory exists or is valid absolute path without command injection risks).

### 2.4 Localization (`src/strings.py`)
- Update English and Russian dictionaries with keys:
  - `btn_projects`: `"📁 Projects"` / `"📁 Проекты"`
  - `btn_new_chat`: `"➕ New chat"` / `"➕ Новый диалог"`
  - `btn_back_to_projects`: `"← Back to projects"` / `"← Назад к проектам"`
  - `projects_title`: `"📁 Select a project:\n\nChoose a project directory used with agy:"` / `"📁 Выберите проект:\n\nВыберите рабочую папку проекта agy:"`
  - `project_chats_title`: `"📁 Project: {project}\n\nSelect a conversation or start a new chat:"` / `"📁 Проект: {project}\n\nВыберите диалог или начните новый:"`
  - `project_chats_none`: `"No conversations found in this project."` / `"В этом проекте нет сохранённых диалогов."`
  - `toast_new_chat_started`: `"New chat started in {project}"` / `"Начат новый диалог в {project}"`

---

## 3. Testing Strategy
- Add unit tests in `tests/test_commands.py`:
  - Test `/settings` keyboard has `📁 Projects` button.
  - Test `nav:projects` renders list of project directories in descending order of visit.
  - Test `proj:<hash>` renders `➕ New chat` as the topmost button and up to 5 most recent chats.
  - Test clicking `newchat:<hash>` resets conversation ID and switches working directory.
  - Test clicking `P:<cid>` sets conversation ID and project directory.
  - Test string localization in both English and Russian.
