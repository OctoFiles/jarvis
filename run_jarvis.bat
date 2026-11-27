@echo off
REM Startet Jarvis fensterlos (ohne CMD-Fenster im Hintergrund).
REM
REM Reihenfolge der Python-Suche:
REM   1. venv\Scripts\pythonw.exe  - Projekt-venv, enthaelt alle Pakete
REM   2. pythonw aus dem PATH      - Systeminstallation
REM Fallback ohne pythonw: Start mit sichtbarem Fenster, damit man
REM Fehlermeldungen mitlesen kann.

setlocal
cd /d "%~dp0"

set "VENV_PY=%~dp0venv\Scripts\pythonw.exe"
set "VENV_PY_T=%~dp0venv\Scripts\python.exe"

if exist "%VENV_PY%" (
    if /i "%~1"=="debug" (
        "%VENV_PY_T%" main.py %*
    ) else (
        start "" "%VENV_PY%" main.py %*
    )
    exit /b 0
)

where pythonw >nul 2>nul
if not errorlevel 1 (
    if /i "%~1"=="debug" (
        python main.py %*
    ) else (
        start "" pythonw main.py %*
    )
    exit /b 0
)

REM Kein pythonw gefunden - dann mit sichtbarem Fenster starten.
where python >nul 2>nul
if errorlevel 1 goto :kein_python
python main.py
goto :ende

:kein_python
echo.
echo Jarvis konnte nicht gestartet werden - es wurde kein Python gefunden.
echo.
echo Python 3.11+ installieren:  https://www.python.org/downloads/windows/
echo Beim Installer "Add python.exe to PATH" anhaken.
echo Danach einmalig die Pakete installieren:
echo.
echo     pip install -r requirements.txt
echo.
echo Logdatei: %APPDATA%\Jarvis\logs\jarvis.log
pause
exit /b 1

:ende
if errorlevel 1 (
    echo.
    echo Jarvis wurde mit einem Fehler beendet. Bitte pruefe:
    echo   - Pakete installiert?  pip install -r requirements.txt
    echo   - Logdatei: %APPDATA%\Jarvis\logs\jarvis.log
    pause
)
endlocal
