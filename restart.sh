#!/usr/bin/env bash
set -euo pipefail

SERVICE="antigravity-telegram-bridge.service"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -f "${SCRIPT_DIR}/stop.sh" ]]; then
    "${SCRIPT_DIR}/stop.sh"
fi

sleep 1

if command -v systemctl >/dev/null 2>&1 && systemctl --user list-unit-files "${SERVICE}" >/dev/null 2>&1; then
    echo "==> Starting ${SERVICE} via systemd..."
    systemctl --user start "${SERVICE}"
    systemctl --user status "${SERVICE}" --no-pager
else
    echo "==> Starting daemon manually in background..."
    if [[ -f "${SCRIPT_DIR}/.venv/bin/python" ]]; then
        nohup "${SCRIPT_DIR}/.venv/bin/python" -m src.daemon >/dev/null 2>&1 &
        echo "==> Started PID $!"
    else
        echo "ERR: .venv not found. Run ./install.sh first." >&2
        exit 1
    fi
fi
