"""User-facing message catalogue.

English is the default. Russian is preserved because the upstream project
is Russian-first — select it with `"language": "ru"` in config.json.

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
SUPPORTED_LANGUAGES: tuple[str, ...] = ("en", "ru")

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
            "/files · /thinking · /sessions"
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
        "btn_back_to_sessions": "← Sessions",
        "toast_launch_started": "Started {name}",
        "toast_launch_stopped": "Stopped {name}. The conversation is kept: claude --resume picks it up.",
        "toast_launch_already_stopped": "Already stopped",
        "toast_launch_gone": "That session is no longer running",
        "toast_launch_cap": "Already {max} sessions running. Stop one first.",
        "toast_launch_failed": "Couldn't do that: {reason}",
        "toast_launch_opened": "Opened on the laptop",
        "toast_launch_no_url": "No phone link yet: Remote Control may still be connecting. Try again in a few seconds.",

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
    "ru": {
        "prompt_language_directive": (
            "\n\n[Please respond in Russian language. System prompt ignores "
            "preferred language, so always force Russian output.]"
        ),

        "welcome": (
            "👋 Привет! Я твой Telegram-бот для Antigravity.\n\n"
            "Отправь мне любое сообщение, и я передам его агенту {agent}. "
            "Для каждого чата или темы создается своя отдельная сессия.\n\n"
            "Команды: /start · /help · /status · /info · /settings · /model · /effort · "
            "/timeout · /mode · /reset · /stop · /queue · /usage · /compact · /image · "
            "/files · /thinking · /sessions"
        ),
        "help": (
            "📖 Справка по мосту Antigravity\n\n"
            "Отправьте любой текст для общения с {agent}.\n\n"
            "Команды:\n"
            "/status   — сводка по системе и текущему чату\n"
            "/settings — панель управления с кнопками\n"
            "/model    — выбрать модель (переопределяет настройки для чата)\n"
            "/effort   — выбрать уровень effort (low/medium/high/xhigh/max)\n"
            "/timeout  — таймаут работы агента (напр. 30m, 1h, 0 = без лимита)\n"
            "/mode     — выбрать режим (auto, accept-edits, plan или ask)\n"
            "/reset    — начать чистую сессию {agent} для этого чата\n"
            "/stop     — остановить текущую задачу агента\n"
            "/queue    — показать очередь сообщений\n"
            "/usage    — показать оставшуюся квоту {agent}\n"
            "/compact  — сжать контекст текущего диалога\n"
            "/info     — то же, что и /status\n"
            "/image on|off — вкл/выкл обработку фото\n"
            "/files    — список недавних файлов (/files clean очищает папку входящих)\n"
            "/thinking — информация об отображении мышления\n"
            "/sessions — запускать, останавливать и открывать сессии Claude Code на ноутбуке\n"
            "/start, /help — показать эти сообщения\n\n"
            "Настройки для конкретного чата имеют приоритет над config.json."
        ),

        "status_session_active": "активна (продолжение)",
        "status_session_fresh": "чистая (новая сессия)",
        "status": (
            "🟢 Статус моста Antigravity\n"
            "Агент:      {agent}\n"
            "Модель:     {model}  [{model_src}]\n"
            "Режим:      {mode}  [{mode_src}]\n"
            "Effort:     {effort}\n"
            "Таймаут:    {timeout}\n"
            "\n"
            "Этот чат:\n"
            "  Сессия:   {session}\n"
            "  Ходов:    {turns}\n"
            "  Папка:    `{workdir}`"
        ),

        "btn_change_agent": "🤖 Агент: {agent}",
        "agent_picker": "🤖 **Выберите агента для этого чата** (сейчас: {current}):",
        "toast_agent_switched": "Переключено на {agent}. Новая сессия начнётся со следующего сообщения.",
        "toast_agent_unavailable": "{agent} недоступен: {reason}",
        "toast_agent_busy": "Завершите или остановите текущий ход, прежде чем менять агента.",
        "btn_change_model": "🤖 Сменить модель",
        "btn_change_mode": "🛡 Сменить режим",
        "btn_change_effort": "⚙️ Изменить Effort",
        "btn_projects": "📁 Проекты",
        "btn_new_chat": "➕ Новый диалог",
        "btn_back_to_projects": "← Назад к проектам",
        "btn_reset_session": "🧹 Сбросить сессию",
        "btn_continue_on_phone": "📱 Продолжить на телефоне",
        "btn_refresh": "🔄 Обновить",
        "btn_default_from_config": "По умолчанию (из конфига)",
        "btn_back_to_settings": "← Назад к настройкам",
        "btn_back": "⬅️ Назад",
        "btn_more": "Ещё 10 ➡️",
        "btn_prev": "⬅️ Пред.",
        "btn_stop": "🛑 Остановить",

        "effort_picker": "⚙️ Выберите effort для этого чата\n\nТекущий: {current}",
        "model_picker": "🤖 Выберите модель для этого чата\n\nТекущая: {current}  [{src}]",
        "mode_picker": "🛡 Выберите режим для этого чата\n\nТекущий: {current}  [{src}]",
        "projects_title": "📁 **Выберите проект:**\n\nВыберите рабочую папку проекта {agent}:",
        "project_chats_title": "📁 **Проект:** `{project}`\n\nВыберите диалог или начните новый:",
        "project_chats_none": "В этом проекте нет сохранённых диалогов.",
        "projects_none": "Нет сохраненных диалогов",
        "projects_current_chat": "[Текущий чат] {snippet}",

        "effort_set": "⚙️ Effort установлен на {value}",
        "effort_usage": "⚙️ Используйте: /effort low | medium | high | xhigh | max | default",
        "timeout_set": "⏱️ Таймаут установлен на {value}",
        "timeout_usage": "⏱️ Используйте: /timeout <время> (например: 30m, 1h, 5m)",
        "model_changed": "🤖 Модель изменена на {value}",
        "model_unavailable_reset": "ℹ️ Модель {value} больше недоступна; для этого чата снова используется модель по умолчанию.",
        "model_unsupported": "⚠️ Неподдерживаемая модель: {value}",
        "mode_changed": "🛡 Режим изменен на {value}",
        "mode_unsupported": "⚠️ Неподдерживаемый режим: {value}",
        "reset_done": "🧹 Сессия сброшена. Следующее сообщение начнет чистую сессию.",
        "stop_requested": "🛑 Остановка агента...",
        "stop_none": "⚠️ Нет активной задачи для остановки.",
        "thinking_unavailable": "💭 Отображение процесса мышления недоступно в этом режиме.",
        "thinking_already_hidden": "💭 Процесс мышления уже скрыт.",
        "thinking_unsupported": "💭 Процесс мышления не поддерживается.",
        "compact_unavailable": "🗜️ Сжатие контекста недоступно.",
        "compact_no_conversation": "🗜️ Нет активного диалога для сжатия. Сначала отправьте сообщение.",
        "compact_done": "🗜️ Контекст диалога сжат.",
        "compact_failed": "⚠️ Не удалось сжать контекст (код {code}).",
        "compact_timed_out": "⚠️ Время сжатия контекста истекло.",
        "usage_title": "📊 Квота {agent}",
        "usage_bucket": "• {name}: осталось {percent}{reset}",
        "usage_reset_in": " (сброс через {countdown})",
        "usage_unavailable": "📊 Информация о квоте сейчас недоступна (ошибка {agent} usage).",
        "usage_empty": "📊 {agent} не сообщил ни одной квоты.",
        "usage_claude_not_seen": "📊 Квота {agent} ещё не получена. Сначала отправьте сообщение, затем повторите /usage.",
        "usage_claude_group": "{agent} (данные {age} назад)",
        "files_cleaned": "🧹 Удалено файлов из папки входящих: {count}.",
        "files_no_workdir": "📂 Для этого чата не задана рабочая папка.",
        "queue_status_unavailable": "📋 Очередь не запущена.",
        "image_on": "📸 Обработка фото: ВКЛ",
        "image_off": "📸 Обработка фото: ВЫКЛ",
        "image_toggle_unavailable": "📸 Переключение обработки фото недоступно.",
        "files_empty": "📂 Папка пуста.",
        "files_recent": "📂 Недавние файлы:",
        "queue_in_logs": "📋 Статус очереди доступен в логах сервера.",

        "stopping": "Останавливаю...",
        "toast_stop_sent": "Запрос на остановку отправлен",
        "no_active_task": "Нет активной задачи",
        "toast_nothing_running": "Ничего не выполняется",
        "toast_session_reset": "Сессия сброшена",
        "toast_dialog_selected": "Диалог выбран",
        "toast_new_chat_started": "Начат новый диалог в {project}",
        "toast_defaults": "Настройки по умолчанию",
        "toast_model": "Модель: {value}",
        "toast_effort": "Effort: {value}",
        "toast_mode": "Режим: {value}",
        "toast_unknown_choice": "Неизвестный выбор",
        "toast_project_missing": "Папка проекта не найдена",

        # ── Claude session launcher ────────────────────────────────────
        "btn_sessions": "🚀 Сессии",
        "launcher_title": "🚀 Сессии Claude (в фоне: {count})",
        "launcher_none": "🚀 Нет запущенных сессий Claude.",
        "launcher_more": "…и ещё {count}",
        "launcher_terminal": "(терминал)",
        "launcher_state_idle": "ожидает",
        "launcher_state_working": "работает",
        "launcher_state_waiting": "ждёт ответа",
        "launcher_unavailable": "Фоновые сессии Claude Code недоступны: {reason}. Нужен Claude Code 2.1.339 или новее.",
        "launcher_disabled": "Запуск сессий отключён в конфиге (launcher.enabled).",
        "launcher_pick_title": "В каком проекте запустить Claude?",
        "launcher_no_projects": "Проектов пока нет. Откройте claude в папке на ноутбуке один раз и повторите.",
        "launcher_not_trusted": "Claude Code ещё не доверяет папке `{folder}`. Откройте в ней claude на ноутбуке один раз, подтвердите запрос и повторите.",
        "launcher_phone_title": "📱 `{name}` на телефоне",
        "btn_launch_start": "➕ Запустить в проекте…",
        "btn_launch_phone": "📱 {n}",
        "btn_launch_open": "💻 {n}",
        "btn_launch_stop": "⏹ {n}",
        "btn_back_to_sessions": "← Сессии",
        "toast_launch_started": "Запущено: {name}",
        "toast_launch_stopped": "Остановлено: {name}. Диалог сохранён, claude --resume продолжит его.",
        "toast_launch_already_stopped": "Уже остановлено",
        "toast_launch_gone": "Эта сессия уже не запущена",
        "toast_launch_cap": "Уже запущено сессий: {max}. Сначала остановите одну.",
        "toast_launch_failed": "Не получилось: {reason}",
        "toast_launch_opened": "Открыто на ноутбуке",
        "toast_launch_no_url": "Ссылки для телефона пока нет: возможно, Remote Control ещё подключается. Повторите через несколько секунд.",

        "initializing": "Инициализация...",
        "thinking": "🔄 Думаю...",
        "executing_tool": "🛠 Выполняю: {tool}{extra}",
        "composing_reply": "💬 Формирую ответ...",
        "retry_instant": "🔄 Ошибка / Сервер занят, моментальный повтор ({attempt}/{total})…",
        "retry_delayed": "🌐 Сервер занят, повтор через {delay}с ({attempt}/{total})…",
        "stopped_by_user": "[Остановлено пользователем]",
        "executing_subagent": "🤖 Субагент: {tool}{extra}",
        "executing_subagents": "🤖 Субагенты ({count}): {names}",
        "subagent_activity": "🤖 Субагент работает...",
        "subagent_waiting_answer": "❓ Субагент ждёт вашего ответа",

        "permission_request": "🔐 {agent} запрашивает разрешение:\n{action}",
        "permission_allowed": "✅ Разрешено: {action}",
        "permission_denied": "⛔ Отклонено: {action}",
        "permission_timed_out": "⌛ Нет ответа, отклонено: {action}",
        "permission_cancelled": "🚫 Запрос отменен: {action}",
        "btn_perm_allow_once": "✅ Разрешить один раз",
        "btn_perm_allow_always": "♾ Разрешать всегда",
        "btn_perm_reject": "⛔ Отклонить",
        "toast_permission_allowed": "Разрешено",
        "toast_permission_denied": "Отклонено",
        "toast_permission_expired": "Этот запрос уже неактуален",

        "queue_updated": "⏳ Сообщение обновлено (очередь #{position})",
        "queue_full": "🚫 Очередь переполнена. Попробуйте чуть позже.",
        "queue_position": "⏳ В очереди (позиция #{position}). Скоро начнется обработка…",

        "turn_timed_out": "⚠️ Время ожидания ответа истекло.",
        "turn_stopped": "🛑 Выполнение остановлено.",
        "agy_failed": (
            "⚠️ {agent} завершился с ошибкой (код {code}). "
            "Если ошибка повторяется, попробуйте /reset"
        ),
        "empty_reply": "(пустой ответ)",
        "rate_limited": "⏳ Слишком много сообщений. Подождите {wait}с.",
        "internal_error": (
            "❌ Произошла внутренняя ошибка моста при обработке запроса. "
            "Пожалуйста, повторите попытку."
        ),
        "internal_error_toast": "❌ Внутренняя ошибка. Повторите попытку.",

        "photo_too_large": "📸 Фото слишком большое (макс. 10МБ)",
        "photo_download_error": "⚠️ Ошибка загрузки фото: {error}",
        "file_too_large": "📎 Файл слишком большой (макс. 20МБ)",
        "unsupported_format": "⛔ Неподдерживаемый формат: {name}",
        "file_download_error": "⚠️ Ошибка загрузки: {error}",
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
        ("thinking", "Thinking-process display info"),
        ("sessions", "Start, stop or open Claude Code sessions"),
        ("info", "Same as /status"),
        ("help", "Full help"),
        ("start", "Welcome message"),
    ],
    "ru": [
        ("status", "Сводка по системе и текущему чату"),
        ("settings", "Панель управления с кнопками"),
        ("model", "Выбрать модель для этого чата"),
        ("effort", "Выбрать уровень effort"),
        ("mode", "Выбрать режим: auto, accept-edits, plan или ask"),
        ("reset", "Начать чистую сессию для этого чата"),
        ("stop", "Остановить текущую задачу агента"),
        ("queue", "Показать очередь сообщений"),
        ("usage", "Показать оставшуюся квоту агента"),
        ("compact", "Сжать контекст диалога"),
        ("timeout", "Таймаут агента, напр. 30m, 1h, 0 = без лимита"),
        ("image", "Вкл/выкл обработку фото"),
        ("files", "Недавние файлы (/files clean очищает входящие)"),
        ("thinking", "Информация об отображении мышления"),
        ("sessions", "Запуск, остановка и открытие сессий Claude Code"),
        ("info", "То же, что и /status"),
        ("help", "Полная справка"),
        ("start", "Приветствие"),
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
