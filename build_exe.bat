@echo off
REM Baut Jarvis als eigenstaendige, fensterlose .exe (Ordner "dist\Jarvis").
REM Voraussetzung: Python 3.12 + PyInstaller + alle pip-Abhaengigkeiten installiert.
REM Die Modelle (Piper-Stimme + Wake-Word) werden aus dem lokalen JARVIS_ROOT mitkopiert.
setlocal
cd /d "%~dp0"

REM Projekt-venv bevorzugen: dort liegen nach "setup_und_start.bat" alle
REM Pakete, die der Build braucht (piper, faster-whisper, pyinstaller).
set "PY=%~dp0venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python.exe"

REM Laufende Jarvis-Instanzen beenden. Sonst halten sie die Logdatei im
REM dist-Ordner gesperrt und PyInstaller bricht mit "WinError 32" ab.
tasklist /FI "IMAGENAME eq Jarvis.exe" 2>nul | find /I "Jarvis.exe" >nul
if not errorlevel 1 (
    echo Beende laufende Jarvis-Instanzen ...
    taskkill /F /IM Jarvis.exe >nul 2>nul
    timeout /t 2 >nul
)

REM Modelle: lokal neben dem Projekt bevorzugen, sonst der fruehere F:-Pfad.
set "MODELS=%~dp0JarvisData\models"
if not exist "%MODELS%" set "MODELS=%~dp0..\jarvis\models"

REM openWakeWord laedt seine ONNX-Modelle erst beim ersten Start nach. Ohne
REM sie scheitert der Wake-Word-Standby in der EXE (NO_SUCHFILE), sobald kein
REM Internet da ist. Deshalb VOR dem Bauen herunterladen - Jarvis.spec
REM sammelt sie dann per collect_all ein.
"%PY%" -c "from openwakeword.utils import download_models; download_models()"

REM PyInstaller loescht beim COLLECT das komplette Verzeichnis dist\Jarvis.
REM Dabei gingen am 18.11.2026 Config, Memory, Verlauf und der lokale
REM llama-Ordner verloren. Deshalb das Datenverzeichnis vorher zur Seite
REM legen (Move statt Copy: bleibt auf derselben Partition sofort) und nach
REM dem Build unveraendert zurueckholen.
set "EXEDATA=%~dp0dist\Jarvis\JarvisData"
set "DATABACKUP=%~dp0dist\_JarvisData_buildbackup"
if exist "%EXEDATA%" (
    if exist "%DATABACKUP%" (
        echo.
        echo FEHLER: "%DATABACKUP%" existiert bereits.
        echo Bitte den Ordner pruefen und von Hand nach
        echo   dist\Jarvis\JarvisData
        echo verschieben - sonst gehen die Daten der letzten EXE verloren.
        exit /b 1
    )
    echo Sichere JarvisData vor dem Build ...
    move "%EXEDATA%" "%DATABACKUP%" >nul
    if errorlevel 1 (
        echo.
        echo FEHLER: JarvisData konnte nicht gesichert werden. Build abgebrochen.
        exit /b 1
    )
)

REM Alle Optionen stehen in Jarvis.spec. Deshalb hier KEINE --name/--windowed/
REM --hidden-import-Argumente: PyInstaller lehnt sie mit einer .spec ab.
"%PY%" -m PyInstaller --noconfirm Jarvis.spec
if errorlevel 1 (
    echo.
    echo Build fehlgeschlagen. Siehe Ausgabe oben.
    if exist "%DATABACKUP%" (
        if not exist "dist\Jarvis" mkdir "dist\Jarvis"
        move "%DATABACKUP%" "%EXEDATA%" >nul
    )
    exit /b 1
)

REM Daten der letzten EXE zurueckholen (Config, Memory, Verlauf, llama ...).
if exist "%DATABACKUP%" (
    if exist "%EXEDATA%" (
        echo.
        echo WARNUNG: "%EXEDATA%" existiert bereits.
        echo Die alten Daten liegen in "%DATABACKUP%" und wurden NICHT
        echo automatisch zusammengefuehrt. Bitte von Hand pruefen.
    ) else (
        echo Stelle JarvisData wieder her ...
        move "%DATABACKUP%" "%EXEDATA%" >nul
        if errorlevel 1 (
            echo.
            echo WARNUNG: JarvisData liegt noch in "%DATABACKUP%".
            echo Bitte den Ordner nach "dist\Jarvis\JarvisData" verschieben.
        )
    )
)

REM Modelle + README direkt neben die .exe kopieren (JARVIS_ROOT = <exe>/JarvisData)
if not exist "dist\Jarvis\JarvisData\models" mkdir "dist\Jarvis\JarvisData\models"
xcopy /E /I /Y "%MODELS%" "dist\Jarvis\JarvisData\models" >nul
copy /Y "README_FRIEND.md" "dist\Jarvis\README_FRIEND.md" >nul

echo.
echo Build fertig. Ergebnis liegt in dist\Jarvis\
endlocal
