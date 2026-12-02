<#
.SYNOPSIS
  Förgrundsloop för Windows Schemaläggaren (Elbud247Server).
  Kör Waitress-dashboarden + 24/7 Paper Trading direkt så Schemaläggaren kan övervaka och starta om vid krasch.
#>
param(
    [int]$Port = 8050,
    [string]$BindHost = "0.0.0.0"
)

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$LogDir = Join-Path $RepoRoot "data\logs"
$OutLog = Join-Path $LogDir "elbud_247.log"
$ErrLog = Join-Path $LogDir "elbud_247.err.log"
$PidFile = Join-Path $LogDir "elbud_247.pid"

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
Set-Location $RepoRoot

$proc = Start-Process `
    -FilePath $PythonExe `
    -ArgumentList @("run_dashboard.py", "--host", $BindHost, "--port", "$Port", "--with-247") `
    -WorkingDirectory $RepoRoot `
    -NoNewWindow `
    -RedirectStandardOutput $OutLog `
    -RedirectStandardError $ErrLog `
    -PassThru

$proc.Id | Set-Content -Path $PidFile -Encoding ascii
$proc.WaitForExit()
exit $proc.ExitCode
