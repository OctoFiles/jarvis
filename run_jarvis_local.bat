@echo off
title Jarvis (lokal mit Ollama)
cd /d "%~dp0"

tasklist /FI "IMAGENAME eq ollama.exe" 2>NUL | find /I "ollama.exe" >NUL
if errorlevel 1 (
    rem Ollama komplett ohne Fenster starten (kein minimiertes CMD in der Taskleiste).
    powershell -NoProfile -Command "Start-Process -FilePath 'ollama' -ArgumentList 'serve' -WindowStyle Hidden"
    timeout /t 5 /nobreak >nul
)

rem Fensterloser Start ohne CMD-Fenster (pythonw hat keine Konsole).
where pythonw >nul 2>nul
if not errorlevel 1 (
    start "" pythonw main.py
    exit /b 0
)
rem Fallback: kein pythonw gefunden - normaler Start mit Fenster.
python main.py
