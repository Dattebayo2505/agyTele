[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$TaskName = 'AntigravityTelegramBridge'
$StopScript = Join-Path $PSScriptRoot 'stop.ps1'

if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) {
    Write-Error "Scheduled task '$TaskName' is not registered. Run .\install.ps1 first." -ErrorAction Continue
    exit 1
}

& $StopScript
if ($LASTEXITCODE -ne 0) {
    Write-Error "stop.ps1 failed (exit $LASTEXITCODE); not starting a second daemon." -ErrorAction Continue
    exit $LASTEXITCODE
}

Write-Host "==> Starting $TaskName..." -ForegroundColor Cyan
Enable-ScheduledTask -TaskName $TaskName | Out-Null
Start-ScheduledTask -TaskName $TaskName | Out-Null

$deadline = (Get-Date).AddSeconds(10)
do {
    Start-Sleep -Milliseconds 500
    $state = (Get-ScheduledTask -TaskName $TaskName).State
} while ($state -ne 'Running' -and (Get-Date) -lt $deadline)

Write-Host "==> Task state: $state" -ForegroundColor Green
if ($state -ne 'Running') {
    Write-Error "Task '$TaskName' did not reach Running (state: $state). Check the bridge log." -ErrorAction Continue
    exit 1
}
exit 0
