#!/usr/bin/env bash
# Stop the bridge: via systemd --user when the unit is installed, otherwise
# only the daemon started from THIS checkout (PID file, then a cwd-scoped scan).
set -euo pipefail

SERVICE="antigravity-telegram-bridge.service"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PID_FILE="${HOME}/.antigravity/bridge/runtime/bridge-manual.pid"
TIMEOUT_S="${STOP_TIMEOUT_S:-15}"
# A deliberate stop makes the next start a fresh one (start menu); see src/core/run_marker.py.
STATE_FILE="${AGY_BRIDGE_STATE:-${HOME}/.antigravity/bridge/state.json}"
RUN_MARKER="$(dirname "${STATE_FILE}")/running.json"

if command -v systemctl >/dev/null 2>&1 \
    && systemctl --user cat "${SERVICE}" >/dev/null 2>&1; then
    echo "==> Stopping ${SERVICE} via systemd..."
    systemctl --user stop "${SERVICE}"
    rm -f "${RUN_MARKER}"
    echo "==> ${SERVICE} stopped."
    exit 0
fi

pids=()
if [[ -f "${PID_FILE}" ]]; then
    pid="$(tr -cd '0-9' <"${PID_FILE}")"
    if [[ -n "${pid}" ]] && kill -0 "${pid}" 2>/dev/null; then
        pids+=("${pid}")
    fi
fi
# Fallback: daemons whose working directory is this checkout (Linux /proc).
if command -v pgrep >/dev/null 2>&1; then
    while read -r pid; do
        [[ -n "${pid}" ]] || continue
        cwd="$(readlink "/proc/${pid}/cwd" 2>/dev/null || true)"
        if [[ "${cwd}" == "${SCRIPT_DIR}" ]] && [[ " ${pids[*]-} " != *" ${pid} "* ]]; then
            pids+=("${pid}")
        fi
    done < <(pgrep -f -- "-m src\.daemon" || true)
fi

if [[ ${#pids[@]} -eq 0 ]]; then
    echo "==> No bridge daemon from ${SCRIPT_DIR} is running."
    rm -f "${PID_FILE}" "${RUN_MARKER}"
    exit 0
fi

echo "==> Sending SIGTERM to ${pids[*]}..."
for pid in "${pids[@]}"; do
    # restart.sh starts the daemon with setsid, so its PID is also its process
    # group: signalling the group reaches agy children too.
    kill -TERM -- "-${pid}" 2>/dev/null || kill -TERM "${pid}" 2>/dev/null || true
done

alive=("${pids[@]}")
deadline=$((SECONDS + TIMEOUT_S))
while (( SECONDS < deadline )); do
    alive=()
    for pid in "${pids[@]}"; do
        kill -0 "${pid}" 2>/dev/null && alive+=("${pid}")
    done
    [[ ${#alive[@]} -eq 0 ]] && break
    sleep 0.5
done

if [[ ${#alive[@]} -gt 0 ]]; then
    echo "==> Still running after ${TIMEOUT_S}s, sending SIGKILL to ${alive[*]}" >&2
    for pid in "${alive[@]}"; do
        kill -KILL -- "-${pid}" 2>/dev/null || kill -KILL "${pid}" 2>/dev/null || true
    done
    sleep 0.5
    for pid in "${alive[@]}"; do
        if kill -0 "${pid}" 2>/dev/null; then
            echo "ERR: PID ${pid} did not exit" >&2
            exit 1
        fi
    done
fi

rm -f "${PID_FILE}" "${RUN_MARKER}"
echo "==> Stopped."
