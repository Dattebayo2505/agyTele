#Requires -Version 5.1
<#
    Install the Antigravity Telegram bridge as a per-user Scheduled Task.
    Idempotent: safe to re-run. Deliberately requires no administrator
    rights — the task runs as the current user, which is also what keeps
    agy's OAuth token in the profile it was created in.

    Run it from the checkout you want the task to use (any directory works;
    the plugin is located relative to this script).

    The Linux counterpart is install.sh.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

$PluginDir   = $PSScriptRoot
$RuntimeDir  = Join-Path $HOME '.antigravity\bridge'
$LogDir      = Join-Path $RuntimeDir 'logs'
$ChatsDir    = Join-Path $RuntimeDir 'chats'
$TaskName    = 'AntigravityTelegramBridge'
$TaskXml     = Join-Path $PluginDir 'windows\antigravity-telegram-bridge.task.xml'
$VenvDir     = Join-Path $PluginDir '.venv'
$VenvPython  = Join-Path $VenvDir 'Scripts\python.exe'
$VenvPythonW = Join-Path $VenvDir 'Scripts\pythonw.exe'

function Invoke-Native {
    # Native tools don't throw on failure; fail loudly on a non-zero exit.
    param([string]$What, [scriptblock]$Command)
    & $Command
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed with exit code $LASTEXITCODE"
    }
}

function ConvertTo-XmlText([string]$Value) {
    return [System.Security.SecurityElement]::Escape($Value)
}

Write-Host '==> Creating runtime directories'
foreach ($d in @($LogDir, (Join-Path $RuntimeDir 'runtime'), $ChatsDir)) {
    New-Item -ItemType Directory -Force -Path $d | Out-Null
}

Write-Host '==> Building Python venv'
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Error 'uv is required (https://github.com/astral-sh/uv)'
    exit 3
}
if (-not (Test-Path $VenvPython)) {
    Invoke-Native 'uv venv' { uv venv $VenvDir --python 3.11 }
}
# An editable install registers the package itself; no hand-written .pth needed.
Invoke-Native 'uv pip install' { uv pip install --python $VenvPython --link-mode=copy -e $PluginDir }

# Older installers wrote agytele.pth with a UTF-8 BOM, which Python cannot parse.
$StalePth = Join-Path $VenvDir 'Lib\site-packages\agytele.pth'
if (Test-Path $StalePth) {
    Write-Host '==> Removing stale agytele.pth from an older install'
    Remove-Item -Force $StalePth
    if (Test-Path $StalePth) { Write-Warning "Could not remove $StalePth (file locked?)" }
}

Write-Host '==> Verifying agy CLI is available'
$AgyBin = if ($env:AGY_BIN) { $env:AGY_BIN } else { 'agy' }
if (-not (Get-Command $AgyBin -ErrorAction SilentlyContinue)) {
    Write-Warning "agy CLI ($AgyBin) not found - install it (or set AGY_BIN) before starting the bridge"
}

Write-Host '==> Verifying agy authentication'
$AuthDir = Join-Path $HOME '.gemini\antigravity-cli'
if (-not (Test-Path $AuthDir)) {
    Write-Warning "$AuthDir missing - run ``agy`` interactively once to log in"
}

Write-Host '==> Claude Code chats (optional)'
$ClaudeAdapterPkg  = '@agentclientprotocol/claude-agent-acp@0.115.0'
$ClaudeAdapterHint = "npm install -g $ClaudeAdapterPkg"
$ClaudeAdapter = Get-Command claude-agent-acp -ErrorAction SilentlyContinue
$HaveNode = (Get-Command node -ErrorAction SilentlyContinue) -and (Get-Command npm -ErrorAction SilentlyContinue)
if ($ClaudeAdapter) {
    Write-Host "    claude-agent-acp already installed: $($ClaudeAdapter.Source)"
} elseif ($HaveNode -and [Environment]::UserInteractive) {
    $answer = ''
    # A non-interactive host throws on Read-Host; treat that as "no".
    try { $answer = Read-Host 'Enable Claude Code chats? (installs claude-agent-acp globally) [y/N]' } catch { $answer = '' }
    if ($answer -match '^[Yy]') {
        & npm install -g $ClaudeAdapterPkg
        if ($LASTEXITCODE -ne 0) { Write-Warning "npm install failed - run later: $ClaudeAdapterHint" }
    } else {
        Write-Host "    skipped; to enable later: $ClaudeAdapterHint"
    }
} else {
    Write-Host "    to enable later (needs Node.js and npm): $ClaudeAdapterHint"
}

Write-Host '==> Registering the agy plugin'
# agy loads user plugins from ~/.gemini/config/plugins (the old
# ~/.gemini/extensions is obsolete). A junction needs no admin rights.
$AgyPluginsDir = Join-Path $HOME '.gemini\config\plugins'
$AgyPluginLink = Join-Path $AgyPluginsDir 'telegram-bridge'
New-Item -ItemType Directory -Force -Path $AgyPluginsDir | Out-Null
$existing = Get-Item -LiteralPath $AgyPluginLink -Force -ErrorAction SilentlyContinue
if (-not $existing) {
    New-Item -ItemType Junction -Path $AgyPluginLink -Target $PluginDir | Out-Null
    Write-Host "    linked $AgyPluginLink -> $PluginDir"
} elseif ($existing.FullName.TrimEnd('\') -ieq $PluginDir.TrimEnd('\') -or
          ("$($existing.Target)".TrimEnd('\') -ieq $PluginDir.TrimEnd('\'))) {
    Write-Host '    already registered'
} else {
    Write-Warning "$AgyPluginLink exists and points elsewhere - leaving it alone"
}

Write-Host "==> Registering scheduled task -> $TaskName"
$Identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
$UserName = if ($env:USERDOMAIN -and $env:USERNAME) { "$env:USERDOMAIN\$env:USERNAME" } else { $Identity.Name }
$UserSid  = $Identity.User.Value
# pythonw.exe has no console, so the task never flashes a window at logon.
$TaskPython = if (Test-Path $VenvPythonW) { $VenvPythonW } else { $VenvPython }

# String.Replace, not -replace: paths with '$' or '\' must stay literal.
$xml = Get-Content $TaskXml -Raw
$xml = $xml.Replace('__USER__', (ConvertTo-XmlText $UserName))
$xml = $xml.Replace('__DATE__', (Get-Date -Format 'yyyy-MM-ddTHH:mm:ss'))
$xml = $xml.Replace('__WORKDIR__', (ConvertTo-XmlText $PluginDir))
$xml = $xml.Replace('__VENV_PYTHONW__', (ConvertTo-XmlText $TaskPython))
$xml = $xml.Replace('__VENV_PYTHON__', (ConvertTo-XmlText $VenvPython))

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}
Register-ScheduledTask -TaskName $TaskName -Xml $xml | Out-Null

Write-Host '==> Setting environment for the task'
# The task XML has no <EnvironmentVariables> element, so the log path and
# health port are set machine-side for this user instead. The daemon reads
# both from the environment at startup.
[Environment]::SetEnvironmentVariable(
    'AGY_BRIDGE_LOG_FILE', (Join-Path $LogDir 'bridge.log'), 'User')
[Environment]::SetEnvironmentVariable('AGY_BRIDGE_HEALTH_PORT', '9100', 'User')
[Environment]::SetEnvironmentVariable('PYTHONUNBUFFERED', '1', 'User')

$ConfigPath = Join-Path $PluginDir 'config.json'
if (Test-Path $ConfigPath) {
    Write-Host '==> Restricting config.json to the current user'
    # The chmod 600 equivalent: drop inheritance, grant only this user (by SID,
    # which works for domain, local and Microsoft accounts alike).
    Invoke-Native 'icacls' { icacls $ConfigPath /inheritance:r /grant:r "*${UserSid}:(R,W)" | Out-Null }
    Write-Host '==> Existing config.json detected. Start with:'
    Write-Host "    Start-ScheduledTask -TaskName $TaskName"
} else {
    Write-Host ''
    Write-Host '==> Next steps:'
    Write-Host '  1. Copy and edit the config:'
    Write-Host "       Copy-Item '$PluginDir\config.example.json' '$ConfigPath'"
    Write-Host "       icacls '$ConfigPath' /inheritance:r /grant:r `"*${UserSid}:(R,W)`""
    Write-Host "       notepad '$ConfigPath'"
    Write-Host ''
    Write-Host '  2. Start the bridge:'
    Write-Host "       Start-ScheduledTask -TaskName $TaskName"
    Write-Host ''
    Write-Host '  Optional, for Claude Code chats: install Node.js, then'
    Write-Host "       $ClaudeAdapterHint"
    Write-Host '     and log in once with `claude`.'
    Write-Host ''
}
