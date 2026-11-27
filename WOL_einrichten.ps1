# Wake-on-LAN scharf machen + Schnellstart abschalten (als Administrator).
# Wird ueber WOL_einrichten.vbs gestartet (UAC-Abfrage).
$ErrorActionPreference = "Continue"

$isAdmin = ([Security.Principal.WindowsPrincipal] `
    [Security.Principal.WindowsIdentity]::GetCurrent()
).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    Write-Host "Bitte als Administrator starten (WOL_einrichten.vbs)." -ForegroundColor Red
    Read-Host "Enter zum Schliessen"
    exit 1
}

Write-Host "=============================================" -ForegroundColor Cyan
Write-Host " Jarvis - Wake-on-LAN einrichten" -ForegroundColor Cyan
Write-Host "=============================================" -ForegroundColor Cyan
Write-Host ""

# 1) Schnellstart aus. Sonst ist "Herunterfahren" nur ein halber Ruhezustand
#    und viele Netzwerkkarten ignorieren dann das Magic Packet.
try {
    Set-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power" `
        -Name "HiberbootEnabled" -Value 0 -Type DWord
    Write-Host "[ok] Schnellstart deaktiviert" -ForegroundColor Green
} catch {
    Write-Host "[!] Schnellstart: $($_.Exception.Message)" -ForegroundColor Yellow
}

# 2) Netzwerkkarte: Magic Packet darf den PC wecken.
$nic = Get-NetAdapter -Physical | Where-Object { $_.Status -eq "Up" } | Select-Object -First 1
if (-not $nic) {
    Write-Host "[!] Keine aktive Netzwerkkarte gefunden." -ForegroundColor Red
    Read-Host "Enter zum Schliessen"
    exit 1
}
Write-Host "Netzwerkkarte: $($nic.Name) ($($nic.InterfaceDescription))" -ForegroundColor Gray

powercfg /deviceenablewake "$($nic.InterfaceDescription)" | Out-Null

$props = @(
    "Bei Magic Packet aufwecken",
    "Wake on magic packet when system is in the S0ix power state",
    "Wake-On-Lan herunterfahren",
    "Wake on Magic Packet",
    "Shutdown Wake-On-Lan"
)
foreach ($p in $props) {
    $hit = Get-NetAdapterAdvancedProperty -Name $nic.Name -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -eq $p }
    if ($hit) {
        if ($hit.DisplayValue -ne "Aktiviert" -and $hit.DisplayValue -ne "Enabled") {
            Set-NetAdapterAdvancedProperty -Name $nic.Name -DisplayName $p `
                -DisplayValue "Aktiviert" -NoRestart -ErrorAction SilentlyContinue
            Write-Host "[ok] $p -> Aktiviert" -ForegroundColor Green
        } else {
            Write-Host "[ok] $p war schon aktiv" -ForegroundColor Green
        }
    }
}

Write-Host ""
Write-Host "Aufweck-faehige Geraete:" -ForegroundColor Cyan
powercfg /devicequery wake_armed
Write-Host ""
Write-Host "Fertig." -ForegroundColor Green
Write-Host "Der PC kann jetzt per Magic Packet aus dem Netzwerk geweckt werden." -ForegroundColor Gray
Write-Host "Zum Wecken aus dem Internet braucht es einen Helfer im Heimnetz" -ForegroundColor Gray
Write-Host "(z.B. die FRITZ!Box: Heimnetz > Netzwerk > Geraet > 'Computer aufwecken')." -ForegroundColor Gray
Read-Host "Enter zum Schliessen"
