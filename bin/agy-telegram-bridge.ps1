#Requires -Version 5.1
<#
    Control the Antigravity Telegram bridge daemon from PowerShell or an agent.
    Usage: agy-telegram-bridge.ps1 <start|stop|status|logs|setup> [lines]
    Prints one JSON object: {"ok": bool, "output": str}.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('start', 'stop', 'status', 'logs', 'setup')]
    [string]$Action = 'status',

    [Parameter(Position = 1)]
    [ValidateRange(1, 10000)]
    [int]$Lines = 50
)

$ErrorActionPreference = 'Stop'
$PluginDir = Split-Path -Parent $PSScriptRoot
$Payload = if ($Action -eq 'logs') {
    @{ action = $Action; lines = $Lines } | ConvertTo-Json -Compress
} else {
    @{ action = $Action } | ConvertTo-Json -Compress
}

$VenvPython = Join-Path $PluginDir '.venv\Scripts\python.exe'
Push-Location $PluginDir
try {
    if (Test-Path $VenvPython) {
        $Payload | & $VenvPython -m src.control
    } else {
        $Payload | & uv run --no-sync --project $PluginDir python -m src.control
    }
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
