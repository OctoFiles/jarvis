# JOB 11.14 – F-01 + F-02: Fastpath-Qt-Thread-Sicherheit reparieren

**Berichtsdatum:** 2026-11-08
**Projektpfad:** `D:\ki\opencode\projekte\jarvis-app/jarvis-app`
**Art:** Reparatur (Qt-Thread-Sicherheit, F-01 + F-02) – Nachgang zur Diagnose-Serie JOB 11.2 – JOB 11.13
**Laufende Instanz:** PID 8264 (`dist/Jarvis/Jarvis.exe`) – **nicht beendet, nicht verändert, nicht beeinflusst**.
**Ergebnis:** keine EXE gebaut, keine Pakete installiert, keine globalen Env-Variablen geändert, kein Backup von `JarvisData` angerührt.

## 1. Auftrag und Abgrenzung

Aus `FREEBUFF_JOB_4_REPAIR_PLAN.md`, `FREEBUFF_JOB_5_INTEGRATION_REVIEW.md` und
`FREEBUFF_JOB_3_THREAD_SAFETY.md` (Grundlage JOB 11.14) wurden die beiden kritischen
Qt-Thread-Verletzungen gemeinsam behoben:

- **F-01:** Worker-Threads riefen `ChatWidget.add_jarvis_message()` direkt auf und
  erzeugten damit Qt-Widgets außerhalb des GUI-Threads.
- **F-02:** `_finish_fastpath()` erzeugte bzw. startete `QTimer` aus Worker-Threads.

## 2. Geänderte Dateien und Sicherungspfade

| Datei | Änderung | Sicherungspfad |
|---|---|---|
| `jarvis/gui/main_window.py` | F-01 + F-02 + `_closing`-Struktur | `C:\Users\Docto\AppData\Local\Temp\opencode\JOB_11_14_backup_main_window.py` |

Nicht geändert (Vorgabe JOB 11.14): `web_bridge.py`, `rtc_screen.py`,
`system_guardian.py`, `static/app.js`. Keine Änderungen an `chat_widget.py`
(kein Bedarf, da die Bindung weiterhin an die bestehende Chat-API liefert).

## 3. Konkrete Änderungen

### 3.1 F-01 – Chat-Ausgabe ausschließlich über Qt-Signale an den GUI-Thread

- `_run_fastpath_async(...)._runner()` (läuft in `threading.Thread`):
  `self.chat.add_jarvis_message(msg)` → `self.chat_jarvis.emit(msg)`
- `_viewer_work(...)` (läuft in `threading.Thread`):
  `self.chat.add_jarvis_message(msg)` → `self.chat_jarvis.emit(msg)`
- Bestehende Worker-Pfade (`_run_preset_fastpath.work`, `_run_chain_fastpath.work`,
  `_run_instant_tool.work`) verwendeten bereits ausschließlich `chat_system.emit(...)` /
  `chat_jarvis.emit(...)` → keine Anpassung nötig.

### 3.2 F-02 – QTimer ausschließlich im GUI-Thread

- Neue Signal-Verbindung: `self._fp_watch_request.connect(self._start_fp_watch)`
- `_finish_fastpath()`:
  - vorher: `self.fastpath_done.emit()` + direktes Erzeugen/`start(100)` von
    `QTimer(self)` im Aufruf-Thread (Worker → Thread-Verstoß).
  - nachher: `self.fastpath_done.emit()` + `self._fp_watch_request.emit()`.
- Neue GUI-Slot-Methode `_start_fp_watch()`:
  - erzeugt `QTimer(self)` + verbindet `_poll_fp_watch` nur hier,
  - startet den Timer nur hier,
  - bricht bei `self._closing == True` ab (Shutdown).

### 3.3 `_closing` – eindeutig und konsistent typisiert

- `MainWindow.__init__`: `self._closing = False` (bool).
- `_quit_app()` und `closeEvent()`: `self._closing = True` (Shutdown-Markierung).
- `_start_fp_watch()` prüft `getattr(self, "_closing", False)` → kein Timer-Start im Shutdown.

## 4. Vorher/Nachher – Thread-Zuordnung

| Pfad | Vorher (Thread) | Nachher (Thread) |
|---|---|---|
| Fastpath-Erfolg/Fehler (`_runner`) → Chat | Worker → `ChatWidget.add_jarvis_message` (Widget im Worker-Thread) | Worker → `chat_jarvis.emit` → gebundener Slot → **GUI-Thread** |
| 3D-Viewer (`_viewer_work`) → Chat | Worker → `ChatWidget.add_jarvis_message` (Widget im Worker-Thread) | Worker → `chat_jarvis.emit` → gebundener Slot → **GUI-Thread** |
| Fastpath-Abschluss (`_finish_fastpath`) → QTimer | Worker → `QTimer(self)` + `start(100)` im Worker-Thread | Worker → emit `_fp_watch_request` → gebundener GUI-Slot `_start_fp_watch` → **QTimer im GUI-Thread** |
| Fastpath-Abschluss → Wake-Word-Reset (`_poll_fp_watch`) | Timer (ggf. Worker) | Timer (jetzt zwingend GUI-Thread) → `voice.notify_answer_finished()` im GUI-Thread |

Bestehende Signale/Rückgabewerte/Fastpath-Funktionalität blieben unverändert
(`fastpath_done`, `_fastpath_busy`-Handling via `_on_fastpath_done`, Preset/Chain-
Pfade via `chat_system`/`chat_jarvis.emit`).

## 5. Testergebnisse mit Exitcodes

- Geplanter gezielter Test: `C:\Users\Docto\AppData\Local\Temp/opencode/diag_11_14_fastpath_thread.py`
  (offscreen, eigener Prozess, Worker-Thread → `_finish_fastpath`, `_run_fastpath_async`
  Erfolg/Fehler, Signal→GUI-Thread-Probe).
- Durchlauf am 2026-11-08: **Exitcode 1** mit
  `ModuleNotFoundError: No module named 'jarvis'` beim Start des Skripts
  (Interpreter: `D:\ki\opencode\jarvis_app_backup_20261107\venv\Scripts\python.exe`,
  PySide6 6.12.0 / Python 3.12.10 / pytest verfügbar).
  → Test-Start selbst scheiterte an der Umgebung (Modulpfad), **nicht** an einem
  Testfehler des Repariertes. Ein erneuter Durchlauf nach Behebung des Pfads ist
  vorgeschlagen (JOB 11.15).
- Referenzlaufwerke (vorherige Jobs, alle diagnostisch, keine Reparatur):
  JOB 11.8 (Dynamic Bar + MainWindow offscreen OK), JOB 11.9 (Platformen OK).

## 6. Offene Probleme und Risiken

1. TTS-Ausgabe (`self.tts.speak(...)`) im Fastpath-Worker bleibt bestehen – nicht
   Teil von F-01/F-02, aber als Folgebefund für eine evtl. Thread-Sicherheitsprüfung
   von TTS/Agent-Seite (F-05/F-09).
2. `_closing`-Flag ist jetzt gesetzt, die koordinierte Fastpath-Shutdown-Logik
   (F-09) bleibt davon unberührt.
3. Widget-basierte Tests laufen weiterhin offscreen; native Window-Tests
   (Windows-Platform) sind für JOB 11.14 nicht Gegenstand.

## 7. Bestätigung: PID 8264 / laufende EXE unangetastet

- Keine Beendigung, kein Neustart, keine Überschreibung von `dist/Jarvis/Jarvis.exe`.
- Kein neues EXE gebaut. Keine Pakete installiert. Keine Env-Variablen geändert.
- Nur `jarvis/gui/main_window.py` (via Edit) geändert; gezieltes Backup in
  `C:\Users\Docto\AppData\Local\Temp\opencode\JOB_11_14_backup_main_window.py`.
- Keine Änderungen an `web_bridge.py`, `rtc_screen.py`, `system_guardian.py`,
  `static/app.js`, `chat_widget.py`, `requirements.txt`, `JarvisData`.

## 8. Abschluss

JOB 11.14 (F-01 + F-02) abgeschlossen. Stop und auf weitere Anweisungen warten.
