"""User-facing message catalogue.

English is the only shipped language. The `"language"` config key and the
`set_language`/`t` lookup stay so another catalogue can be added later.

Only strings the Telegram user sees belong here. Log messages stay in
English at their call sites: they are read by operators, not end users,
and `docs/operations.md` quotes them verbatim.

The active language is process-wide state set once at startup by
`src.core.daemon.main`. The bridge serves one configured language per process,
so threading a language argument through every call site would add
plumbing without adding capability.
"""
from __future__ import annotations

DEFAULT_LANGUAGE = "en"
SUPPORTED_LANGUAGES: tuple[str, ...] = ("en",)

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        # ── Prompt steering ────────────────────────────────────────────
        # Appended to every prompt. agy's system prompt ignores the
        # account's preferred-language setting, so the reply language is
        # steered explicitly here.
        "prompt_language_directive": (
            "\n\n[Please respond in English.]"
        ),

        # ── /start and /help ───────────────────────────────────────────
        "welcome": (
            "👋 Hi! I'm your Telegram bot for Antigravity.\n\n"
            "Send me any message and I'll pass it to the {agent} agent. "
            "Each chat or topic gets its own separate session.\n\n"
            "Commands: /start · /help · /status · /info · /settings · /model · /effort · "
            "/timeout · /mode · /reset · /stop · /queue · /usage · /compact · /image · "
            "/files · /tree · /thinking · /sessions"
        ),
        "help": (
            "📖 Antigravity bridge help\n\n"
            "Send any text to talk to {agent}.\n\n"
            "Commands:\n"
            "/status   — system and current chat summary\n"
            "/settings — control panel with buttons\n"
            "/model    — choose a model (overrides the chat's settings)\n"
            "/effort   — choose an effort level (low/medium/high/xhigh/max)\n"
            "/timeout  — agent run timeout (e.g. 30m, 1h, 0 = unlimited)\n"
            "/mode     — choose a mode (auto, accept-edits, plan or ask)\n"
            "/reset    — start a clean {agent} session for this chat\n"
            "/stop     — stop the running agent task\n"
            "/queue    — show the message queue\n"
            "/usage    — show remaining {agent} quota\n"
            "/compact  — compact the current conversation's context\n"
            "/info     — same as /status\n"
            "/image on|off — turn photo processing on or off\n"
            "/files    — list recent files (/files clean empties the inbox)\n"
            "/tree     — the work folder as a tappable HTML file tree\n"
            "/thinking — thinking-process display info\n"
            "/sessions — start, stop or open Claude Code sessions on the laptop\n"
            "/start, /help — show these messages\n\n"
            "Per-chat settings take priority over config.json."
        ),

        # ── Status ─────────────────────────────────────────────────────
        "status_session_active": "active (continuing)",
        "status_session_fresh": "clean (new session)",
        "status": (
            "🟢 Antigravity bridge status\n"
            "Agent:      {agent}\n"
            "Model:      {model}  [{model_src}]\n"
            "Mode:       {mode}  [{mode_src}]\n"
            "Effort:     {effort}\n"
            "Timeout:    {timeout}\n"
            "\n"
            "This chat:\n"
            "  Session:  {session}\n"
            "  Turns:    {turns}\n"
            "  Folder:   `{workdir}`"
        ),

        # ── Start menu (after a fresh start, until an agent is picked) ──
        "start_menu_started": "🟢 **Bridge started.** Pick an agent and a project for this chat.",
        "start_menu_title": "👋 **Pick an agent and a project for this chat.**",
        "start_menu_pick_first": "👋 **Pick an agent first,** then send your message again.",
        "start_menu_picks": "Agent: {agent}\nProject: {project}",
        "start_menu_not_chosen": "not chosen",
        "btn_start_choose_agent": "🤖 Choose agent",
        "btn_start_choose_project": "📁 Choose project",
        "start_agent_picker": "🤖 **Choose an agent for this chat:**",
        "start_claude_picker": (
            "🤖 **How do you want to use Claude?**\n\n"
            "💬 Telegram bridge chat: talk to Claude here; replies come back to this chat.\n"
            "📱 Remote Control session: start a Claude Code session on the laptop and "
            "continue it on your phone."
        ),
        "btn_start_claude_chat": "💬 Telegram bridge chat",
        "btn_start_claude_rc": "📱 Remote Control session",
        "start_project_picker": "📁 **Choose a project folder for this chat:**",
        "start_no_projects": (
            "📁 No projects yet. Open an agent in a folder on the laptop once, "
            "or pick an agent and work in this chat's own folder."
        ),
        "toast_start_project": "Project: {project}",
        "btn_start_resume": "▶ Resume",
        "btn_start_menu": "🏠 Menu",
        "start_resume_project_picker": "▶ **Resume a conversation in which project?**",
        "start_resume_sessions_title": "▶ Resume in `{project}`:",
        "start_resume_none": "No past conversations in this project.",
        "start_resume_how": "▶ **Continue `{title}` how?**",

        # ── Keyboards ──────────────────────────────────────────────────
        "btn_change_agent": "🤖 Agent: {agent}",
        "agent_picker": "🤖 **Choose the agent for this chat** (now: {current}):",
        "toast_agent_switched": "Switched to {agent}. A new session starts with your next message.",
        "toast_agent_unavailable": "{agent} is unavailable: {reason}",
        "toast_agent_busy": "Finish or stop the current turn before switching agents.",
        "btn_change_model": "🤖 Change model",
        "btn_change_mode": "🛡 Change mode",
        "btn_change_effort": "⚙️ Change effort",
        "btn_projects": "📁 Projects",
        "btn_new_chat": "➕ New chat",
        "btn_back_to_projects": "← Back to projects",
        "btn_reset_session": "🧹 Reset session",
        "btn_continue_on_phone": "📱 Continue on phone",
        "btn_refresh": "🔄 Refresh",
        "btn_default_from_config": "Default (from config)",
        "btn_back_to_settings": "← Back to settings",
        "btn_back": "⬅️ Back",
        "btn_more": "10 more ➡️",
        "btn_prev": "⬅️ Prev",
        "btn_stop": "🛑 Stop",

        # ── Pickers ────────────────────────────────────────────────────
        "effort_picker": "⚙️ Choose an effort level for this chat\n\nCurrent: {current}",
        "model_picker": "🤖 Choose a model for this chat\n\nCurrent: {current}  [{src}]",
        "mode_picker": "🛡 Choose a mode for this chat\n\nCurrent: {current}  [{src}]",
        "projects_title": "📁 **Select a project:**\n\nChoose a project directory used with {agent}:",
        "project_chats_title": "📁 **Project:** `{project}`\n\nSelect a conversation or start a new chat:",
        "project_chats_none": "No conversations found in this project.",
        "projects_none": "No saved conversations",
        "projects_current_chat": "[This chat] {snippet}",

        # ── Command responses ──────────────────────────────────────────
        "effort_set": "⚙️ Effort set to {value}",
        "effort_usage": "⚙️ Usage: /effort low | medium | high | xhigh | max | default",
        "timeout_set": "⏱️ Timeout set to {value}",
        "timeout_usage": "⏱️ Usage: /timeout <duration> (for example: 30m, 1h, 5m)",
        "model_changed": "🤖 Model changed to {value}",
        "model_unavailable_reset": "ℹ️ Model {value} is no longer available; switched this chat back to the default model.",
        "model_unsupported": "⚠️ Unsupported model: {value}",
        "mode_changed": "🛡 Mode changed to {value}",
        "mode_unsupported": "⚠️ Unsupported mode: {value}",
        "reset_done": "🧹 Session reset. The next message will start a clean session.",
        "stop_requested": "🛑 Stopping the agent...",
        "stop_none": "⚠️ No active task to stop.",
        "thinking_unavailable": "💭 Showing the thinking process isn't available in this mode.",
        "thinking_already_hidden": "💭 The thinking process is already hidden.",
        "thinking_unsupported": "💭 The thinking process isn't supported.",
        "compact_unavailable": "🗜️ Context compaction isn't available.",
        "compact_no_conversation": "🗜️ There's no active conversation to compact. Send a message first.",
        "compact_done": "🗜️ Conversation context compacted.",
        "compact_failed": "⚠️ Context compaction failed (code {code}).",
        "compact_timed_out": "⚠️ Context compaction timed out.",
        "usage_title": "📊 {agent} quota",
        "usage_bucket": "• {name}: {percent} remaining{reset}",
        "usage_reset_in": " (resets in {countdown})",
        "usage_unavailable": "📊 Quota information is unavailable right now ({agent} usage failed).",
        "usage_empty": "📊 {agent} reported no quota buckets.",
        "usage_claude_not_seen": "📊 No {agent} quota seen yet. Send a message first, then try /usage again.",
        "usage_claude_group": "{agent} (seen {age} ago)",
        "files_cleaned": "🧹 Removed {count} file(s) from the inbox.",
        "files_no_workdir": "📂 No working folder is set for this chat.",
        "queue_status_unavailable": "📋 The queue isn't running.",
        "image_on": "📸 Photo processing: ON",
        "image_off": "📸 Photo processing: OFF",
        "image_toggle_unavailable": "📸 Photo processing can't be toggled.",
        "files_empty": "📂 The folder is empty.",
        "files_recent": "📂 Recent files:",
        "tree_missing": "📂 The working folder `{path}` doesn't exist.",
        "tree_failed": "🌳 Couldn't build the file tree.",
        "document_send_failed": "⚠️ Couldn't send the file. Try again in a moment.",
        "tree_caption": "🌳 `{folder}` · {folders} folders · {files} files · {size}{branch}",
        "queue_in_logs": "📋 Queue status is available in the server logs.",

        # ── Callback toasts ────────────────────────────────────────────
        "stopping": "Stopping...",
        "toast_stop_sent": "Stop request sent",
        "no_active_task": "No active task",
        "toast_nothing_running": "Nothing is running",
        "toast_session_reset": "Session reset",
        "toast_dialog_selected": "Conversation selected",
        "toast_new_chat_started": "New chat started in {project}",
        "toast_defaults": "Default settings",
        "toast_model": "Model: {value}",
        "toast_effort": "Effort: {value}",
        "toast_mode": "Mode: {value}",
        "toast_unknown_choice": "Unknown choice",
        "toast_project_missing": "Project folder not found",

        # ── Claude session launcher ────────────────────────────────────
        "btn_sessions": "🚀 Sessions",
        "launcher_title": "🚀 Claude sessions ({count} in background)",
        "launcher_none": "🚀 No Claude sessions running.",
        "launcher_more": "…and {count} more",
        "launcher_ago": "{age} ago",
        "launcher_terminal": "(terminal)",
        "launcher_state_idle": "idle",
        "launcher_state_working": "working",
        "launcher_state_waiting": "waiting",
        "launcher_unavailable": "Claude Code background sessions aren't available: {reason}. Needs Claude Code 2.1.339 or later.",
        "launcher_disabled": "The session launcher is turned off in config (launcher.enabled).",
        "launcher_pick_title": "Start Claude in which project?",
        "launcher_no_projects": "No projects yet. Open claude in a folder on the laptop once, then try again.",
        "launcher_not_trusted": "Claude Code hasn't trusted `{folder}` yet. Open claude in it once on the laptop and accept the prompt, then try again.",
        "launcher_phone_title": "📱 `{name}` on your phone",
        "btn_launch_start": "➕ Start in project…",
        "btn_launch_phone": "📱 {n}",
        "btn_launch_open": "💻 {n}",
        "btn_launch_stop": "⏹ {n}",
        "btn_launch_tree": "🌳 {n}",
        "btn_launch_resume": "▶ {n}",
        "btn_back_to_sessions": "← Sessions",
        "toast_launch_started": "Started {name}",
        "toast_launch_stopped": "Stopped {name}. The conversation is kept: ▶ Resume under Stopped brings it back.",
        "toast_launch_already_stopped": "Already stopped",
        "toast_launch_gone": "That session is no longer running",
        "toast_launch_resumed": "Resumed {name}",
        "toast_launch_resume_copy": "Started a copy as {id}: the original was busy",
        "toast_launch_already_running": "That session is already running",
        "toast_launch_not_found": "That session can't be found",
        "toast_launch_cap": "Already {max} sessions running. Stop one first.",
        "toast_launch_failed": "Couldn't do that: {reason}",
        "toast_launch_opened": "Opened on the laptop",
        "toast_launch_no_url": "No phone link yet: Remote Control may still be connecting. Try again in a few seconds.",

        # ── Idle notices ───────────────────────────────────────────────
        "idle_chat": (
            "💤 This chat in `{project}` has been quiet for {duration} ({agent}).\n"
            "Send a message to carry on, or tidy up below."
        ),
        "idle_session": "💤 Claude session `{name}` has been idle for {duration}.",
        "idle_session_waiting": "⏸ Claude session `{name}` has been waiting for input for {duration}.",
        "btn_idle_new_session": "🧹 New session",
        "btn_idle_leave": "🏠 Leave project",
        "btn_idle_settings": "⚙️ Settings",
        "btn_idle_phone": "📱 Phone",
        "btn_idle_open": "💻 Open",
        "btn_idle_stop": "⏹ Stop",
        "btn_idle_resume": "▶ Resume",
        "toast_idle_left": "Left {project}: back in the chat's own folder",
        "toast_idle_no_project": "This chat isn't in a project",
        "toast_idle_busy": "A reply is still running. Try again when it's done.",
        "idle_stopped_session": "⏹ Stopped idle Claude session in `{project}` after {duration} idle.",
        "idle_closed_chat": (
            "⏹ Closed idle {agent} session in `{project}` after {duration} idle. "
            "Your next message picks it up again."
        ),

        # ── Turn lifecycle ─────────────────────────────────────────────
        "initializing": "Initializing...",
        "thinking": "🔄 Thinking...",
        "executing_tool": "🛠 Running: {tool}{extra}",
        "composing_reply": "💬 Composing a reply...",
        "retry_instant": "🔄 Error / server busy, retrying now ({attempt}/{total})…",
        "retry_delayed": "🌐 Server busy, retrying in {delay}s ({attempt}/{total})…",
        "stopped_by_user": "[Stopped by user]",
        "executing_subagent": "🤖 Subagent: {tool}{extra}",
        "executing_subagents": "🤖 Subagents ({count}): {names}",
        "subagent_activity": "🤖 A subagent is working...",
        "subagent_waiting_answer": "❓ A subagent is waiting for your answer",

        # ── Permission requests (ACP backend) ──────────────────────────
        "permission_request": "🔐 {agent} asks for permission:\n{action}",
        "permission_allowed": "✅ Allowed: {action}",
        "permission_denied": "⛔ Denied: {action}",
        "permission_timed_out": "⌛ No answer, denied: {action}",
        "permission_cancelled": "🚫 Request cancelled: {action}",
        "btn_perm_allow_once": "✅ Allow once",
        "btn_perm_allow_always": "♾ Always allow",
        "btn_perm_reject": "⛔ Deny",
        "toast_permission_allowed": "Allowed",
        "toast_permission_denied": "Denied",
        "toast_permission_expired": "This request is no longer pending",

        # ── Queue ──────────────────────────────────────────────────────
        "queue_updated": "⏳ Message updated (queue #{position})",
        "queue_full": "🚫 The queue is full. Please try again shortly.",
        "queue_position": "⏳ Queued (position #{position}). Processing will start soon…",

        # ── Daemon replies ─────────────────────────────────────────────
        "turn_timed_out": "⚠️ Timed out waiting for a reply.",
        "turn_stopped": "🛑 Execution stopped.",
        "agy_failed": (
            "⚠️ {agent} exited with an error (code {code}). "
            "If this keeps happening, try /reset"
        ),
        "empty_reply": "(empty reply)",
        "rate_limited": "⏳ Too many messages. Please wait {wait}s.",
        "internal_error": (
            "❌ An internal bridge error occurred while handling your request. "
            "Please try again."
        ),
        "internal_error_toast": "❌ Internal error. Please try again.",

        # ── Media ──────────────────────────────────────────────────────
        "photo_too_large": "📸 Photo is too large (max 10MB)",
        "photo_download_error": "⚠️ Photo upload error: {error}",
        "file_too_large": "📎 File is too large (max 20MB)",
        "unsupported_format": "⛔ Unsupported format: {name}",
        "file_download_error": "⚠️ Upload error: {error}",
    },
}

# The "/" menu Telegram shows in the message box, registered at startup via
# setMyCommands. Names are lowercase without the slash; keep in step with "help".
BOT_COMMANDS: dict[str, list[tuple[str, str]]] = {
    "en": [
        ("status", "System and current chat summary"),
        ("settings", "Control panel with buttons"),
        ("model", "Choose a model for this chat"),
        ("effort", "Choose an effort level"),
        ("mode", "Choose a mode: auto, accept-edits, plan or ask"),
        ("reset", "Start a clean session for this chat"),
        ("stop", "Stop the running agent task"),
        ("queue", "Show the message queue"),
        ("usage", "Show remaining agent quota"),
        ("compact", "Compact the conversation's context"),
        ("timeout", "Agent run timeout, e.g. 30m, 1h, 0 = unlimited"),
        ("image", "Turn photo processing on or off"),
        ("files", "List recent files (/files clean empties the inbox)"),
        ("tree", "The work folder as a tappable file tree"),
        ("thinking", "Thinking-process display info"),
        ("sessions", "Start, stop or open Claude Code sessions"),
        ("info", "Same as /status"),
        ("help", "Full help"),
        ("start", "Welcome message"),
    ],
}

_active_language = DEFAULT_LANGUAGE


def bot_commands() -> list[tuple[str, str]]:
    """The command menu for the active language, as (name, description) pairs."""
    return list(BOT_COMMANDS.get(_active_language, BOT_COMMANDS[DEFAULT_LANGUAGE]))


def set_language(code: str) -> None:
    """Select the catalogue used by `t`. Unknown codes fall back to the default."""
    global _active_language
    _active_language = code if code in STRINGS else DEFAULT_LANGUAGE


def get_language() -> str:
    return _active_language


def t(key: str, /, **params: object) -> str:
    """Look up `key` in the active language and interpolate `params`.

    Falls back to English, then to the key itself, so a missing string
    shows up as a visible marker rather than crashing a turn mid-flight.
    """
    text = STRINGS.get(_active_language, {}).get(key)
    if text is None:
        text = STRINGS[DEFAULT_LANGUAGE].get(key)
    if text is None:
        return key
    if not params:
        return text
    try:
        return text.format(**params)
    except (KeyError, IndexError, ValueError):
        return text
