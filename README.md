# antigravity-telegram-bridge (agyTele)

[English](#english) | [Русский](#русский)

---

<a name="english"></a>
## English

A lightweight Telegram bridge for interacting with the [Antigravity CLI (agy)](https://antigravity.google) directly from your messenger. Tested against `agy` 1.5.25.

Forked and optimized for `agy`. The core feature is strict session isolation. Each chat (or supergroup topic) gets a dedicated working directory and its own agy session, served by an isolated agy worker process. Sessions do not overlap, and context is preserved across messages.

**Stack & Features:** Python 3.11–3.14, systemd `--user` (Linux) or a per-user Scheduled Task (Windows), background FIFO queueing, webhooks.

### Key Features
* **Full agy Proxying:** Forwards prompts, photos, documents, voice/audio/video messages, and reply context.
* **Environment Isolation:** Separate folders per chat. Supports `--new-project` and `--continue`.
* **Claude Code launcher:** Start, stop and open Claude Code background sessions on the laptop from `/sessions`, and get their Remote Control link for the phone.
* **Inline Control Panel:** Select the agent (agy or Claude Code), AI model, execution mode, reasoning effort, and timeouts directly in the chat via `/settings`.
* **Quota at a glance:** `/usage` shows your `agy usage --json` buckets; `/compact` compacts the current conversation.
* **Group Chat Ready:** Correctly handles bot mentions (e.g., `/command@botname`) and forum topics.
* **Resilience:**
  - Spam protection (sliding window rate limiter).
  - Memory consumption control with automatic restarts (OOM-gate).
  - Zombie process reaping.
* **Deployment:** Ready-to-use systemd unit / Scheduled Task, Prometheus (`/metrics`) and health checks on `127.0.0.1:9100`.

### Setup & Installation
Requires Python ≥3.11, a pre-authenticated `agy` CLI on your `PATH` (or set `AGY_BIN` to its full path), and — for the recommended path — the [`uv`](https://github.com/astral-sh/uv) package manager. Supported on **Linux** (supervised by `systemd --user`) and **Windows 10/11** (supervised by a per-user Scheduled Task, no administrator rights required). See [docs/platform-support.md](docs/platform-support.md) for what has been verified where.

1. **Create a bot** via [@BotFather](https://t.me/BotFather) and save the token. Find your Telegram ID via [@userinfobot](https://t.me/userinfobot).
   > **Important:** If you plan to use the bot in a group chat, you must disable **Group Privacy** in BotFather settings; otherwise, the bot will not receive standard text messages.
2. **Authorize agy** on your server:
   ```bash
   agy
   # Complete the OAuth flow in your browser
   ```
3. **Deploy the bridge** (any directory works; the installer registers it as an agy plugin by linking it into `~/.gemini/config/plugins/telegram-bridge`):
   ```bash
   git clone https://github.com/Dattebayo2505/agyTele.git ~/agyTele
   cd ~/agyTele
   ./install.sh

   cp config.example.json config.json
   chmod 600 config.json
   ```
4. **Configure `config.json`:**
   Insert your bot token and add your ID to `allowed_user_ids`. Running public bots without whitelists is strictly discouraged as it exposes your server to arbitrary code execution.
5. **Start the service:**
   ```bash
   systemctl --user enable --now antigravity-telegram-bridge.service
   # Ensure user lingering is enabled: loginctl enable-linger $USER
   ```

#### On Windows

Steps 1, 2 and 4 are identical. Substitute steps 3 and 5:

```powershell
# 3. Deploy the bridge
git clone https://github.com/Dattebayo2505/agyTele.git $HOME\agyTele
cd $HOME\agyTele
powershell -ExecutionPolicy Bypass -File .\install.ps1

Copy-Item config.example.json config.json
# Owner-only access (install.ps1 does this for you when config.json already exists):
icacls config.json /inheritance:r /grant:r "*$([Security.Principal.WindowsIdentity]::GetCurrent().User.Value):(R,W)"

# 5. Start the service
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

The bridge runs hidden as the signed-in user and starts automatically at logon. It stops when you sign out — for unattended operation, use a Linux host. Note also that the Windows deployment has no equivalent of the systemd sandboxing directives; see [docs/deployment.md](docs/deployment.md#limitations). Stop or restart it with `stop.ps1` / `restart.ps1` (or the `.bat` wrappers); they terminate the whole daemon process tree, including the real interpreter behind uv's `.venv` launcher.

#### Installing without uv

`uv` is the recommended path and what `install.sh` / `install.ps1` use. If you prefer another tool, create the environment yourself — the package installs with plain `pip install -e .`, and the systemd unit / Scheduled Task only need `.venv/bin/python` (`.venv\Scripts\pythonw.exe` on Windows).

**Plain pip and venv:**

```bash
python3 -m venv .venv
.venv/bin/pip install -e .                 # Windows: .venv\Scripts\pip install -e .
# add ".[dev]" instead of "." to get the test tools
```

**conda / mamba:**

```bash
conda create -n agy-bridge python=3.11     # or: mamba create -n agy-bridge python=3.11
conda activate agy-bridge
pip install -e .
```

With conda, point the service at the env's interpreter (`$CONDA_PREFIX/bin/python`) when rendering `systemd/antigravity-telegram-bridge.service.template` by hand.

The agy plugin (`plugin.json`) exposes a `telegram-bridge` skill that runs `bin/agy-telegram-bridge` (`.ps1` / `.cmd` on Windows). The wrapper prefers `.venv`'s Python and only falls back to `uv run`, so uv is not required at runtime if `.venv` exists.

### Claude Code chats (optional)
Each chat can run agy or [Claude Code](https://docs.anthropic.com/en/docs/claude-code). Pick it per chat in `/settings` → **🤖 Agent**. Every agent keeps its own model, effort and session for that chat, so switching back finds agy's session where you left it. A switch starts a fresh session with your next message. It is refused while a turn is running.

The bridge talks to Claude Code through the ACP adapter `claude-agent-acp`. Python setup stays the same: uv is the recommended route, and the pip/venv and conda/mamba routes from [Installing without uv](#installing-without-uv) work too. On top of it:

1. Install [Node.js](https://nodejs.org) (LTS) and the adapter. `install.sh` / `install.ps1` offer to do this when `node` and `npm` are on `PATH`:
   ```bash
   npm install -g @agentclientprotocol/claude-agent-acp@0.115.0
   ```
2. Log in to Claude Code once as the user the bridge runs as: run `claude` and complete the login.
3. Optional `config.json` keys:
   ```json
   "agent": "agy",
   "claude": { "adapter_path": "", "model": "" }
   ```
   `agent` is the default agent for **new** chats (`"agy"` or `"claude"`, default `"agy"`). `claude.adapter_path` points at an adapter that isn't on `PATH`; the `CLAUDE_ACP_BIN` environment variable overrides it. `claude.model` is the default Claude model (e.g. `sonnet`; empty = Claude Code's default).
4. Restart the bridge. `bin/agy-telegram-bridge setup` reports `✓ claude-agent-acp: <path>`, or that Claude chats are disabled. A missing adapter never fails the self-test and never affects agy chats; the Agent picker then marks Claude 🚫 with the reason.

Good to know:
* **Use one place at a time.** A Claude session can also be continued on your phone (the 📱 **Continue on phone** button opens its Remote Control link) or in a terminal with `claude --resume` in the chat's folder. Before each Telegram turn the bridge reopens the session so it sees what happened elsewhere, but two places prompting at the same moment fork the conversation. Finish in one place before you continue in another.
* Turns sent from the phone are not mirrored into Telegram. Their effect shows up in the next Telegram reply.
* A Claude reply's 📊 footer ends with `Context: 91.1k/1M`: how full the session's context window is, as the adapter reports it. In and Out are summed over every model call in the turn; cache reads aren't shown, since summed that way they run far above the context size. The adapter's count includes the last reply's output, so it can read about 1k above Claude Code's own figure.
* The bridge starts the adapter with `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`. Claude Code otherwise runs subagents in the background and reports their result after the reply has been sent, where Telegram would never see it; with it set, subagents finish inside the turn, as with agy.

### Claude Code session launcher (optional)
`/sessions` (or `/settings` → **🚀 Sessions**) turns Telegram into a launcher for real Claude Code sessions on the laptop. The bridge never sends prompts to them or relays their replies; you talk to them in Claude Code itself, in a laptop terminal or on your phone.

* **➕ Start in project…** picks a folder from Claude's project list (plus the chat's current folder) and runs `claude --bg` there with Remote Control on. The session is named after the folder, with characters outside letters, digits, space, `.`, `_` and `-` replaced by `_`. The session starts idle with Remote Control on; Claude Code's own settings choose model, mode and effort.
* Each background session gets **📱** (its Remote Control link for the phone), **💻** (opens `claude attach` in a new Windows Terminal window on the laptop; Windows only) and **⏹** (`claude stop`; the conversation is kept, `claude --resume` picks it up).
* Sessions you opened by hand in a terminal are listed with 👁 and get no buttons.
* Needs Claude Code 2.1.339 or later, logged in as the bridge's user. `claude --bg` refuses a folder Claude Code hasn't trusted yet: open `claude` in it once and accept the prompt.
* Sessions run in Claude Code's own background service, so they outlive bridge restarts. `claude agents` lists them and `claude stop <id>` stops one from a shell.

Optional `config.json` keys:
```json
"launcher": { "enabled": true, "claude_path": "", "max_sessions": 5 }
```
`enabled: false` hides the button and turns `/sessions` off. `claude_path` is the `claude` executable when it isn't on `PATH`. `max_sessions` (1–20) caps running background sessions.

### Modes, effort and timeouts
* `/mode auto` (alias `code`, the default), `/mode accept-edits`, `/mode plan`, `/mode ask`. `plan` and `ask` never auto-approve. With the ACP backend, `ask` (and anything `auto` won't decide on its own) shows **Allow once / Always allow / Deny** buttons on the turn's status message and also sends them in a separate message that notifies you (tap either one; the separate message then shows the outcome); unanswered requests are denied after `agy.permission_timeout` (default `5m`). In print mode `ask` simply drops `--dangerously-skip-permissions`, so agy soft-denies such actions.
* `/effort low|medium|high|xhigh|max` (support depends on the model; the default model is `gemini-4-hydrogen`).
* `/timeout 100`, `30s`, `15m`, `1h30m`, or `0` for unlimited. Bare numbers are seconds.

### Commands
Type `/` in Telegram to see the command menu (the bot registers it at startup). Full reference: [docs/Command-Cheatsheet.md](docs/Command-Cheatsheet.md).

* `/settings` — Interactive settings menu (agent, model, mode, effort, timeouts).
* `/model`, `/mode`, `/effort`, `/timeout` — Set one option directly.
* `/sessions` — Start, stop or open Claude Code sessions on the laptop.
* `/usage` — Remaining agy quota (`agy usage --json`).
* `/compact` — Compact the current agy conversation (`agy conversations compact`).
* `/stop` — Stop the running turn.
* `/reset` — Force terminate the current session and start fresh.
* `/status` (`/info`) — Session summary, memory usage, and working directory path.
* `/thinking` — Info on thinking-process display.
* `/image on|off` — Toggle image processing.
* `/files` — List files in the session's inbox. `/files clean` purges them.
* `/queue` — Internal message queue statistics.
* `/help` — Full help.

### Environment variables
| Variable | Default | Purpose |
|---|---|---|
| `AGY_BIN` | `agy` | Path to the agy binary. |
| `CLAUDE_ACP_BIN` | unset | Path to `claude-agent-acp`; overrides `claude.adapter_path`, else it is looked up on `PATH`. |
| `AGY_BRIDGE_CONFIG` / `AGY_BRIDGE_STATE` | `<repo>/config.json` / `~/.antigravity/bridge/state.json` | Alternative config / state locations. |
| `AGY_BRIDGE_LOG_FILE` | unset (systemd captures stdout) | Also write logs to this file (set by `install.ps1`). |
| `AGY_BRIDGE_HEALTH_PORT` | `9100` | Health / metrics port on `127.0.0.1`. |
| `AGY_BRIDGE_MEMORY_DIR` | `~/.antigravity/bridge/memory` | Per-chat OKF memory (kept out of your repos). |
| `AGY_WEBHOOK_URL` / `AGY_WEBHOOK_PORT` | unset / `8080` | Enable webhook mode. The legacy names `CTI_WEBHOOK_URL` / `CTI_WEBHOOK_PORT` still work. |

### agy backend (`agy.backend`)

| Value | Behavior |
|---|---|
| `"acp"` (default) | One persistent `agy acp --process-per-session` process (Agent Client Protocol, JSON-RPC over stdio). Each chat's conversation is an ACP session with `cwd` = the chat folder, served by its own agy worker process. Enables approval buttons, clean `/stop` (`session/cancel`), and streamed tool/subagent status. If `agy acp` can't start, the bridge logs an error and uses print mode instead. |
| `"print"` | One `agy -p --output-format stream-json` process per turn (the pre-0.2 behavior). |

Conversation IDs are shared between the two backends, so switching keeps each chat's history. Other `agy` keys: `agy.permission_timeout` (duration, default `"5m"`; `"0"` waits until the turn timeout).

### Architecture

An asynchronous Python daemon maintains a long-polling connection with Telegram (or listens via webhooks).
Incoming messages are pushed to a FIFO queue. The daemon extracts context (chat_id, topic) and sends the prompt to agy: over the shared `agy acp` connection (default) or by spawning `agy -p --output-format stream-json` (print backend). Streamed events drive the status message, and the answer is proxied back to Telegram.

```mermaid
flowchart LR
    TG[Telegram API] <-->|long-poll / webhook| Bridge[Daemon]
    Bridge <-->|state.json| State[("Local State")]
    Bridge <-->|ACP JSON-RPC, stdio| Acp[agy acp front process]
    Acp --> W1[worker: chat A]
    Acp --> W2[worker: chat B]
    Bridge -.->|print fallback| Agy[agy -p]
```

### Troubleshooting
* **`Conflict: terminated by other getUpdates request`** — A duplicate bot instance is running, or a webhook is still registered. Ensure the service is active in only one place.
* **Bot ignores group messages** — Check Group Privacy settings in BotFather (must be Disabled). You may need to re-add the bot to the group or promote it to administrator for changes to apply.
* **Path access errors** — The daemon blocks attempts to escape the `chats_root` directory.
* **Self-test** — `bin/agy-telegram-bridge setup` (or ask agy to "check the telegram bridge") verifies config, agy, uv, agy login and the bot token without printing the token.

---

<a name="русский"></a>
## Русский

Легковесный Telegram-мост для работы с [Antigravity CLI (agy)](https://antigravity.google) прямо из мессенджера. Проверен с `agy` 1.5.25.

Форк оригинального проекта, доработанный для комфортной работы с `agy`. Основная фича — изоляция сессий. Для каждого чата (или темы в супергруппе) создается отдельная рабочая директория и независимый процесс `agy`. Сессии не пересекаются, контекст сохраняется между сообщениями.

**Стек и особенности:** Python 3.11–3.14, systemd `--user` (Linux) или задача планировщика (Windows), фоновая очередь (FIFO), вебхуки.

### Что внутри
* **Полное проксирование в agy:** промпты, фото, документы, голосовые/аудио/видео сообщения и контекст ответа (reply).
* **Изоляция окружения:** Отдельные папки для каждого чата. Поддержка ключей `--new-project` и `--continue`.
* **Пульт Claude Code:** запуск, остановка и открытие фоновых сессий Claude Code на ноутбуке из `/sessions`, плюс ссылка Remote Control для телефона.
* **Управление через Inline-кнопки:** Выбор агента (agy или Claude Code), модели, режима работы (mode), уровня усердия (effort) и таймаутов прямо в чате (`/settings`).
* **Квоты:** `/usage` показывает данные `agy usage --json`; `/compact` сжимает текущий диалог.
* **Адаптация под группы:** Корректная обработка упоминаний бота (вида `/command@botname`), поддержка топиков (форумов).
* **Отказоустойчивость:**
  - Защита от спама (rate limiter на базе скользящего окна).
  - Контроль потребления памяти с автоматическим рестартом (OOM-gate).
  - Уборка зомби-процессов.
* **Деплой:** Готовый systemd-юнит / задача планировщика, Prometheus (`/metrics`) и health-чеки на `127.0.0.1:9100`.

### Установка и запуск
Требуется Python ≥3.11, предварительно авторизованный `agy` CLI в `PATH` (или полный путь в `AGY_BIN`) и — для рекомендуемого способа — менеджер пакетов [`uv`](https://github.com/astral-sh/uv). Поддерживаются **Linux** (`systemd --user`) и **Windows 10/11** (задача планировщика, права администратора не нужны). Что и где проверено — см. [docs/platform-support.md](docs/platform-support.md).

1. **Создайте бота** через [@BotFather](https://t.me/BotFather) и сохраните токен. Узнайте свой Telegram ID через [@userinfobot](https://t.me/userinfobot).
   > **Важно:** Если бот будет работать в группе, обязательно отключите **Group Privacy** в настройках BotFather, иначе он не будет видеть обычные текстовые сообщения.
2. **Авторизуйте agy** на сервере:
   ```bash
   agy
   # Пройдите OAuth авторизацию в браузере
   ```
3. **Разверните мост** (подойдет любая папка; установщик регистрирует ее как плагин agy через ссылку `~/.gemini/config/plugins/telegram-bridge`):
   ```bash
   git clone https://github.com/Dattebayo2505/agyTele.git ~/agyTele
   cd ~/agyTele
   ./install.sh

   cp config.example.json config.json
   chmod 600 config.json
   ```
4. **Настройте `config.json`:**
   Впишите токен бота и добавьте свой ID в `allowed_user_ids`. Запуск публичных ботов без вайтлистов строго не рекомендуется — это прямой путь к исполнению произвольного кода на вашем сервере.
5. **Запустите службу:**
   ```bash
   systemctl --user enable --now antigravity-telegram-bridge.service
   # Убедитесь, что для вашего юзера включен linger: loginctl enable-linger $USER
   ```

#### В Windows

Шаги 1, 2 и 4 идентичны. Замените шаги 3 и 5:

```powershell
# 3. Разверните мост
git clone https://github.com/Dattebayo2505/agyTele.git $HOME\agyTele
cd $HOME\agyTele
powershell -ExecutionPolicy Bypass -File .\install.ps1

Copy-Item config.example.json config.json
# Доступ только для владельца (install.ps1 делает это сам, если config.json уже есть):
icacls config.json /inheritance:r /grant:r "*$([Security.Principal.WindowsIdentity]::GetCurrent().User.Value):(R,W)"

# 5. Запустите службу
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

Мост работает скрыто от имени вошедшего пользователя и запускается автоматически при входе в систему. При выходе из системы он останавливается — для автономной работы используйте Linux-хост. Учтите также, что в Windows нет аналога systemd-песочницы; см. [docs/deployment.md](docs/deployment.md#limitations). Остановка и перезапуск — `stop.ps1` / `restart.ps1` (или `.bat`-обертки); они завершают все дерево процессов демона, включая настоящий интерпретатор за лаунчером `.venv` от uv.

#### Установка без uv

`uv` — рекомендуемый способ, именно его используют `install.sh` и `install.ps1`. Если вы предпочитаете другой инструмент, создайте окружение сами — пакет ставится обычным `pip install -e .`, а юниту systemd / задаче планировщика нужен только `.venv/bin/python` (`.venv\Scripts\pythonw.exe` в Windows).

**Обычные pip и venv:**

```bash
python3 -m venv .venv
.venv/bin/pip install -e .                 # Windows: .venv\Scripts\pip install -e .
# ".[dev]" вместо "." — с инструментами для тестов
```

**conda / mamba:**

```bash
conda create -n agy-bridge python=3.11     # или: mamba create -n agy-bridge python=3.11
conda activate agy-bridge
pip install -e .
```

С conda укажите интерпретатор окружения (`$CONDA_PREFIX/bin/python`), если заполняете `systemd/antigravity-telegram-bridge.service.template` вручную.

Плагин agy (`plugin.json`) добавляет навык `telegram-bridge`, который запускает `bin/agy-telegram-bridge` (`.ps1` / `.cmd` в Windows). Обертка использует Python из `.venv` и лишь при его отсутствии — `uv run`, так что при наличии `.venv` uv во время работы не нужен.

### Чаты с Claude Code (необязательно)
Каждый чат может работать с agy или с [Claude Code](https://docs.anthropic.com/en/docs/claude-code). Агент выбирается для каждого чата в `/settings` → **🤖 Агент**. У каждого агента в чате свои модель, effort и сессия, так что при возврате на agy его сессия остаётся на месте. После переключения новая сессия начинается со следующего сообщения. Пока идёт ход, переключение запрещено.

Мост общается с Claude Code через ACP-адаптер `claude-agent-acp`. Установка Python не меняется: рекомендуется uv, пути pip/venv и conda/mamba из раздела [Установка без uv](#установка-без-uv) тоже работают. Дополнительно:

1. Установите [Node.js](https://nodejs.org) (LTS) и адаптер. `install.sh` / `install.ps1` предлагают сделать это, если `node` и `npm` есть в `PATH`:
   ```bash
   npm install -g @agentclientprotocol/claude-agent-acp@0.115.0
   ```
2. Один раз войдите в Claude Code под тем пользователем, от которого работает мост: запустите `claude` и пройдите вход.
3. Необязательные ключи `config.json`:
   ```json
   "agent": "agy",
   "claude": { "adapter_path": "", "model": "" }
   ```
   `agent` — агент по умолчанию для **новых** чатов (`"agy"` или `"claude"`, по умолчанию `"agy"`). `claude.adapter_path` — путь к адаптеру, если его нет в `PATH`; переменная окружения `CLAUDE_ACP_BIN` имеет приоритет. `claude.model` — модель Claude по умолчанию (например, `sonnet`; пусто = модель Claude Code по умолчанию).
4. Перезапустите мост. `bin/agy-telegram-bridge setup` покажет `✓ claude-agent-acp: <путь>` или сообщит, что чаты Claude отключены. Отсутствие адаптера не проваливает самопроверку и не влияет на чаты agy; в выборе агента Claude будет отмечен 🚫 с причиной.

Полезно знать:
* **Работайте в одном месте за раз.** Сессию Claude можно продолжить на телефоне (кнопка 📱 **Продолжить на телефоне** открывает ссылку Remote Control) или в терминале командой `claude --resume` в папке чата. Перед каждым ходом из Telegram мост заново открывает сессию и видит сделанное в другом месте, но если два места отправят запрос одновременно, разговор разветвится. Закончите в одном месте, прежде чем продолжать в другом.
* Ходы, отправленные с телефона, не дублируются в Telegram. Их результат виден в следующем ответе в Telegram.
* Мост запускает адаптер с `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`. Иначе Claude Code запускает субагентов в фоне и присылает их результат уже после ответа, и Telegram его не увидит; с этой переменной субагенты завершаются внутри хода, как у agy.

### Запуск сессий Claude Code (необязательно)
`/sessions` (или `/settings` → **🚀 Сессии**) превращает Telegram в пульт для настоящих сессий Claude Code на ноутбуке. Мост не отправляет в них запросы и не пересылает ответы; общение идёт в самом Claude Code — в терминале на ноутбуке или на телефоне.

* **➕ Запустить в проекте…** — выбор папки из списка проектов Claude (плюс текущая папка чата) и запуск там `claude --bg` с включённым Remote Control. Сессия называется по имени папки, а символы, кроме букв, цифр, пробела, `.`, `_` и `-`, заменяются на `_`. Сессия стартует без запроса и с включённым Remote Control; модель, режим и effort берутся из настроек Claude Code.
* У каждой фоновой сессии есть кнопки **📱** (ссылка Remote Control для телефона), **💻** (открывает `claude attach` в новом окне Windows Terminal на ноутбуке; только Windows) и **⏹** (`claude stop`; разговор сохраняется, его продолжит `claude --resume`).
* Сессии, открытые вручную в терминале, показаны со значком 👁 и без кнопок.
* Нужен Claude Code 2.1.339 или новее с выполненным входом под пользователем моста. `claude --bg` отказывается работать в папке, которой Claude Code ещё не доверяет: один раз откройте в ней `claude` и подтвердите запрос.
* Сессии работают в фоновой службе Claude Code и переживают перезапуск моста. Из оболочки их показывает `claude agents`, а останавливает `claude stop <id>`.

Необязательные ключи `config.json`:
```json
"launcher": { "enabled": true, "claude_path": "", "max_sessions": 5 }
```
`enabled: false` скрывает кнопку и отключает `/sessions`. `claude_path` — путь к `claude`, если его нет в `PATH`. `max_sessions` (1–20) — предел одновременно работающих фоновых сессий.

### Режимы, effort и таймауты
* `/mode auto` (синоним `code`, по умолчанию), `/mode accept-edits`, `/mode plan`, `/mode ask`. `plan` и `ask` никогда не одобряют действия автоматически. С бэкендом ACP режим `ask` (и всё, что `auto` не решает сам) показывает кнопки **Разрешить один раз / Разрешать всегда / Отклонить** на статусном сообщении и дублирует их отдельным сообщением с уведомлением (можно нажать любую; затем в отдельном сообщении появляется итог); без ответа запрос отклоняется через `agy.permission_timeout` (по умолчанию `5m`). В режиме print `ask` просто убирает `--dangerously-skip-permissions`.
* `/effort low|medium|high|xhigh|max` (поддержка зависит от модели; модель по умолчанию — `gemini-4-hydrogen`).
* `/timeout 100`, `30s`, `15m`, `1h30m` или `0` — без ограничения. Число без единиц — секунды.

### Доступные команды
Введите `/` в Telegram, чтобы увидеть меню команд (бот регистрирует его при запуске). Полный справочник: [docs/Command-Cheatsheet.md](docs/Command-Cheatsheet.md).

* `/settings` — меню настроек (агент, модель, режим, effort, таймауты).
* `/model`, `/mode`, `/effort`, `/timeout` — задать параметр напрямую.
* `/sessions` — запуск, остановка и открытие сессий Claude Code на ноутбуке.
* `/usage` — оставшаяся квота agy (`agy usage --json`).
* `/compact` — сжать текущий диалог agy (`agy conversations compact`).
* `/stop` — остановить текущий запрос.
* `/reset` — принудительно завершить текущую сессию и начать новую с чистого листа.
* `/status` (`/info`) — сводка по сессии, потреблению памяти и пути к рабочей директории.
* `/thinking` — о показе хода размышлений.
* `/image on|off` — включить/отключить обработку изображений.
* `/files` — список файлов во входящей директории сессии. `/files clean` — очистка.
* `/queue` — статистика внутренней очереди сообщений.
* `/help` — полная справка.

### Переменные окружения
| Переменная | По умолчанию | Назначение |
|---|---|---|
| `AGY_BIN` | `agy` | Путь к бинарнику agy. |
| `CLAUDE_ACP_BIN` | не задана | Путь к `claude-agent-acp`; важнее `claude.adapter_path`, иначе ищется в `PATH`. |
| `AGY_BRIDGE_CONFIG` / `AGY_BRIDGE_STATE` | `<repo>/config.json` / `~/.antigravity/bridge/state.json` | Другое расположение конфига / состояния. |
| `AGY_BRIDGE_LOG_FILE` | не задана (stdout ловит systemd) | Дублировать лог в файл (задает `install.ps1`). |
| `AGY_BRIDGE_HEALTH_PORT` | `9100` | Порт health / metrics на `127.0.0.1`. |
| `AGY_BRIDGE_MEMORY_DIR` | `~/.antigravity/bridge/memory` | OKF-память чатов (вне ваших репозиториев). |
| `AGY_WEBHOOK_URL` / `AGY_WEBHOOK_PORT` | не задана / `8080` | Режим вебхуков. Старые имена `CTI_WEBHOOK_URL` / `CTI_WEBHOOK_PORT` тоже работают. |

### Бэкенд agy (`agy.backend`)

| Значение | Поведение |
|---|---|
| `"acp"` (по умолчанию) | Один постоянный процесс `agy acp --process-per-session` (Agent Client Protocol, JSON-RPC через stdio). Диалог каждого чата — отдельная ACP-сессия с `cwd` = папка чата, которую обслуживает собственный рабочий процесс agy. Дает кнопки подтверждения, чистый `/stop` (`session/cancel`) и статус инструментов/субагентов. Если `agy acp` не запускается, мост пишет ошибку в лог и работает в режиме print. |
| `"print"` | Отдельный процесс `agy -p --output-format stream-json` на каждый ход (поведение до 0.2). |

ID диалогов общие для обоих бэкендов, поэтому переключение сохраняет историю чатов. Еще один ключ: `agy.permission_timeout` (длительность, по умолчанию `"5m"`; `"0"` — ждать до таймаута хода).

### Архитектура работы
Под капотом крутится асинхронный демон на Python, который держит long-polling соединение с Telegram (или слушает вебхуки).
При получении сообщения демон ставит его в FIFO-очередь, извлекает нужный контекст (chat_id, тему) и отправляет промпт в agy: через общее соединение `agy acp` (по умолчанию) или запуская `agy -p --output-format stream-json` (бэкенд print). Поток событий обновляет статусное сообщение, и ответ отправляется обратно в Telegram.

```mermaid
flowchart LR
    TG[Telegram API] <-->|long-poll / webhook| Bridge[Daemon]
    Bridge <-->|state.json| State[("Local State")]
    Bridge <-->|ACP JSON-RPC, stdio| Acp[agy acp front process]
    Acp --> W1[worker: chat A]
    Acp --> W2[worker: chat B]
    Bridge -.->|print fallback| Agy[agy -p]
```

### Траблшутинг
* **`Conflict: terminated by other getUpdates request`** — запущен дубликат бота или остался зарегистрированный вебхук. Убедитесь, что сервис запущен только в одном экземпляре.
* **Бот не отвечает в группе** — проверьте настройки Group Privacy в BotFather (должно быть Disabled). После изменения настройки может потребоваться передобавить бота в группу или выдать ему права администратора.
* **Ошибки доступа к путям** — демон блокирует попытки выхода за пределы `chats_root`.
* **Самопроверка** — `bin/agy-telegram-bridge setup` (или попросите agy «проверить telegram-мост») проверяет конфиг, agy, uv, вход в agy и токен бота, не выводя токен.
