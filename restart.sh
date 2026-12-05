#!/usr/bin/env bash
set -euo pipefail

SERVICE="antigravity-telegram-bridge.service"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
RUNTIME_DIR="${HOME}/.antigravity/bridge"
PID_FILE="${RUNTIME_DIR}/runtime/bridge-manual.pid"
LOG_FILE="${RUNTIME_DIR}/logs/bridge.log"

bash "${SCRIPT_DIR}/stop.sh"

if command -v systemctl >/dev/null 2>&1 \
    && systemctl --user cat "${SERVICE}" >/dev/null 2>&1; then
    echo "==> Starting ${SERVICE} via systemd..."
    systemctl --user start "${SERVICE}"
    systemctl --user status "${SERVICE}" --no-pager || true
    exit 0
fi

echo "==> Starting daemon manually in background..."
if [[ ! -x "${SCRIPT_DIR}/.venv/bin/python" ]]; then
    echo "ERR: .venv not found. Run ./install.sh first." >&2
    exit 1
fi
mkdir -p "$(dirname "${PID_FILE}")" "$(dirname "${LOG_FILE}")"
cd "${SCRIPT_DIR}"
export PYTHONUNBUFFERED=1
export AGY_BRIDGE_HEALTH_PORT="${AGY_BRIDGE_HEALTH_PORT:-9100}"
# setsid gives the daemon its own process group so stop.sh can signal agy
# children too; output goes to the same log the systemd unit uses.
if command -v setsid >/dev/null 2>&1; then
    nohup setsid "${SCRIPT_DIR}/.venv/bin/python" -m src.daemon >>"${LOG_FILE}" 2>&1 </dev/null &
else
    nohup "${SCRIPT_DIR}/.venv/bin/python" -m src.daemon >>"${LOG_FILE}" 2>&1 </dev/null &
fi
pid=$!
echo "${pid}" >"${PID_FILE}"
sleep 1
if ! kill -0 "${pid}" 2>/dev/null; then
    echo "ERR: daemon exited immediately; see ${LOG_FILE}" >&2
    rm -f "${PID_FILE}"
    exit 1
fi
echo "==> Started PID ${pid} (log: ${LOG_FILE}, health port ${AGY_BRIDGE_HEALTH_PORT})"
