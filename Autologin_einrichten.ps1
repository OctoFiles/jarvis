# Autologin + "nicht mehr sperren" einrichten (muss als Administrator laufen).
# Wird ueber Autologin_einrichten.cmd gestartet.
$ErrorActionPreference = "Continue"

$isAdmin = ([Security.Principal.WindowsPrincipal] `
    [Security.Principal.WindowsIdentity]::GetCurrent()
).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

if (-not $isAdmin) {
    Write-Host "Bitte als Administrator starten (Autologin_einrichten.cmd benutzen)." -ForegroundColor Red
    Read-Host "Enter zum Schliessen"
    exit 1
}

$entfernen = $args -contains "entfernen"
$winlogon  = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon"

Write-Host "=============================================" -ForegroundColor Cyan
Write-Host " Jarvis - Autologin einrichten" -ForegroundColor Cyan
Write-Host "=============================================" -ForegroundColor Cyan
Write-Host ""

if ($entfernen) {
    Set-ItemProperty $winlogon -Name "AutoAdminLogon" -Value "0"
    Remove-ItemProperty $winlogon -Name "DefaultPassword" -ErrorAction SilentlyContinue
    Remove-ItemProperty $winlogon -Name "DefaultUserName" -ErrorAction SilentlyContinue
    Remove-ItemProperty $winlogon -Name "DefaultDomainName" -ErrorAction SilentlyContinue
    Write-Host "Autologin entfernt. Windows fragt beim Start wieder nach dem Passwort." -ForegroundColor Green
    Read-Host "Enter zum Schliessen"
    exit 0
}

$user = $env:USERNAME
$dom  = $env:USERDOMAIN

Write-Host "Benutzer: $dom\$user" -ForegroundColor Gray
Write-Host ""
Write-Host "Bitte jetzt dein WINDOWS-PASSWORT eingeben (wird nicht angezeigt)." -ForegroundColor Yellow
Write-Host "Hinweis: Das Passwort wird fuer die automatische Anmeldung in der" -ForegroundColor DarkGray
Write-Host "Windows-Registrierung gespeichert (nur fuer Administratoren lesbar)." -ForegroundColor DarkGray
Write-Host ""

$secure = Read-Host "Passwort" -AsSecureString
if (-not $secure -or $secure.Length -eq 0) {
    Write-Host "Kein Passwort eingegeben - abgebrochen." -ForegroundColor Red
    Read-Host "Enter zum Schliessen"
    exit 1
}

$bstr  = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)

Set-ItemProperty $winlogon -Name "AutoAdminLogon"      -Value "1"      -Type String
Set-ItemProperty $winlogon -Name "DefaultUserName"     -Value $user    -Type String
Set-ItemProperty $winlogon -Name "DefaultDomainName"   -Value $dom     -Type String
Set-ItemProperty $winlogon -Name "DefaultPassword"     -Value $plain   -Type String
$plain = $null

# "Anmeldung nach dem Aufwachen/Energiesparen erforderlich" = Nein
powercfg /setacvalueindex SCHEME_CURRENT SUB_NONE CONSOLELOCK 0 | Out-Null
powercfg /setdcvalueindex SCHEME_CURRENT SUB_NONE CONSOLELOCK 0 | Out-Null
powercfg /setactive SCHEME_CURRENT | Out-Null

# Ruhezustand/Standby aus (Netzbetrieb), Monitor darf ausgehen.
powercfg /change standby-timeout-ac 0  | Out-Null
powercfg /change hibernate-timeout-ac 0 | Out-Null
powercfg /change monitor-timeout-ac 15 | Out-Null

$check = Get-ItemProperty $winlogon
Write-Host ""
Write-Host "Fertig. Status:" -ForegroundColor Green
Write-Host ("  AutoAdminLogon : {0}" -f $check.AutoAdminLogon)
Write-Host ("  Benutzer       : {0}\{1}" -f $check.DefaultDomainName, $check.DefaultUserName)
Write-Host ("  Passwort gesetzt: {0}" -f ($(if ($check.DefaultPassword) { "ja" } else { "nein" })))
Write-Host ""
Write-Host "Ab dem naechsten Neustart landet Windows direkt auf dem Desktop," -ForegroundColor Cyan
Write-Host "Jarvis startet und die Weboberflaeche ist offen." -ForegroundColor Cyan
Write-Host ""
Write-Host "Rueckgaengig: Autologin_einrichten.cmd nochmal starten und in der" -ForegroundColor DarkGray
Write-Host "Eingabeaufforderung 'entfernen' als Argument benutzen" -ForegroundColor DarkGray
Write-Host "(oder Autologin_entfernen.cmd doppelklicken)." -ForegroundColor DarkGray
Read-Host "Enter zum Schliessen"
