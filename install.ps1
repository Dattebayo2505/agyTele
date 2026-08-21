#Requires -Version 5.1
<#
    Install the Antigravity Telegram bridge as a per-user Scheduled Task.
    Idempotent: safe to re-run. Deliberately requires no administrator
    rights — the task runs as the current user, which is also what keeps
    agy's OAuth token in the profile it was created in.

    The Linux counterpart is install.sh.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

$PluginDir  = $PSScriptRoot
$RuntimeDir = Join-Path $HOME '.antigravity\bridge'
$LogDir     = Join-Path $RuntimeDir 'logs'
$ChatsDir   = Join-Path $RuntimeDir 'chats'
$TaskName   = 'AntigravityTelegramBridge'
$TaskXml    = Join-Path $PluginDir 'windows\antigravity-telegram-bridge.task.xml'
$VenvPython = Join-Path $PluginDir '.venv\Scripts\python.exe'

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
    uv venv (Join-Path $PluginDir '.venv') --python 3.11
}
uv pip install --python $VenvPython --link-mode=copy pyyaml httpx
$SitePackages = Join-Path $PluginDir '.venv\Lib\site-packages'
if (Test-Path $SitePackages) {
    Set-Content -Path (Join-Path $SitePackages 'agytele.pth') -Value $PluginDir -Encoding utf8
}

Write-Host '==> Verifying agy CLI is available'
if (-not (Get-Command agy -ErrorAction SilentlyContinue)) {
    Write-Warning 'agy CLI not found on PATH - install it before starting the bridge'
}

Write-Host '==> Verifying agy authentication'
$AuthDir = Join-Path $HOME '.gemini\antigravity-cli'
if (-not (Test-Path $AuthDir)) {
    Write-Warning "$AuthDir missing - run ``agy`` interactively once to log in"
}

Write-Host "==> Registering scheduled task -> $TaskName"
$xml = (Get-Content $TaskXml -Raw) `
    -replace '__USER__', "$env:USERDOMAIN\$env:USERNAME" `
    -replace '__DATE__', (Get-Date -Format 'yyyy-MM-ddTHH:mm:ss') `
    -replace '__WORKDIR__', [System.Security.SecurityElement]::Escape($PluginDir) `
    -replace '__VENV_PYTHON__', [System.Security.SecurityElement]::Escape($VenvPython)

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
    # The chmod 600 equivalent: drop inheritance, grant only this user.
    icacls $ConfigPath /inheritance:r /grant:r "${env:USERNAME}:(R,W)" | Out-Null
    Write-Host '==> Existing config.json detected. Start with:'
    Write-Host "    Start-ScheduledTask -TaskName $TaskName"
} else {
    Write-Host ''
    Write-Host '==> Next steps:'
    Write-Host '  1. Copy and edit the config:'
    Write-Host "       Copy-Item '$PluginDir\config.example.json' '$ConfigPath'"
    Write-Host "       icacls '$ConfigPath' /inheritance:r /grant:r `"${env:USERNAME}:(R,W)`""
    Write-Host "       notepad '$ConfigPath'"
    Write-Host ''
    Write-Host '  2. Start the bridge:'
    Write-Host "       Start-ScheduledTask -TaskName $TaskName"
    Write-Host ''
}
