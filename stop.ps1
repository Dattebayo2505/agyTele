[CmdletBinding()]
param()

$TaskName = 'AntigravityTelegramBridge'

Write-Host "==> Stopping $TaskName..." -ForegroundColor Cyan
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Disable-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Out-Null
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Out-Null
    Write-Host "==> Scheduled task disabled and stopped." -ForegroundColor Green
} else {
    Write-Warning "Scheduled task '$TaskName' is not registered."
}

# Clean up any residual daemon processes
$BridgeProcesses = Get-CimInstance Win32_Process -Filter "name LIKE 'python%'" -ErrorAction SilentlyContinue | Where-Object {
    $_.CommandLine -and $_.CommandLine -match "src\.daemon" -and $_.CommandLine -match [regex]::Escape($PSScriptRoot)
}
if ($BridgeProcesses) {
    foreach ($p in $BridgeProcesses) {
        Write-Host "==> Terminating residual process PID $($p.ProcessId)" -ForegroundColor Yellow
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "==> Antigravity Telegram Bridge is stopped." -ForegroundColor Green
