<#
.SYNOPSIS
  Stoppar Elbud 24/7-servern.
#>
param(
    [int]$Port = 8050
)

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PidFile = Join-Path $RepoRoot "data\logs\elbud_247.pid"
$stopped = $false

$task = Get-ScheduledTask -TaskName "Elbud247Server" -ErrorAction SilentlyContinue
if ($task -and $task.State -eq "Running") {
    Stop-ScheduledTask -TaskName "Elbud247Server" -ErrorAction SilentlyContinue
    Write-Host "Stoppade schemalagd uppgift Elbud247Server." -ForegroundColor Green
    $stopped = $true
}

if (Test-Path $PidFile) {
    $savedPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1).Trim()
    if ($savedPid -match '^\d+$') {
        $proc = Get-Process -Id ([int]$savedPid) -ErrorAction SilentlyContinue
        if ($proc) {
            Stop-Process -Id $proc.Id -Force
            Write-Host "Stoppade Elbud 24/7-server (PID $($proc.Id))." -ForegroundColor Green
            $stopped = $true
        }
    }
    Remove-Item $PidFile -Force -ErrorAction SilentlyContinue
}

$listening = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
foreach ($conn in $listening) {
    $p = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue
    if ($p -and $p.ProcessName -like "python*") {
        Stop-Process -Id $p.Id -Force
        Write-Host "Stoppade lyssnande Python-process på port $Port (PID $($p.Id))." -ForegroundColor Green
        $stopped = $true
    }
}

if (-not $stopped) {
    Write-Host "Ingen körande Elbud 24/7-server hittades på port $Port." -ForegroundColor Yellow
}
