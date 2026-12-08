[CmdletBinding()]
param(
    # Seconds to wait for every bridge process to exit before giving up.
    [int]$TimeoutSeconds = 15
)

$ErrorActionPreference = 'Stop'
$TaskName = 'AntigravityTelegramBridge'
$Root = $PSScriptRoot.TrimEnd('\')
$VenvPrefix = (Join-Path $Root '.venv') + '\'

Write-Host "==> Stopping $TaskName..." -ForegroundColor Cyan
if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    try {
        Disable-ScheduledTask -TaskName $TaskName | Out-Null
        Stop-ScheduledTask -TaskName $TaskName | Out-Null
        Write-Host "==> Scheduled task disabled and stopped." -ForegroundColor Green
    } catch {
        Write-Warning "Could not stop scheduled task '$TaskName': $($_.Exception.Message)"
    }
} else {
    Write-Warning "Scheduled task '$TaskName' is not registered."
}

function Get-BridgeProcessTree {
    # The .venv python.exe is a uv launcher stub: the real interpreter is a
    # child whose command line does not mention this folder, so match the
    # stub (by command line or executable path) and then walk its children.
    $all = @(Get-CimInstance Win32_Process)
    $children = @{}
    foreach ($p in $all) {
        $key = [int]$p.ParentProcessId
        if (-not $children.ContainsKey($key)) { $children[$key] = New-Object System.Collections.ArrayList }
        [void]$children[$key].Add($p)
    }
    $roots = @($all | Where-Object {
        $_.ProcessId -ne $PID -and (
            ($_.CommandLine -and $_.CommandLine.IndexOf($Root, [StringComparison]::OrdinalIgnoreCase) -ge 0 -and
                $_.CommandLine -match 'src\.daemon|agy-to-tg') -or
            ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($VenvPrefix, [StringComparison]::OrdinalIgnoreCase) -and
                $_.CommandLine -match 'src\.daemon|agy-to-tg')
        )
    })
    $found = @{}
    $queue = New-Object System.Collections.Queue
    foreach ($r in $roots) { $queue.Enqueue($r) }
    while ($queue.Count -gt 0) {
        $p = $queue.Dequeue()
        $procId = [int]$p.ProcessId
        if ($found.ContainsKey($procId)) { continue }
        $found[$procId] = $p
        if ($children.ContainsKey($procId)) {
            foreach ($c in $children[$procId]) {
                # Guard against PID reuse: a child must have started after its parent.
                if ($c.CreationDate -ge $p.CreationDate) { $queue.Enqueue($c) }
            }
        }
    }
    return [pscustomobject]@{ Roots = $roots; All = @($found.Values) }
}

$tree = Get-BridgeProcessTree
if ($tree.All.Count -gt 0) {
    foreach ($r in $tree.Roots) {
        Write-Host "==> Terminating process tree rooted at PID $($r.ProcessId)" -ForegroundColor Yellow
        & taskkill.exe /F /T /PID $r.ProcessId 2>&1 | Out-Null
    }
    # taskkill /T can miss children re-parented mid-kill; sweep what's left.
    foreach ($p in $tree.All) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
    }

    $ids = @($tree.All | ForEach-Object { [int]$_.ProcessId })
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        $alive = @($ids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
        if ($alive.Count -eq 0) { break }
        Start-Sleep -Milliseconds 250
    } while ((Get-Date) -lt $deadline)

    if ($alive.Count -gt 0) {
        Write-Error "Bridge processes still running after ${TimeoutSeconds}s: $($alive -join ', ')" -ErrorAction Continue
        exit 1
    }
}

# A deliberate stop: the next start is a fresh one (start menu, no agent or project picked).
# taskkill /F gives the daemon no chance to remove this itself.
$StateFile = if ($env:AGY_BRIDGE_STATE) { $env:AGY_BRIDGE_STATE } else { Join-Path $HOME '.antigravity\bridge\state.json' }
Remove-Item -LiteralPath (Join-Path (Split-Path $StateFile -Parent) 'running.json') -Force -ErrorAction SilentlyContinue

Write-Host "==> Antigravity Telegram Bridge is stopped." -ForegroundColor Green
exit 0
