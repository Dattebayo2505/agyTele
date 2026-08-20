[CmdletBinding()]
param()

$TaskName = 'AntigravityTelegramBridge'
$StopScript = Join-Path $PSScriptRoot 'stop.ps1'

if (Test-Path $StopScript) {
    & $StopScript
} else {
    Disable-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Out-Null
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Out-Null
}

Start-Sleep -Seconds 1

Write-Host "==> Starting $TaskName..." -ForegroundColor Cyan
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Enable-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Out-Null
    Start-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Out-Null
    Start-Sleep -Seconds 1
    $state = (Get-ScheduledTask -TaskName $TaskName).State
    Write-Host "==> Task state: $state" -ForegroundColor Green
} else {
    Write-Error "Scheduled task '$TaskName' is not registered. Run .\install.ps1 first."
}
