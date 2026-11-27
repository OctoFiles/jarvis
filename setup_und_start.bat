@echo off
REM Richtet die lokale Python-Umgebung ein und startet Jarvis danach.
REM Einmalig noetig: installiert alle Pakete aus requirements.txt.

setlocal
cd /d "%~dp0"

echo.
echo === Jarvis einrichten ===
echo.

where python >nul 2>nul
if errorlevel 1 (
    echo Python wurde nicht gefunden.
    echo Bitte Python 3.11+ installieren: https://www.python.org/downloads/windows/
    echo Beim Installer "Add python.exe to PATH" anhaken.
    echo.
    pause
    exit /b 1
)

if not exist "venv\Scripts\python.exe" (
    echo [1/2] Virtuelle Umgebung wird angelegt ...
    python -m venv venv
    if errorlevel 1 (
        echo Fehlgeschlagen. Logdatei: %APPDATA%\Jarvis\logs\jarvis.log
        pause
        exit /b 1
    )
) else (
    echo [1/2] Virtuelle Umgebung existiert bereits.
)

echo [2/2] Pakete werden installiert (dauert beim ersten Mal einige Minuten) ...
venv\Scripts\python.exe -m pip install --upgrade pip
venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo Installation fehlgeschlagen. Bitte Internetverbindung pruefen
    echo und den Befehl wiederholen:
    echo     venv\Scripts\python.exe -m pip install -r requirements.txt
    pause
    exit /b 1
)

echo.
echo Fertig - Jarvis startet ...
timeout /t 1 >nul
call "%~dp0run_jarvis.bat"
endlocal
