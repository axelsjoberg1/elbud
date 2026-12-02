<#
.SYNOPSIS
  Installerar Windows-autostart (Schemaläggaren) för Elbud 24/7-server och öppnar valfritt brandväggsporten.
#>
param(
    [int]$Port = 8050,
    [switch]$OpenFirewall
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$TaskScript = Join-Path $RepoRoot "scripts\run_247_task.ps1"
$FirewallScript = Join-Path $RepoRoot "scripts\open_firewall.ps1"
$TaskName = "Elbud247Server"

$action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$TaskScript`" -Port $Port"

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Description "Startar Elbud 24/7 Dashboard & Paper Trading på port $Port vid inloggning." `
    -Force | Out-Null

Write-Host "OK: Autostart registrerad i Windows Schemaläggaren ($TaskName)." -ForegroundColor Green

if ($OpenFirewall) {
    & $FirewallScript -Port $Port
} else {
    Write-Host "Tips: Kör 'powershell -ExecutionPolicy Bypass -File scripts\open_firewall.ps1' (som Admin) för att öppna TCP-port $Port i Windows-brandväggen." -ForegroundColor Cyan
}
