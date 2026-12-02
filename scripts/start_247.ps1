<#
.SYNOPSIS
  Startar Elbud 24/7-server (Dashboard på 0.0.0.0:8050 + automatisk Paper Trading) i bakgrunden.
#>
param(
    [int]$Port = 8050,
    [string]$BindHost = "0.0.0.0"
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$LogDir = Join-Path $RepoRoot "data\logs"
$OutLog = Join-Path $LogDir "elbud_247.log"
$ErrLog = Join-Path $LogDir "elbud_247.err.log"
$PidFile = Join-Path $LogDir "elbud_247.pid"

if (-not (Test-Path $PythonExe)) {
    throw "Virtuell miljö saknas: $PythonExe. Kör 'python -m venv .venv' och 'pip install -e .' först."
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

# Kontrollera om servern redan lyssnar på porten
$listening = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listening) {
    Write-Host "Elbud (eller annan process PID $($listening[0].OwningProcess)) lyssnar redan på port $Port." -ForegroundColor Yellow
    exit 0
}

$proc = Start-Process `
    -FilePath $PythonExe `
    -ArgumentList @("run_dashboard.py", "--host", $BindHost, "--port", "$Port", "--with-247") `
    -WorkingDirectory $RepoRoot `
    -WindowStyle Hidden `
    -RedirectStandardOutput $OutLog `
    -RedirectStandardError $ErrLog `
    -PassThru

$proc.Id | Set-Content -Path $PidFile -Encoding ascii

# Vänta upp till 10 sekunder på att /api/health svarar
$healthy = $false
for ($i = 0; $i -lt 20; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 2
        if ($resp.status -eq "ok") {
            $healthy = $true
            break
        }
    } catch {
        # Servern startar fortfarande
    }
}

if (-not $healthy) {
    Write-Host "VARNING: Process PID $($proc.Id) startades men svarade inte på /api/health inom 10s. Kolla $ErrLog" -ForegroundColor Red
    exit 1
}

$lanIp = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
    Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
    Select-Object -First 1 -ExpandProperty IPAddress)

Write-Host "Elbud 24/7-server startad (PID $($proc.Id))!" -ForegroundColor Green
Write-Host "  Lokal URL: http://127.0.0.1:$Port"
if ($lanIp) {
    Write-Host "  LAN URL:   http://${lanIp}:$Port"
}
Write-Host "  Loggar:    $OutLog"
