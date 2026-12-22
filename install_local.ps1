# Installiert den gebauten Stand nach D:\Jarvis - in der richtigen Verteilung.
#
# Die Release-Struktur ist:
#   Jarvis.exe          = Rust/Tauri-Fenster  (desktop/src-tauri, ~10 MB)
#   jarvis-backend.exe  = Python-Backend      (dist\Jarvis\Jarvis.exe, ~30 MB)
#   _internal\          = Python-Bibliotheken
#
# Frueher wurde der Python-Build als "Jarvis.exe" kopiert und hat damit den
# Rust-Starter ueberschrieben - danach startete die alte Python-Oberflaeche
# statt der Tauri-App. Dieses Skript fasst Jarvis.exe nur an, wenn eine neue
# Tauri-EXE existiert.
param(
    [string]$Source = "D:\ki\opencode projekts\jarvis-app\jarvis-app",
    [string]$Target = "D:\Jarvis"
)
$ErrorActionPreference = "Continue"

$dist = Join-Path $Source "dist\Jarvis"
$tauri = Join-Path $Source "desktop\src-tauri\target\release\jarvis-desktop.exe"
if (-not (Test-Path (Join-Path $dist "Jarvis.exe"))) {
    Write-Error "Kein Build gefunden: $dist\Jarvis.exe (erst build_exe.bat ausfuehren)."
    exit 1
}

Write-Host "1/3 Prozesse beenden ..."
Stop-Process -Name jarvis-backend, Jarvis -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 3

Write-Host "2/3 Backend + Bibliotheken kopieren ..."
# /XF Jarvis.exe: der Python-Build darf NICHT als Jarvis.exe landen.
robocopy $dist $Target /E /XD JarvisData /XF Jarvis.exe /NFL /NDL /NJH /NJS | Out-Null
$rc = $LASTEXITCODE
if ($rc -ge 8) {
    Write-Error "Robocopy fehlgeschlagen (Code $rc)."
    exit 1
}
Copy-Item (Join-Path $dist "Jarvis.exe") (Join-Path $Target "jarvis-backend.exe") -Force

Write-Host "3/3 Rust-Starter pruefen ..."
$launcher = Join-Path $Target "Jarvis.exe"
$launcherSize = if (Test-Path $launcher) { (Get-Item $launcher).Length } else { 0 }
if (Test-Path $tauri) {
    # Neue Tauri-EXE uebernehmen, wenn sie sich unterscheidet.
    # Vergleich per Hash: zwei Builds koennen exakt gleich gross sein und
    # trotzdem anderen Code enthalten (nur eine URL geaendert) - mit dem
    # reinen Groessenvergleich blieb dann die alte EXE liegen.
    $newSize = (Get-Item $tauri).Length
    $newHash = (Get-FileHash $tauri -Algorithm SHA256).Hash
    $oldHash = if ($launcherSize -gt 0) { (Get-FileHash $launcher -Algorithm SHA256).Hash } else { "" }
    if ($newHash -ne $oldHash) {
        Copy-Item $tauri $launcher -Force
        Write-Host "  Tauri-Starter aktualisiert ($newSize Bytes)."
    } else {
        Write-Host "  Tauri-Starter unveraendert."
    }
} elseif ($launcherSize -lt 15000000) {
    Write-Host "  Tauri-Starter vorhanden ($launcherSize Bytes)."
} else {
    Write-Warning "  Jarvis.exe sieht nach dem Python-Build aus ($launcherSize Bytes) - Tauri-Build fehlt (cargo build --release in desktop/src-tauri)."
}

Get-ChildItem $Target -Filter *.exe |
    Select-Object Name, Length |
    Format-Table -AutoSize
Write-Host "Fertig. Start: $launcher"
