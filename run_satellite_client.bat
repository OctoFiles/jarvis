@echo off
setlocal
cd /d "%~dp0"

REM Jarvis-Satellit (Laptop-Client) starten.
REM Aufruf:  run_satellite_client.bat <IP-des-Haupt-PCs> [TOKEN] [PORT]

if "%~1"=="" (
    echo.
    echo   Aufruf: run_satellite_client.bat ^<IP-des-Haupt-PCs^> [TOKEN] [PORT]
    echo   Beispiel: run_satellite_client.bat 192.168.1.50 geheim 8542
    echo.
    echo   Einmalig benoetigt: pip install -r jarvis\net\client\requirements-client.txt
    echo.
    pause
    exit /b 1
)

set "HOST=%~1"
set "TOKEN=%~2"
set "PORT=%~3"
if "%PORT%"=="" set "PORT=8542"

set "ARGS=--host %HOST% --port %PORT%"
if not "%TOKEN%"=="" set "ARGS=%ARGS% --token %TOKEN%"

set "CLIENT=%~dp0jarvis\net\client\satellite_client.py"
if exist "%~dp0venv\Scripts\python.exe" (
    "%~dp0venv\Scripts\python.exe" "%CLIENT%" %ARGS%
) else (
    python "%CLIENT%" %ARGS%
)
