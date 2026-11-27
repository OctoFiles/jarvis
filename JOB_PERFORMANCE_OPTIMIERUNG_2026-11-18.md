# JOB Performance: Startzeit, RAM und Leerlauf-CPU

**Datum:** 2026-11-18
**Projekt:** `D:\ki\opencode projekts\jarvis-app\jarvis-app` (verbindlicher Arbeitsstand)
**Umgebung:** Windows, Python 3.12 (Projekt-venv), PySide6, 1920x1080 @ DPR 1,0

---

## 1. Ausgangslage und Vorgehen

Vor der ersten Änderung wurde ein reproduzierbarer Benchmark gebaut
(`benchmarks/benchmark_startup.py`), der den echten Startpfad in einem
frischen Prozess vermisst:

| Phase | Messung |
|---|---|
| Import `PySide6.QtWidgets` | ja |
| Import `jarvis.gui.main_window` (inkl. Agent, Tool-Registry, TTS, OCR) | ja |
| Erzeugung der `QApplication` | ja |
| Konstruktion des `MainWindow` | ja |
| `show()` + erste Event-Loop-Runden | ja |
| Working Set / Private Bytes / Commit / USS / Threads / Handles | ja |
| optional: Leerlauf-CPU über echte Event-Loop-Zeit | `--idle-seconds` |

Der Benchmark läuft mit `QT_QPA_PLATFORM=offscreen`, einem temporären
`JARVIS_ROOT` und deaktivierten optionalen Diensten (Web-Bridge, Telegram,
Satellit, Guardian, Modell-Warmups). Damit ist er reproduzierbar und fasst
weder echte Konfiguration noch echte Daten an. **Alle Zahlen unten sind
gemessen, nicht geschätzt.**

Zusätzlich wurde per `-X importtime` und `cProfile` analysiert, welche
Importe und Aufrufe die Zeit tatsächlich verbrauchen. Ergebnis:

* `jarvis.gui.main_window` kalt: **~12,3 s** (Bestand vor allen Änderungen)
* davon `jarvis.tools.registry` 3,7 s, `jarvis.ai.agent` 6,9 s,
  `jarvis.gui.settings_dialog` 2,3 s, `jarvis.tts.kokoro_tts` 1,8 s
* Im Konstruktor: `httpx.Client(...)` (CA-Zertifikate + HTTP/2-Stack) 0,53 s,
  `psutil.cpu_percent(interval=0.2)` 0,2 s (blockierend im GUI-Aufbau)

---

## 2. Architekturentscheidung: keine vollständige Rust/Tauri-Migration in diesem Durchgang

Die Vorgabe war, Rust/Tauri 2 nur dort einzusetzen, wo es im vorhandenen Code
messbar sinnvoll ist. Das ist hier **nicht** der Fall, und zwar aus belegbaren
Gründen:

1. **Die Startzeit ist Python-Importzeit, nicht Rechenzeit.** 815 ms des
   Fensterstarts sind Modulimporte; ein Rust-Kern würde daran nichts ändern,
   solange die Python-Module importiert werden.
2. **Die Oberfläche ist tief in Qt verwurzelt.** 97 Python-Module,
   2790 Zeilen `main_window.py`, Plasma-Bühne mit eigener Zeichenlogik,
   `QSystemTrayIcon`, `QMediaPlayer`, Stylesheets. Eine Tauri-UI wäre eine
   komplette Neuimplementierung (WebView2 + WebGL-Renderer) – also ein
   Produktneubau, kein Performance-Fix.
3. **Audio/COM verlangt Thread-Affinität.** `CaptureManager`, Audio-Owner,
   COM-Init (`CoInitialize`/`CoUninitialize`), `pycaw`, `sounddevice`,
   `openWakeWord`. Diese Lebenszyklen sind korrekt und dürfen nicht durch
   eine Parallelimplementierung gefährdet werden.
4. **Der Leerlauf-CPU-Verbrauch ist Zeichenlast, nicht Rechenlast.** Er
   entsteht im Qt-Rasterizer (große weichgezeichnete Flächen). Ein Rust-Kern
   könnte das nur ersetzen, wenn man den Renderer selbst neu baut (z. B.
   WebGL in einem WebView) – das ist Stufe 4 des untenstehenden Plans.

**Stufenplan (bewusst offen, nicht halb umgesetzt):**

| Stufe | Inhalt | Status |
|---|---|---|
| 1 | Lazy Loading, schlanker Startpfad, Messbarkeit, Regressionstests | **erledigt (dieser Auftrag)** |
| 2 | Weitere Importblöcke der Tool-Registry hinter Lazy-Importe legen | offen, messbar |
| 3 | Audio-Capture/STT als Rust-Sidecar, falls Latenz es verlangt | offen, nur mit Messung |
| 4 | UI-Renderer (Plasma) als WebGL/WebView2, dann ggf. Tauri-Shell | offen, Produktentscheidung |

Eine Rust-Abhängigkeit ohne messbaren Vorteil wurde bewusst **nicht**
eingeführt.

---

## 3. Was geändert wurde (und was nicht)

### 3.1 Änderungen

| Datei | Änderung | Wirkung |
|---|---|---|
| `jarvis/gui/main_window.py` | `SettingsDialog` erst beim Öffnen importieren; `KokoroTTS` nur bei `tts_engine == "kokoro"`, sonst lazy über `_ensure_kokoro()` | −1,4 s Import, −0,8 s Konstruktor |
| `jarvis/ai/lm_studio_client.py` | `httpx` als Lazy-Proxy; HTTP-Client erst beim ersten Request (`_ensure_client()`, threadsicher); `close()` null-sicher | −0,53 s Konstruktor |
| `jarvis/ai/local_server.py` | `import httpx` an die zwei Nutzungsstellen verschoben | Teil der 0,53 s |
| `jarvis/tools/registry.py` | `_lazy_func()`; `focus_mode.set_focus_mode` wird erst beim Tool-Aufruf importiert | entfernt `pycaw`/`comtypes` aus dem Start |
| `jarvis/gui/plasma/stage.py` | blockierende 200-ms-CPU-Messung im GUI-Aufbau entfernt, erster Wert per `QTimer.singleShot(250, …)` | −0,2 s Start, kein Ruckler |
| `jarvis/gui/plasma/core.py` | Kern zeichnet undurchsichtig (`WA_OpaquePaintEvent`) und malt den Bühnenhintergrund selbst; Leerlauf-FPS 10 (Fokus) / 2 (Hintergrund) statt 30; `changeEvent` übernimmt Fokuswechsel sofort | −60 % Leerlauf-CPU |
| `jarvis/main.py` | Einzelinstanz-Schutz über `QLockFile` in `data_dir()/jarvis.lock` | keine doppelten Mikrofon-/TTS-/Bridge-Belegungen |

**Neue Dateien:**

* `benchmarks/benchmark_startup.py` – reproduzierbarer Benchmark
* `tests/test_startup_laziness.py` – prüft in frischem Prozess, dass `httpx`,
  `pycaw`, `comtypes`, `settings_dialog`, `kokoro_tts` beim Start nicht
  geladen werden
* `tests/test_single_instance.py` – prüft Sperre, Umgehungen und Freigabe
* `tests/test_plasma_idle_throttle.py` – prüft FPS-Drosselung, undurchsichtiges
  Zeichnen und pixelgenauen Hintergrund
* `benchmarks/*.json` – alle Messreihen (Baseline, Zwischenstände, final)

### 3.2 Bewusst nicht geändert

* **Dynamic Bar**: keine Änderung an Funktion oder Design.
* Keine Datei gelöscht, verschoben oder umbenannt; keine Backups angefasst.
  `dist/Jarvis` blieb während der Optimierung unverändert und wurde erst
  danach auf ausdrückliche Freigabe neu gebaut (Abschnitt 11). Dieser erste
  Rebuild hat allerdings `dist\Jarvis\JarvisData` gelöscht; Ursache, Rettung
  aus dem Backup und der neue Schutz im Build-Skript stehen in Abschnitt 9.2.
* Keine Sicherheitsmechanismen deaktiviert.
* Keine Funktion entfernt: Wake Word, Mikrofon, TTS + Abbruch, Audio-Owner,
  CaptureManager, Single-Producer, Tool Control, Fenster-/Prozesssteuerung,
  Tastatur/Maus, KI, Gesprächskontext, Memory, Einstellungen/Profile, Spotify,
  Minecraft und alle Integrationen bleiben unverändert nutzbar.

---

## 4. Startzeit vorher/nachher

Median aus 3 Läufen (frische Prozesse), `benchmarks/baseline_2026-11-18.json`
vs. `benchmarks/final_startup.json`:

| Phase | Vorher | Nachher | Differenz |
|---|---:|---:|---:|
| `import PySide6` | 165,3 ms | 152,9 ms | −12 ms |
| `import jarvis.gui.main_window` | 1257,4 ms | **815,7 ms** | **−35 %** |
| `QApplication` | 10,3 ms | 10,1 ms | – |
| `MainWindow()` | 840,8 ms | **188,6 ms** | **−78 %** |
| `show()` | 16,9 ms | 18,5 ms | – |
| **Zeit bis Fenster sichtbar** | **2294,7 ms** | **1186,0 ms** | **−48 %** |
| Prozess gesamt (inkl. Interpreter) | 2893,1 ms | 1816,5 ms | −37 % |

Schwere Module, die beim Import noch geladen werden:

* vorher: `comtypes`, `pycaw`, `httpx`, `numpy`, `PIL`, `psutil`
* nachher: `numpy`, `PIL`, `psutil` (unvermeidbar: OCR, Bild-Tools, Systemwerte)

Realer Startpfad (echte Windows-Plattform, `MainWindow()` + `show()` ohne
Importzeit): Fenster sichtbar nach **634 ms**, 20 Threads.

---

## 5. RAM vorher/nachher

| Messgröße (Median) | Vorher | Nachher | Differenz |
|---|---:|---:|---:|
| Working Set (RSS) | 149,0 MB | **139,5 MB** | −9,5 MB (−6,4 %) |
| Private Bytes | 281,1 MB | **271,5 MB** | −9,6 MB (−3,4 %) |
| Commit | 281,1 MB | 271,5 MB | −9,6 MB |
| USS | 106,0 MB | ~101 MB | −5 MB |
| Threads (Start) | 19 | 19 | – |
| Threads (Leerlauf nach 5 s) | – | 17 | – |
| Handles | 561 | 559 | −2 |

Der Gewinn kommt aus den nicht mehr geladenen Modulen (`httpx`/`httpcore`/`h2`,
`pycaw`/`comtypes`, `kokoro-onnx`, Settings-Dialog) – nicht aus Kürzungen an
Funktionen. Die Modell-Warmups (Whisper/Piper) sind im Benchmark bewusst aus;
im echten Betrieb dominieren sie den Speicherbedarf (das war schon vorher so).

---

## 6. CPU im Leerlauf vorher/nachher

Gemessen mit `--idle-seconds 5` (echte Event-Loop-Zeit, CPU-Zeit des Prozesses
/ Wanduhr). Der Prozess läuft dabei allein; Hintergrundlast des Systems ist die
wesentliche Streuquelle.

| Szenario | Vorher | Nachher |
|---|---:|---:|
| Volles UI (Idle-Animation an), offscreen | 12,5 % | **5,0 – 8,4 %** (Median ~6 %) |
| Nur Kern ohne Idle-Animation | 0,4 % | 0,4 – 1,6 % |
| Attribution: nur Plasma-Kern | 15,2 % | – |
| Attribution: Kern-Timer gestoppt | 1,6 % | – |

Ursachenanalyse (gemessen, nicht vermutet):

* 62 Paints pro 5 s im Kern rissen **das ganze Fenster** mit: `MainWindow`,
  `JarvisStage`, `MindMap`, `ThoughtTrace`, Labels, Buttons. Grund:
  `WA_TranslucentBackground` am Kern. Nach dem Umbau auf undurchsichtiges
  Zeichnen (mit Bühnenhintergrund-Blitt) entfallen die Fenster-Repaints
  vollständig; die Ecken des Kern-Rechtecks sind pixelgleich zur Bühne
  (per Test abgesichert).
* Die Bildrate war fest 30 fps, obwohl sich im Leerlauf nur langsam etwas
  bewegt (0,5 Hz Atmen). Jetzt: **10 fps mit Fokus, 2 fps im Hintergrund,
  30 fps nur bei aktiven Zuständen** (Zuhören/Denken/Sprechen).

Realer Messwert auf der echten Plattform (Fenster sichtbar, fokussiert, echte
Event-Loop): **9,6 %** bei 10 fps, **2,7 %** mit gestoppter Animation. Die
Differenz zu offscreen ist der Bildschirm-Blitt des Compositors. Wird das
Fenster von anderen Fenstern verdeckt, überspringt Windows die Paint-Events
(gemessen ~0 %), die Animation kostet dann praktisch nichts.

Wer gar keine Animation will, kann sie in den Einstellungen abschalten
(`idle_animation`), dann steht der Timer (0 fps).

---

## 7. Funktionserhalt – was geprüft wurde

* **Start/Shutdown**: `MainWindow()` + `show()` auf der echten Plattform,
  sauberer Abbau über `os._exit` wie im Original-`closeEvent`.
* **Gefrorene EXE**: `dist\Jarvis\Jarvis.exe` startet, lädt Wake Word und
  Whisper, schreibt ein sauberes Log ohne Traceback (Details in Abschnitt 11).
* **Einzelinstanz**: zweite Instanz wird abgelehnt; `JARVIS_ALLOW_MULTI=1`
  und `--satellite` umgehen die Sperre bewusst; nach Prozessende ist die
  Sperre frei.
* **Einstellungen**: Dialog öffnet weiterhin; Engine-Wechsel auf Kokoro lädt
  die Stimme im Hintergrund nach (`_warmup_tts` → `_ensure_kokoro`), ohne den
  Start zu blockieren.
* **LLM-Pfade**: `test_llm_roundtrip.py` (alle Pfade) und
  `test_agent_integration.py` laufen mit dem lazy HTTP-Client.
* **Werkzeuge**: `focus_mode` wird beim Aufruf importiert; Registry-,
  Datei-, Musik-, Fenster-, Berechtigungs- und Parallel-Tests laufen.
* **UI**: `test_dynamic_bar.py` (inkl. Hauptfenster), `test_theme_render.py`,
  `test_plasma_ui.py` (bis auf den vorbestehenden Punkt, siehe 10),
  `test_quick_hud.py`, `test_tray_status.py`.

---

## 8. Tests

Es gibt **keine pytest-Sammlung**: die Tests sind eigenständige Skripte mit
Top-Level-`assert`s. `python -m pytest tests` bricht den Prozess ab
(`0xC0000409`, vorbestehend). Ausgeführt wurden sie einzeln, so wie vorgesehen:

```powershell
$env:QT_QPA_PLATFORM="offscreen"; $env:JARVIS_NO_CONFIG_WRITE="1"
venv\Scripts\python.exe tests\test_<name>.py
```

Ergebnis: **36 Testdateien, 33 ohne Fehler, 3 mit vorbestehenden Fehlern.**
Die Exit-Codes von `Start-Process` sind unter Windows unzuverlässig; bewertet
wurde deshalb über `Traceback`, `AssertionError` und `Fatal Python error` in
den `.err`-Dateien (36 `.err`, davon 3 mit Fehler).

Neue Tests:

| Test | prüft |
|---|---|
| `tests/test_startup_laziness.py` | `httpx`, `pycaw`, `comtypes`, `settings_dialog`, `kokoro_tts` werden beim Start nicht geladen; `_lazy_func` importiert erst beim Aufruf; HTTP-Client wird erst beim Request gebaut |
| `tests/test_single_instance.py` | Sperre blockiert zweite Instanz, Umgehungen greifen, Sperre wird nach Prozessende frei |
| `tests/test_plasma_idle_throttle.py` | FPS-Drosselung (0/100/500/≤50 ms), undurchsichtiges Zeichnen, Hintergrund pixelgleich |

Protokolle: `benchmarks/tests_final.json`,
`benchmarks/tests_final/*.out|*.err`, `benchmarks/tests_direct.json` (vor den
CPU-Änderungen).

---

## 9. Offene Probleme und Risiken

1. **EXE wurde gebaut und gestartet, aber nicht mit echter Hardware
   durchgeklickt.** `build_exe.bat` lief nach ausdrücklicher Freigabe durch
   (18.11.2026, 11:41, Exit 0, 5,4 min). Der Starttest der gefrorenen EXE
   erfolgte mit temporärem `JARVIS_ROOT`, `QT_QPA_PLATFORM=offscreen` und
   aktivem Standardpfad (Wake Word + Whisper-Warmup); nach 30 s wurde nur
   dieser selbst gestartete Prozess beendet. Details in Abschnitt 11.
   Mikrofon, TTS-Ausgabe, Tray und Spotify/Minecraft wurden in der EXE nicht
   interaktiv geprüft – dafür braucht es einen echten Desktop-Lauf.
2. **Datenverlust beim Rebuild (behoben).** PyInstaller entfernt beim COLLECT
   das komplette Verzeichnis `dist\Jarvis` – damit wurde am 18.11.2026 auch
   `dist\Jarvis\JarvisData` mit Config, Memory, Verlauf und dem lokalen
   `llama`-Ordner gelöscht. Die EXE startete danach mit Defaults (leeres
   Modell, Base-URL ohne `/openai`), wodurch die API-Verbindung scheiterte.
   Wiederhergestellt wurde die Config aus
   `dist\JarvisData_backup_20261106_195739`, kombiniert mit dem aktuellen
   (gegen Gemini getesteten) API-Key; die vorherige Datei liegt als
   `config.json.before_restore_20261118_121131` daneben. `build_exe.bat`
   verschiebt `dist\Jarvis\JarvisData` jetzt vor dem Build nach
   `dist\_JarvisData_buildbackup` und holt es danach zurück – auch wenn der
   Build fehlschlägt. Memory und Chat-Verlauf von vor dem 06.11. liegen nur
   noch in diesem Backup; ein Zusammenführen mit den heutigen Daten ist
   bewusst nicht automatisch passiert.
3. **Leerlauf-CPU bleibt animationsgebunden** (~6 % offscreen, ~9,6 % real mit
   Fokus, 10 fps). Eine weitere Halbierung ginge nur über weniger fps oder
   einen anderen Renderer (Stufe 4 des Plans). Die Animation ist abschaltbar.
4. **Der Einzelinstanz-Schutz ist nur über `QLockFile` getestet**, nicht über
   zwei echte GUI-Starts (der Dialog blockiert headless). Die Semantik ist
   identisch.
5. **`_paint_backdrop` kennt die Bühne**: es liest `JarvisStage._bg`. Das ist
   bewusst (dokumentiert im Code) – ändert jemand den Bühnenhintergrund, muss
   der Blitt mitgezogen werden. Der Test erkennt das sofort.
6. **Kein Git-Repository**: alle Änderungen sind uncommitted. Vor weiteren
   Arbeiten empfiehlt sich eine Sicherung des Ordners (die vorhandenen
   `job*_backups` wurden nicht angefasst).
7. **Zwei Instanzen auf demselben Datenverzeichnis** sind jetzt gesperrt.
   Bewusst parallele Läufe brauchen `JARVIS_ALLOW_MULTI=1`.

---

## 10. Vorbestehende Testfehler (nicht durch diese Änderungen verursacht)

| Test | Fehler | Ursache |
|---|---|---|
| `tests/test_plasma_ui.py` | `AssertionError: Denkprozess startet verborgen` (Zeile 121) | Der `ThoughtTrace` ist beim Start `isVisible()`, obwohl der Test das Gegenteil erwartet. Reproduziert **auch mit deaktivierter neuer Statistik-Messung** und vor den CPU-Änderungen. Produkt-/Test-Diskrepanz, kein Performance-Bezug. |
| `tests/test_wake_word.py` | `AssertionError` Zeile 77 (`ack_sound_path`) | `sounds/ja_sir.mp3` fehlt in dieser Kopie. Umgebungsdaten, kein Codefehler (der Test meldet das selbst). |
| `tests/test_tray_status.py` | `Fatal Python error: _enter_buffered_busy … at interpreter shutdown` | Daemon-Threads (Web-Bridge) schreiben beim Prozessende noch auf stderr. Der Test selbst endet mit „OK“. Vorbestehend. |

---

## 11. Build- und Startbefehle

Alles aus dem Projektordner `D:\ki\opencode projekts\jarvis-app\jarvis-app`.

**Starten (Quelle, fensterlos):**

```bat
run_jarvis.bat
```

**Starten mit Konsole (Fehlersuche):**

```bat
run_jarvis.bat debug
```

**Starten direkt:**

```bat
venv\Scripts\python.exe main.py
```

**Sonderfälle:**

| Zweck | Befehl / Variable |
|---|---|
| Satelliten-Modus | `venv\Scripts\python.exe main.py --satellite` |
| Bewusst mehrere Instanzen | `set JARVIS_ALLOW_MULTI=1` |
| Keine Konfiguration schreiben (Tests) | `set JARVIS_NO_CONFIG_WRITE=1` |
| Anderes Datenverzeichnis | `set JARVIS_ROOT=D:\pfad` |

**EXE bauen** (ausgeführt am 18.11.2026, siehe 9.1):

```bat
build_exe.bat
```

Ergebnis: `dist\Jarvis\Jarvis.exe` (29,6 MB, 18.11.2026 11:41, Exit 0).
Das Skript beendet vorher laufende `Jarvis.exe` (diesmal lief keine), lädt die
openWakeWord-Modelle nach und ruft `pyinstaller --noconfirm Jarvis.spec` auf.
Build-Protokoll: `benchmarks/build_exe_2026-11-18.log`.

**EXE-Starttest** (gefrorene App, temporäres Datenverzeichnis):

```powershell
$root = "$env:TEMP\jarvis_exe_smoke"
$env:JARVIS_ROOT = $root
$env:JARVIS_NO_CONFIG_WRITE = "1"
$env:QT_QPA_PLATFORM = "offscreen"
Start-Process dist\Jarvis\Jarvis.exe
```

Beobachtet (aus `$root\logs\jarvis.log`): „Jarvis gestartet“, CUDA-Bibliotheken
registriert, „Sprachsteuerung im Hotword-Standby (openWakeWord)“, „Whisper
vorgeladen (small/cuda)“. Kein Traceback, kein `ModuleNotFoundError`, kein
`ImportError`. Der Prozess lief 30 s (40 Threads, 698 MB Working Set – inkl.
Whisper/CUDA) und wurde danach gezielt beendet. Damit ist die EXE
**startbar**; ein interaktiver Test von Mikrofon, TTS-Ausgabe, Tray und
Integrationen auf dem echten Desktop steht noch aus.

Build-Warnungen (alle vorbestehend, keine davon bricht den Start):
`soundfile` (nirgends im Code importiert), `pycparser.lextab/yacctab`,
`tzdata`, `scipy.special._cdflib`, `piper.train…` (braucht `torch`, nur fürs
Training).

**Benchmark:**

```powershell
venv\Scripts\python.exe benchmarks\benchmark_startup.py --runs 3 --json benchmarks\final_startup.json
venv\Scripts\python.exe benchmarks\benchmark_startup.py --runs 3 --idle-seconds 5 --json benchmarks\final_idle.json
venv\Scripts\python.exe benchmarks\benchmark_startup.py --runs 3 --idle-seconds 5 --full-ui --json benchmarks\final_full_ui.json
```

Zusätzliche Schalter: `--full-ui` (Dynamic Bar, HUD, Leerlauf-Animation
anlassen), `JARVIS_BENCH_NO_IDLE_ANIM=1`, `JARVIS_BENCH_NO_DYNAMIC_BAR=1`
(Attribution), `JARVIS_BENCH_ACTIVATE=1` (Fenster aktivieren).

**Tests:**

```powershell
$env:QT_QPA_PLATFORM="offscreen"; $env:JARVIS_NO_CONFIG_WRITE="1"
venv\Scripts\python.exe tests\test_startup_laziness.py
venv\Scripts\python.exe tests\test_plasma_idle_throttle.py
venv\Scripts\python.exe tests\test_single_instance.py
venv\Scripts\python.exe tests\test_dynamic_bar.py
# ... usw.; pytest-Sammlung funktioniert in diesem Projekt nicht (vorbestehend)
```

---

## 12. Zusammenfassung in einem Satz

Der Start ist **48 % schneller** (2,29 s → 1,19 s bis zum sichtbaren Fenster),
der Konstruktor des Hauptfensters **78 % schneller** (841 ms → 189 ms), der
Speicherbedarf **6 % niedriger** und die Leerlauf-CPU der vollen Oberfläche
**etwa halbiert** (12,5 % → ~6 %, Hintergrundfenster praktisch 0 %) – ohne
eine einzige Funktion zu entfernen, ohne Eingriff in die Dynamic Bar und ohne
eine unbegründete Rust-Abhängigkeit. Die EXE ist neu gebaut und startet
(`dist\Jarvis\Jarvis.exe`, 18.11.2026 11:41).
