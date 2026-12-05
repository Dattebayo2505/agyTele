#!/usr/bin/env bash
# Install the Antigravity Telegram bridge as a systemd --user service.
# Idempotent: safe to re-run. Works from any checkout location: the plugin
# directory is the directory containing this script.
set -euo pipefail

if [[ "$(uname -s)" != "Linux" ]]; then
    echo "install.sh targets Linux (systemd --user)." >&2
    echo "On Windows, run install.ps1 from PowerShell instead." >&2
    exit 2
fi

PLUGIN_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
RUNTIME_DIR="${HOME}/.antigravity/bridge"
LOG_DIR="${RUNTIME_DIR}/logs"
CHATS_DIR="${RUNTIME_DIR}/chats"
SYSTEMD_USER_DIR="${HOME}/.config/systemd/user"
SERVICE_TEMPLATE="${PLUGIN_DIR}/systemd/antigravity-telegram-bridge.service.template"
SERVICE_TARGET="${SYSTEMD_USER_DIR}/antigravity-telegram-bridge.service"
LOGROTATE_TEMPLATE="${PLUGIN_DIR}/systemd/antigravity-telegram-bridge.logrotate"
LOGROTATE_RENDERED="${RUNTIME_DIR}/antigravity-telegram-bridge.logrotate"
# agy loads user plugins from here (the old ~/.gemini/extensions/ is obsolete).
AGY_PLUGINS_DIR="${HOME}/.gemini/config/plugins"
AGY_PLUGIN_LINK="${AGY_PLUGINS_DIR}/telegram-bridge"

cd "${PLUGIN_DIR}"

# sed replacement strings treat '&', '|' and '\' specially.
sed_escape() { printf '%s' "$1" | sed -e 's/[&|\\]/\\&/g'; }

echo "==> Plugin directory: ${PLUGIN_DIR}"
echo "==> Creating runtime directories"
mkdir -p "${LOG_DIR}" "${RUNTIME_DIR}/runtime" "${CHATS_DIR}" "${SYSTEMD_USER_DIR}"

echo "==> Building Python venv"
if ! command -v uv >/dev/null 2>&1; then
    echo "uv is required (https://github.com/astral-sh/uv)." >&2
    echo "Without uv: python3 -m venv .venv && .venv/bin/pip install -e . (then re-run with uv on PATH, or render the unit by hand)." >&2
    exit 3
fi
if [[ ! -d .venv ]]; then
    uv venv .venv --python 3.11
fi
uv pip install --python "${PLUGIN_DIR}/.venv/bin/python" --quiet -e "${PLUGIN_DIR}"

VENV_PYTHON="${PLUGIN_DIR}/.venv/bin/python"

echo "==> Verifying agy CLI is available"
AGY_BIN_CHECK="${AGY_BIN:-agy}"
if ! command -v "${AGY_BIN_CHECK}" >/dev/null 2>&1; then
    echo "WARN: agy CLI (${AGY_BIN_CHECK}) not found — install it (or set AGY_BIN) before starting the bridge" >&2
fi

echo "==> Verifying agy authentication"
if [[ ! -d "${HOME}/.gemini/antigravity-cli" ]]; then
    echo "WARN: ${HOME}/.gemini/antigravity-cli missing — run \`agy\` interactively once to log in" >&2
fi

echo "==> Registering the agy plugin -> ${AGY_PLUGIN_LINK}"
mkdir -p "${AGY_PLUGINS_DIR}"
if [[ "$(cd "${AGY_PLUGIN_LINK}" 2>/dev/null && pwd -P || true)" == "${PLUGIN_DIR}" ]]; then
    echo "    already registered"
elif [[ -e "${AGY_PLUGIN_LINK}" || -L "${AGY_PLUGIN_LINK}" ]]; then
    echo "WARN: ${AGY_PLUGIN_LINK} exists and points elsewhere — leaving it alone" >&2
else
    ln -s "${PLUGIN_DIR}" "${AGY_PLUGIN_LINK}"
fi

echo "==> Rendering systemd unit -> ${SERVICE_TARGET}"
sed \
    -e "s|__HOME__|$(sed_escape "${HOME}")|g" \
    -e "s|__PLUGIN_DIR__|$(sed_escape "${PLUGIN_DIR}")|g" \
    -e "s|__VENV_PYTHON__|$(sed_escape "${VENV_PYTHON}")|g" \
    "${SERVICE_TEMPLATE}" > "${SERVICE_TARGET}"

echo "==> Reloading systemd --user and enabling unit"
systemctl --user daemon-reload
systemctl --user enable antigravity-telegram-bridge.service

echo "==> Rendering logrotate config -> ${LOGROTATE_RENDERED}"
USER_NAME="$(id -un)"
GROUP_NAME="$(id -gn)"
sed \
    -e "s|__HOME__|$(sed_escape "${HOME}")|g" \
    -e "s|__USER__|$(sed_escape "${USER_NAME}")|g" \
    -e "s|__GROUP__|$(sed_escape "${GROUP_NAME}")|g" \
    "${LOGROTATE_TEMPLATE}" > "${LOGROTATE_RENDERED}"
if [[ -w /etc/logrotate.d ]]; then
    cp "${LOGROTATE_RENDERED}" /etc/logrotate.d/antigravity-telegram-bridge
    echo "    installed to /etc/logrotate.d/antigravity-telegram-bridge"
else
    echo "WARN: no write access to /etc/logrotate.d — to enable log rotation run:" >&2
    echo "    sudo cp ${LOGROTATE_RENDERED} /etc/logrotate.d/antigravity-telegram-bridge" >&2
fi

if [[ ! -f "${PLUGIN_DIR}/config.json" ]]; then
    cat <<EOF

==> Next steps:
  1. Copy and edit the config:
       cp ${PLUGIN_DIR}/config.example.json ${PLUGIN_DIR}/config.json
       chmod 600 ${PLUGIN_DIR}/config.json
       \$EDITOR ${PLUGIN_DIR}/config.json

  2. Start the bridge:
       systemctl --user start antigravity-telegram-bridge.service

  3. Or, from a shell / agy session (telegram-bridge skill):
       ${PLUGIN_DIR}/bin/agy-telegram-bridge start

EOF
else
    chmod 600 "${PLUGIN_DIR}/config.json"
    echo "==> Existing config.json detected (permissions set to 600). Start with:"
    echo "    systemctl --user start antigravity-telegram-bridge.service"
fi
