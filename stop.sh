#!/usr/bin/env bash
set -euo pipefail

SERVICE="antigravity-telegram-bridge.service"

if command -v systemctl >/dev/null 2>&1 && systemctl --user list-unit-files "${SERVICE}" >/dev/null 2>&1; then
    echo "==> Stopping ${SERVICE} via systemd..."
    systemctl --user stop "${SERVICE}"
    echo "==> ${SERVICE} stopped."
else
    echo "==> Terminating any running daemon processes..."
    pkill -f "src\.daemon" || true
    echo "==> Stopped."
fi
