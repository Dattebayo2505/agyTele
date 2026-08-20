# antigravity-telegram-bridge

[English](#english) | [Русский](#русский)

---

<a name="english"></a>
## English

A lightweight Telegram bridge for interacting with the [Antigravity CLI (agy)](https://antigravity.google) directly from your messenger.

Forked and optimized for `agy`. The core feature is strict session isolation. A dedicated working directory and an independent `agy` process are spawned for each chat (or supergroup topic). Sessions do not overlap, and context is preserved across messages.

**Stack & Features:** Python 3.11+, systemd `--user`, background FIFO queueing, webhooks.

### Key Features
* **Full agy Proxying:** Forwards prompts, image uploads, and documents.
* **Environment Isolation:** Separate folders per chat. Supports `--new-project` and `--continue`.
* **Inline Control Panel:** Select AI model, execution mode, reasoning effort, and timeouts directly in the chat via `/settings`.
* **Group Chat Ready:** Correctly handles bot mentions (e.g., `/command@botname`) and forum topics.
* **Resilience:** 
  - Spam protection (sliding window rate limiter).
  - Memory consumption control with automatic restarts (OOM-gate).
  - Zombie process reaping and garbage collection.
* **Deployment:** Ready-to-use systemd units, Prometheus (`/metrics`), and health checks.

### Setup & Installation
Requires Python ≥3.11, the `uv` package manager, and a pre-authenticated `agy` CLI on your `PATH`. Supported on **Linux** (supervised by `systemd --user`) and **Windows 10/11** (supervised by a per-user Scheduled Task, no administrator rights required).

> **Note:** Linux is currently unverified on the `feat/windows-compatibility` branch — see [docs/platform-support.md](docs/platform-support.md).

1. **Create a bot** via [@BotFather](https://t.me/BotFather) and save the token. Find your Telegram ID via [@userinfobot](https://t.me/userinfobot).
   > **Important:** If you plan to use the bot in a group chat, you must disable **Group Privacy** in BotFather settings; otherwise, the bot will not receive standard text messages.
2. **Authorize agy** on your server:
   ```bash
   agy
   # Complete the OAuth flow in your browser
   ```
3. **Deploy the bridge:**
   ```bash
   git clone https://github.com/DiM3NT0R/agy-to-tg.git ~/.gemini/extensions/antigravity-telegram-bridge
   cd ~/.gemini/extensions/antigravity-telegram-bridge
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
git clone https://github.com/DiM3NT0R/agy-to-tg.git $HOME\.gemini\extensions\antigravity-telegram-bridge
cd $HOME\.gemini\extensions\antigravity-telegram-bridge
powershell -ExecutionPolicy Bypass -File .\install.ps1

Copy-Item config.example.json config.json
icacls config.json /inheritance:r /grant:r "${env:USERNAME}:(R,W)"

# 5. Start the service
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

The bridge runs as the signed-in user and starts automatically at logon. It stops when you sign out — for unattended operation, use a Linux host. Note also that the Windows deployment has no equivalent of the systemd sandboxing directives; see [docs/deployment.md](docs/deployment.md#limitations).

#### Installing without uv

`uv` is the recommended path and what `install.sh` / `install.ps1` use. If you prefer another tool, create the environment yourself first — the installers reuse an existing `.venv`.

**Plain pip and venv:**

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"          # Windows: .venv\Scripts\pip install -e ".[dev]"
```

**conda / mamba:**

```bash
conda create -n agy-bridge python=3.11
conda activate agy-bridge
pip install -e ".[dev]"
```

Note that the agy plugin manifest (`antigravity-extension.json`) invokes the bridge tool via `uv run`, so `uv` still needs to be on `PATH` for the in-agy `bridge` tool to work, even if you built the environment another way. The daemon itself does not require uv at runtime.

### Commands
* `/settings` — Interactive settings menu (model, effort, timeouts).
* `/reset` — Force terminate the current session and start fresh.
* `/status` — Session summary, memory usage, and working directory path.
* `/image on|off` — Toggle image processing.
* `/files` — List files in the session's inbox.
* `/files clean` — Purge session files.
* `/queue` — Internal message queue statistics.

### Architecture

An asynchronous Python daemon maintains a long-polling connection with Telegram (or listens via webhooks). 
Incoming messages are pushed to a FIFO queue. The daemon extracts context (chat_id, topic) and spawns a child `agy -p` process. The `agy` stdout/stderr is intercepted and proxied back to Telegram.

```mermaid
flowchart LR
    TG[Telegram API] <-->|long-poll / webhook| Bridge[Daemon]
    Bridge <-->|state.json| State[("Local State")]
    Bridge -->|subprocess| Agy[agy CLI]
    Agy -->|stdout/stderr| Bridge
```

### Troubleshooting
* **`Conflict: terminated by other getUpdates request`** — A duplicate bot instance is running. Ensure the service is active in only one place.
* **Bot ignores group messages** — Check Group Privacy settings in BotFather (must be Disabled). You may need to re-add the bot to the group or promote it to administrator for changes to apply.
* **Path access errors** — The daemon blocks attempts to escape the `chats_root` directory.

---

<a name="русский"></a>
## Русский

Легковесный Telegram-мост для работы с [Antigravity CLI (agy)](https://antigravity.google) прямо из мессенджера. 

Форк оригинального проекта, доработанный для комфортной работы с `agy`. Основная фича — изоляция сессий. Для каждого чата (или темы в супергруппе) создается отдельная рабочая директория и независимый процесс `agy`. Сессии не пересекаются, контекст сохраняется между сообщениями.

**Стек и особенности:** Python 3.11+, systemd `--user`, фоновая очередь (FIFO), вебхуки.

### Что внутри
* **Полное проксирование в agy:** Отправка промптов, загрузка изображений и документов.
* **Изоляция окружения:** Отдельные папки для каждого чата. Поддержка ключей `--new-project` и `--continue`.
* **Управление через Inline-кнопки:** Выбор модели нейросети, режима работы (mode), уровня усердия (effort) и таймаутов прямо в чате (`/settings`).
* **Адаптация под группы:** Корректная обработка упоминаний бота (вида `/command@botname`), поддержка топиков (форумов).
* **Отказоустойчивость:** 
  - Защита от спама (rate limiter на базе скользящего окна).
  - Контроль потребления памяти с автоматическим рестартом (OOM-gate).
  - Уборка зомби-процессов и сборка мусора.
* **Деплой:** Готовые systemd-юниты, поддержка Prometheus (`/metrics`) и health-чеков.

### Установка и запуск
Для работы требуется Python ≥3.11, менеджер пакетов `uv` и предварительно авторизованный `agy` CLI в `PATH`. Поддерживаются **Linux** (управление через `systemd --user`) и **Windows 10/11** (управление через задачу планировщика, права администратора не нужны).

> **Примечание:** в ветке `feat/windows-compatibility` работа под Linux пока не проверена — см. [docs/platform-support.md](docs/platform-support.md).

1. **Создайте бота** через [@BotFather](https://t.me/BotFather) и сохраните токен. Узнайте свой Telegram ID через [@userinfobot](https://t.me/userinfobot).
   > **Важно:** Если бот будет работать в группе, обязательно отключите **Group Privacy** в настройках BotFather, иначе он не будет видеть обычные текстовые сообщения.
2. **Авторизуйте agy** на сервере:
   ```bash
   agy
   # Пройдите OAuth авторизацию в браузере
   ```
3. **Разверните мост:**
   ```bash
   git clone https://github.com/DiM3NT0R/agy-to-tg.git ~/.gemini/extensions/antigravity-telegram-bridge
   cd ~/.gemini/extensions/antigravity-telegram-bridge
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
git clone https://github.com/DiM3NT0R/agy-to-tg.git $HOME\.gemini\extensions\antigravity-telegram-bridge
cd $HOME\.gemini\extensions\antigravity-telegram-bridge
powershell -ExecutionPolicy Bypass -File .\install.ps1

Copy-Item config.example.json config.json
icacls config.json /inheritance:r /grant:r "${env:USERNAME}:(R,W)"

# 5. Запустите службу
Start-ScheduledTask -TaskName AntigravityTelegramBridge
```

Мост работает от имени вошедшего пользователя и запускается автоматически при входе в систему. При выходе из системы он останавливается — для автономной работы используйте Linux-хост. Учтите также, что в Windows нет аналога systemd-песочницы; см. [docs/deployment.md](docs/deployment.md#limitations).

#### Установка без uv

`uv` — рекомендуемый способ, именно его используют `install.sh` и `install.ps1`. Если вы предпочитаете другой инструмент, создайте окружение сами — установщики переиспользуют существующий `.venv`.

**Обычные pip и venv:**

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"          # Windows: .venv\Scripts\pip install -e ".[dev]"
```

**conda / mamba:**

```bash
conda create -n agy-bridge python=3.11
conda activate agy-bridge
pip install -e ".[dev]"
```

Обратите внимание: манифест плагина (`antigravity-extension.json`) запускает инструмент через `uv run`, поэтому для работы команды `bridge` внутри agy `uv` всё равно должен быть в `PATH`, даже если окружение собрано иначе. Самому демону uv во время работы не нужен.

### Доступные команды
* `/settings` — графическое меню настроек (выбор модели, effort, таймаутов).
* `/reset` — принудительно завершить текущую сессию и начать новую с чистого листа.
* `/status` — сводка по текущей сессии, потреблению памяти и пути к рабочей директории.
* `/image on|off` — включить/отключить обработку загружаемых изображений.
* `/files` — список файлов во входящей директории сессии.
* `/files clean` — очистка файлов сессии.
* `/queue` — статистика внутренней очереди сообщений.

### Архитектура работы
Под капотом крутится асинхронный демон на Python, который держит long-polling соединение с Telegram (или слушает вебхуки). 
При получении сообщения демон ставит его в FIFO-очередь, извлекает нужный контекст (chat_id, тему) и спавнит дочерний процесс `agy -p`. Вывод `agy` перехватывается и отправляется обратно в Telegram.

```mermaid
flowchart LR
    TG[Telegram API] <-->|long-poll / webhook| Bridge[Daemon]
    Bridge <-->|state.json| State[("Local State")]
    Bridge -->|subprocess| Agy[agy CLI]
    Agy -->|stdout/stderr| Bridge
```

### Траблшутинг
* **`Conflict: terminated by other getUpdates request`** — запущен дубликат бота. Убедитесь, что сервис запущен только в одном экземпляре.
* **Бот не отвечает в группе** — проверьте настройки Group Privacy в BotFather (должно быть Disabled). После изменения настройки может потребоваться передобавить бота в группу или выдать ему права администратора.
* **Ошибки доступа к путям** — демон блокирует попытки выхода за пределы `chats_root`.
