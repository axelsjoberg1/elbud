<#
.SYNOPSIS
  Öppnar TCP-port 8050 i Windows-brandväggen för Elbud 24/7 Dashboard på hemnätverket (LAN).
  Begär automatiskt administratörsrättigheter (UAC) om skriptet körs utan admin.
#>
param(
    [int]$Port = 8050,
    [switch]$IncludePublic
)

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)

if (-not $isAdmin) {
    Write-Host "Begär administratörsrättigheter (UAC) för att öppna TCP-port $Port i Windows-brandväggen..." -ForegroundColor Yellow
    $argList = @("-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-Port", "$Port")
    if ($IncludePublic) { $argList += "-IncludePublic" }
    Start-Process powershell.exe -Verb RunAs -ArgumentList $argList -Wait
    exit $LASTEXITCODE
}

$ruleName = "Elbud Dashboard (TCP $Port)"
$profiles = if ($IncludePublic) { "Domain,Private,Public" } else { "Domain,Private" }

$existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
if ($existing) {
    Remove-NetFirewallRule -DisplayName $ruleName
}

New-NetFirewallRule `
    -DisplayName $ruleName `
    -Description "Tillåter inkommande trafik till Elbud 24/7 Dashboard på TCP-port $Port." `
    -Direction Inbound `
    -Protocol TCP `
    -LocalPort $Port `
    -Action Allow `
    -Profile $profiles | Out-Null

Write-Host "OK: Windows-brandväggen tillåter nu inkommande TCP-port $Port ($profiles)." -ForegroundColor Green
