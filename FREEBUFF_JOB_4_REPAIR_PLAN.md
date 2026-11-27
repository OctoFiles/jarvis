# FREEBUFF – JOB 4: Reparaturvorbereitung und technische Lösungsanalyse

**Projektpfad:** `D:\ki\opencode projekts\jarvis-app\jarvis-app`
**Berichtsdatum:** 2026-11-07
**Grundlage:** `FREEBUFF_JOB_3_THREAD_SAFETY.md`, F-01 bis F-09
**Art:** technische Planung, keine Implementierung
**Status:** Es wurden keine Produktivdateien geändert, keine Pakete installiert, keine EXE gebaut und keine Tests ausgeführt. PID 8264 wurde nicht beendet, nicht beeinflusst und nicht untersucht. Kamera, Mikrofon und Audio wurden nicht verwendet.

## 0. Kurzfassung

Der Plan behandelt neun Befunde in vier technischen Clustern:

1. **Qt-Grenze (F-01/F-02):** Alle GUI-Arbeit der Fastpath-Worker wird über ein explizites Ergebnis-Signal und einen GUI-Slot ausgeführt. Der `QTimer` wird nur noch im GUI-Thread erzeugt und gestartet.
2. **Capture (F-03):** Ein einzelner Capture-Broker besitzt DXCAM. RTC, REST und mehrere WebSocket-Clients konsumieren nur noch Kopien des neuesten Frames; kein Flask-/RTC-Thread ruft DXCAM direkt auf.
3. **Native Bibliotheken (F-04/F-05):** SAPI/COM erhält einen festen Besitzerthread; Whisper erhält eine durchgängige Inferenz-Serialisierung, langfristig eine STT-Queue mit Priorität für Barge-In.
4. **Shutdown (F-06 bis F-09):** Guardian, WebBridge und TTS werden über explizite Lifecycle-APIs beendet; ein Shutdown-Coordinator verlagert alle blockierenden Waits aus dem GUI-Thread und ersetzt `os._exit(0)` durch einen geordneten Abschluss.

**Wichtigste Empfehlung:** F-01/F-02 zuerst umsetzen. Sie sind lokal begrenzt, im Code eindeutig und ohne Hardware testbar. F-03, F-06 und F-07 liegen in OpenCodes aktuellem JOB 11.12 (Web Bridge / RTC / Guardian) und dürfen nicht parallel editiert werden. Für diese Bereiche ist der Plan eine Übergabevorlage, keine Aufforderung, OpenCodes Arbeit zu überschreiben.

## 1. Auftrag, Vorgehen und Abgrenzung

Der Plan beantwortet für jeden Befund F-01 bis F-09:

- welche Dateien und Methoden betroffen sind,
- welche technische Lösung empfohlen wird,
- welcher Beispielcode bzw. Pseudocode den Ablauf zeigt,
- welche Nebenwirkungen und Risiken entstehen,
- welche Abhängigkeiten zu anderen Reparaturen bestehen,
- welche Änderungen gemeinsam getestet werden müssen.

Die Zeilennummern wurden am 2026-11-07 gegen den aktuellen Quellcode geprüft. Sie können sich durch OpenCodes parallele Arbeit jederzeit verschieben; vor einem Patch sind die Methoden erneut zu lokalisieren.

**Nicht Teil dieses Auftrags:** Produktivcode ändern, Tests starten, Hardware ansprechen, Prozesse beenden, EXE bauen, Pakete installieren, OpenCode-Dateien überschreiben.

## 2. Schutzregeln für die parallele OpenCode-Arbeit

OpenCode bearbeitet JOB 11.12 (Web Bridge / RTC / Guardian). Daraus folgen für die spätere Umsetzung:

- **F-03 (Capture), F-06 (Guardian) und F-07 (WebBridge)** betreffen voraussichtlich Dateien, die OpenCode gerade ändert: `rtc_screen.py`, `web_bridge.py`, `system_guardian.py`. Diese Reparaturen erst nach einem klaren Handoff oder Branch-Freeze beginnen.
- **F-01/F-02** liegen in den Fastpath-Methoden von `main_window.py`. Sie sind fachlich getrennt, können aber mit OpenCodes Änderungen an `main_window.py` kollidieren; vor dem Patch den aktuellen Stand übernehmen.
- **F-04/F-05** liegen überwiegend in `tts/engine.py` und `voice/stt.py`. F-05 berührt mit `web_bridge._voice_in_thread()` nur einen Aufrufpunkt in OpenCodes Bereich; dort keine Methode umbauen, sondern die öffentliche `Transcriber`-API stabil halten.
- **F-08/F-09** berühren `main_window.py`, `tts/engine.py` und den gemeinsamen Shutdown. Sie sind erst sinnvoll, wenn F-06/F-07 ihre Stop-APIs bereitstellen.
- Keine großflächigen Umbenennungen, Formatierungen oder „Aufräumarbeiten“ in OpenCodes Dateien. Änderungen müssen methodenbezogen und reviewbar bleiben.
- Der Plan beschreibt **Soll-Schnittstellen**. Wenn OpenCode bereits eine äquivalente Schnittstelle eingeführt hat, wird dieser Plan daran angepasst, statt sie zu duplizieren.

## 3. Priorisierte Reparaturreihenfolge

### Stufe 0 – Vorbereitung und Abstimmung

1. Aktuellen Stand von `main_window.py`, `rtc_screen.py`, `web_bridge.py`, `system_guardian.py`, `tts/engine.py`, `voice/stt.py` sichern bzw. den OpenCode-Handoff abwarten.
2. Für F-03/F-06/F-07 die von OpenCode geänderten Methoden und Signaturen übernehmen; keine Parallel-Edits.
3. Teststrategie mit Fakes festlegen; keine echte Kamera, kein Mikrofon, kein Audio und kein Zugriff auf PID 8264.

### Stufe 1 – Qt-Grenze (F-01/F-02)

4. **F-01:** Direkte `ChatWidget`-Aufrufe aus `_run_fastpath_async()` und `_viewer_work()` durch ein Ergebnis-Signal ersetzen.
5. **F-02:** `QTimer` in den GUI-Thread verlagern; `_finish_fastpath()` sendet nur noch `fastpath_done`.
6. Diese beiden Änderungen gehören in einen Patch und werden gemeinsam getestet.

### Stufe 2 – Native Bibliotheken (F-05, danach F-04)

7. **F-05:** Zuerst die minimale, sichere Inferenz-Sperre um den gesamten Whisper-Aufruf und den Modell-Reset legen. Das beseitigt den akuten Race ohne API-Umbau.
8. **F-04:** SAPI/COM in einen festen Besitzerthread verlagern. F-04 ist Voraussetzung für einen belastbaren TTS-Shutdown (F-08).
9. Optional danach: STT-Queue mit Barge-In-Priorität und TTS-Prozessisolation, falls die Latenz- bzw. Hang-Analyse es rechtfertigt.

### Stufe 3 – Capture (F-03)

10. Capture-Broker mit einem DXCAM-Besitzerthread einführen.
11. `ScreenVideoTrack`, `/api/screen`, `/ws/screen` und `warm_capture()` auf den Broker umstellen.
12. Diese Stufe erst nach OpenCodes RTC-/WebBridge-Handoff beginnen, weil sie die von OpenCode bearbeiteten Produzentenpfade ersetzt.

### Stufe 4 – Einzelne Lifecycle-APIs (F-06/F-07/F-08)

13. **F-06:** Guardian-Referenz bis `finished` halten; Stop asynchronisieren; keinen laufenden QThread freigeben.
14. **F-07:** WebBridge mit echtem Server-Handle, Stop-Event, Peer-/Client-Registry und Join ausstatten.
15. **F-08:** TTS-Worker und aktuellen Job joinen; `shutdown()` blockiert nur im Shutdown-Worker, nie im GUI-Thread.

### Stufe 5 – Shutdown-Coordinator (F-09)

16. Einen Coordinator einführen, der Voice, WebBridge, Satellite, Guardian, TTS, Capture, Viewer und lokalen Server in definierter Reihenfolge stoppt.
17. `closeEvent` und `_quit_app` nur noch den Coordinator starten; keine blockierenden Waits und kein `os._exit(0)` mehr im GUI-Thread.
18. Erst nach F-06/F-07/F-08 und F-03 umsetzen, weil der Coordinator deren Stop-APIs aufruft.

### Stufe 6 – Integrierte Abnahme

19. Alle F-01-bis-F-09-Pfade mit Fakes und ohne Hardware testen.
20. Erneut prüfen: keine GUI-Zugriffe aus Workern, keine laufenden QThreads/Nicht-Daemon-Threads, keine offenen Ports, keine hängenden Flask-/RTC-Threads, keine COM-/CUDA-Überlappung.

## 4. Betroffene Dateien und Methoden im aktuellen Stand

| Befund | Datei | Aktuelle Methode/Zeilen | Änderungsschwerpunkt |
|---|---|---|---|
| F-01 | `jarvis/gui/main_window.py` | `_run_fastpath_async` 2301-2323, `_viewer_work` 2325-2363 | Direkte `ChatWidget`-Aufrufe 2315/2347 |
| F-01 | `jarvis/gui/chat_widget.py` | `add_jarvis_message` 207-213, `_add_bubble` 419-448 | Nachweis der Widget-Erzeugung |
| F-02 | `jarvis/gui/main_window.py` | `_finish_fastpath` 2365-2381, `_on_fastpath_done` 2297-2299, Timerfeld 230 | `QTimer` 2377/2381; Worker-Aufrufe 2238/2262/2294/2321/2363 |
| F-03 | `jarvis/bridge/rtc_screen.py` | `FastCapture` 64-229, `_grab_rgb_full` 232-241, `fast_snapshot_rgb` 275-318, `warm_capture` 320-333, `ScreenVideoTrack` 338-453 | DXCAM-Singleton, Producer, Frame-Kopie |
| F-03 | `jarvis/bridge/web_bridge.py` | `_capture_screen_jpeg` 405-420, `/api/screen` 938-943, `/ws/screen` 1410-1434, `_warm_capture_thread` 869-873 | REST- und WebSocket-Zugriffe |
| F-04 | `jarvis/tts/engine.py` | `_sapi_engine`/`_sapi_lock` 54-55, `_worker` 56, `shutdown` 171-173, `_run` 176-219, `_synthesize_sapi` 355-371 | COM-Affinität und Job-Threads |
| F-05 | `jarvis/voice/stt.py` | `_lock` 325, `ensure_loaded` 331-416, `transcribe` 417-427, `transcribe_file` 429-448, `_transcribe_source` 485-505, `_run_transcribe` 507-561 | Inferenz und Modell-Reset |
| F-05 | `jarvis/voice/controller.py` | `_quick_transcribe` 603-615, `_transcribe` 831-842 | Voice-Zugriff auf denselben Transcriber |
| F-05 | `jarvis/bridge/web_bridge.py` | `_voice_in_thread` 1663-1684 | Web-Zugriff auf denselben Transcriber |
| F-06 | `jarvis/tools/system_guardian.py` | `SystemGuardian` 94-201, `_guardian` 221, `_stop_guardian_thread` 224-239, `start_guardian` 242-259, `stop_guardian` 262-268 | QThread-Referenz und Timeout |
| F-07 | `jarvis/bridge/web_bridge.py` | `start` 222-264, `shutdown` 266-276, `_run` 620-640, `_safe_run_app` 389-400, `Sock` 1321, RTC-Peers 1342-1408 | Server-, RTC- und Client-Lifecycle |
| F-08 | `jarvis/tts/engine.py` | `stop` 156-169, `shutdown` 171-173, `_run` 176-219 | Join und `os._exit` |
| F-09 | `jarvis/gui/main_window.py` | `closeEvent` 2924-2978, `_quit_app` 661-716 | Blockierende Waits, `os._exit` 716/2978 |
| F-09 | `jarvis/tools/system_guardian.py` | `_stop_guardian_thread` 224-239 | `wait(6000)` |
| F-09 | `jarvis/ai/local_server.py` | `stop` 396-410 | `process.wait(timeout=10)` |

## 5. F-01 – GUI-Zugriffe aus Fastpath-Workern beseitigen

### 5.1 Ursache im aktuellen Code

`_run_fastpath_async()` startet einen Python-Thread (`main_window.py:2323`). In `_runner()` wird das Ergebnis direkt verarbeitet:

```python
self.chat.add_jarvis_message(msg)   # 2315
...
self._finish_fastpath()             # 2321
```

`_viewer_work()` läuft ebenfalls als Thread und ruft direkt `self.chat.add_jarvis_message(msg)` auf (`main_window.py:2347`). `ChatWidget.add_jarvis_message()` erzeugt über `_add_bubble()` echte Qt-Widgets (`chat_widget.py:424-466`). Ein direkter Python-Aufruf aus einem Worker ist **keine** Qt-Queued-Connection; der Kommentar in `main_window.py:2313-2314` ist sachlich falsch.

### 5.2 Empfohlene Lösung: ein Ergebnis-Signal, ein GUI-Slot

Statt die vorhandenen Signale (`chat_jarvis`, `fastpath_done`) getrennt zu verwenden, wird ein Ergebnis-Signal eingeführt, das Nachricht und Sprachtext gemeinsam in den GUI-Thread bringt:

```python
# main_window.py, bei den übrigen Signalen (aktuell 123-129)
fastpath_result = Signal(str, str)   # message, speak_text
fastpath_done = Signal()             # bleibt bestehen
```

Der Worker sendet nur noch Signale:

```python
def _runner() -> None:
    try:
        ok, msg, speak = work()
    except Exception as exc:
        ok, msg, speak = False, f"Fehler: {exc}", "Das hat nicht geklappt."
    self.fastpath_result.emit(str(msg), str(speak or ""))
    self._finish_fastpath()
```

`_viewer_work()` wird analog umgestellt:

```python
def _viewer_work(self, action: str, arg: str) -> None:
    # ... unveränderte Arbeit, kein Qt-Zugriff ...
    self.fastpath_result.emit(str(msg), str(speak_txt or ""))
    self._finish_fastpath()
```

Der einzige GUI-Slot macht die eigentliche UI-Arbeit:

```python
def _on_fastpath_result(self, msg: str, speak_text: str) -> None:
    """Läuft ausschließlich im GUI-Thread (QueuedConnection)."""
    self.chat.add_jarvis_message(msg)
    if speak_text:
        try:
            self.tts.speak(speak_text)
        except Exception:
            log.exception("Fastpath-Sprachausgabe fehlgeschlagen")
```

Verbindung in `_connect_signals()`:

```python
self.fastpath_result.connect(
    self._on_fastpath_result, Qt.QueuedConnection
)
self.fastpath_done.connect(
    self._on_fastpath_done, Qt.QueuedConnection
)
```

`Qt.QueuedConnection` ist hier bewusst explizit: Der Emitter kann ein Python-Thread sein; der Slot darf niemals direkt in diesem Thread laufen. Bei einem GUI-Emit wird die Ausführung lediglich in die nächste Event-Loop-Runde verschoben, was unkritisch ist.

### 5.3 Warum ein gemeinsames Ergebnis-Signal?

- Nachricht und Sprachtext gehören zusammen. Zwei getrennte Signale (`chat_jarvis` und ein neues `fastpath_speak`) könnten zwar ebenfalls funktionieren, aber die Reihenfolge wäre weniger offensichtlich.
- `fastpath_result` wird vor `fastpath_done` emittiert. Bei gleichem Empfänger und gleicher Verbindungsart werden die Queued-Events in Emissionsreihenfolge verarbeitet; die Chat-Bubble ist damit vor dem Timerstart eingereiht.
- Für die übrigen Worker-Pfade (`_run_preset_fastpath`, `_run_instant_tool`, `_run_chain_fastpath`) bleiben `chat_system`/`chat_jarvis` bestehen. Sie sind bereits korrekt als Qt-Signale verdrahtet; dort ist keine Änderung nötig, außer `_finish_fastpath()` auf die reine Signalversion umzustellen.
- `tts.speak()` wird jetzt ebenfalls im GUI-Thread aufgerufen. Der TTS-Interna-Queue ist thread-sicher, aber der GUI-Slot vermeidet zusätzlich jede Unsicherheit über QObject-Affinität und Error-Signal-Emissionspfade.

### 5.4 Alternative, falls kein neues Signal gewünscht ist

Minimalvariante: In den Workern `self.chat_jarvis.emit(msg)` verwenden und für Sprache ein separates `fastpath_speak = Signal(str)` einführen. Das ist funktional gleichwertig, aber zwei Signale müssen in der richtigen Reihenfolge bleiben. Die gemeinsame Ergebnis-Signal-Variante ist vorzuziehen.

### 5.5 Nebenwirkungen und Risiken

- **Doppelte Ausgabe:** Werden die alten direkten Aufrufe nicht entfernt, erscheint jede Nachricht zweimal. Die vier Stellen (`2315`, `2347` und die zugehörigen `_finish`-Pfade) müssen vollständig ersetzt werden.
- **Verzögerung:** Die Chat-Bubble erscheint einen Event-Loop-Tick später. Das ist für den Fastpath unkritisch.
- **Fenster bereits geschlossen:** Ein später eintreffendes Queued-Event wird von Qt verworfen. `_on_fastpath_result` sollte zusätzlich ein `_closing`-Flag prüfen und dann früh zurückkehren.
- **TTS-Fehler:** `tts.speak()` kann `False` liefern oder ein `error_occurred`-Signal senden; der GUI-Slot sollte keine Exception in den Event-Loop propagieren.
- **Signalordnung:** Wenn künftig mehrere Empfänger an `fastpath_result` gehängt werden, darf keiner die Nachricht vor dem Chat-Slot konsumieren und verändern. Das Signal sollte als unveränderliches `(str, str)`-Paar behandelt werden.

### 5.6 Testfokus (später, ohne Hardware)

- Fake-`work()` in einem Python-Thread; `_on_fastpath_result` muss im GUI-Thread laufen (`QThread.currentThread() is QApplication.instance().thread()`).
- 1.000 Fastpath-Iterationen mit leerem/gefülltem `speak_text`; keine Qt-Warnung, keine doppelten Bubbles.
- Fenster während eines laufenden Fake-Fastpaths schließen; kein `RuntimeError` aus einem zerstörten Widget.
- Kein Test in Job 4 ausgeführt.

---

## 6. F-02 – QTimer ausschließlich im GUI-Thread erzeugen und starten

### 6.1 Ursache im aktuellen Code

`_finish_fastpath()` wird aus mehreren Workern aufgerufen:

- `main_window.py:2238` – `finally` in `_run_preset_fastpath().work`
- `main_window.py:2262` – `finally` in `_run_instant_tool().work`
- `main_window.py:2294` – `finally` in `_run_chain_fastpath().work`
- `main_window.py:2321` – `_run_fastpath_async()._runner`
- `main_window.py:2363` – `_viewer_work()`

Dort steht aktuell:

```python
self.fastpath_done.emit()
if getattr(self, "_fp_watch_timer", None) is None:
    self._fp_watch_timer = QTimer(self)       # 2377
    self._fp_watch_timer.timeout.connect(self._poll_fp_watch)
self._fp_watch_deadline = time.time() + 27.0
self._fp_watch_waited = 0.0
self._fp_watch_timer.start(100)               # 2381
```

Damit kann der Timer im Worker erzeugt und gestartet werden. Das ist ein Cross-Thread-Zugriff auf ein GUI-affines QObject; außerdem hat der Worker keinen Qt-Event-Loop, in dem der Timer feuern könnte.

### 6.2 Empfohlene Lösung

**Timer einmalig im GUI-Thread anlegen.** Das Feld existiert bereits (`main_window.py:230`), wird aber erst bei Bedarf gefüllt. Stattdessen in `__init__` nach der GUI-Erzeugung:

```python
self._fp_watch_timer = QTimer(self)
self._fp_watch_timer.setInterval(100)
self._fp_watch_timer.timeout.connect(self._poll_fp_watch)
self._fp_watch_deadline = 0.0
self._fp_watch_waited = 0.0
```

`_finish_fastpath()` wird zur reinen Thread-Grenze:

```python
def _finish_fastpath(self) -> None:
    """Nur Signal - darf aus jedem Thread kommen."""
    self.fastpath_done.emit()
```

Der GUI-Slot startet den Timer:

```python
def _on_fastpath_done(self) -> None:
    self._fastpath_busy = False
    self.send_button.setEnabled(not self.agent.is_busy)
    if getattr(self, "_closing", False):
        return
    self._fp_watch_deadline = time.time() + 27.0
    self._fp_watch_waited = 0.0
    self._fp_watch_timer.start()
```

Damit ist die Erzeugung des Timers einmalig im GUI-Thread; `start()` läuft ausschließlich im GUI-Slot. `fastpath_done` ist bereits als Signal deklariert (`main_window.py:129`) und wird in `_connect_signals` verbunden. Die Verbindung sollte explizit `Qt.QueuedConnection` sein, damit auch ein direkter GUI-Aufruf nicht versehentlich synchron eine laufende Timer-Logik überholt.

### 6.3 Shutdown und Timer-Lebensdauer

- In `closeEvent` und `_quit_app` vor dem Verlassen `self._fp_watch_timer.stop()` aufrufen.
- Den Timer nicht aus einem Worker stoppen; das Stop gehört in den GUI-Shutdown-Pfad.
- `_poll_fp_watch()` bleibt unverändert und darf nur aus dem Timer (GUI-Thread) laufen.
- Wenn `fastpath_done` nach dem Schließen eintrifft, wird der Queued-Slot nicht mehr ausgeführt; der Timer bleibt gestoppt.

### 6.4 Nebenwirkungen und Risiken

- **Timer startet für alle Fastpath-Pfade:** Auch die bisher reinen GUI-Pfade (`_run_timer`, `_run_stats`) lösen jetzt `fastpath_done` aus und starten den Timer im Slot. Das entspricht dem bisherigen Verhalten, nur mit korrektem Thread.
- **Mehrfacher Start:** Ein zweiter Fastpath während eines laufenden Watchdogs startet den Timer neu und setzt die Deadline zurück. Das ist gewünscht; die alte Deadline wird verworfen.
- **Verpasstes `fastpath_done`:** Bleibt der Timer aus, wird das Wake-Word nicht wieder scharfgeschaltet. Der Pfad muss in jedem `finally` genau einmal `_finish_fastpath()` aufrufen.
- **Zerstörter Timer:** Ein `QTimer(self)` mit Parent wird beim Fensterabbau zerstört. Deshalb darf danach kein Worker mehr `start()` aufrufen; die Signalversion verhindert genau das.
- **`time.time()` vs. `time.monotonic()`:** Für die 27-s-Deadline ist `monotonic()` robuster gegen Systemzeitänderungen; das kann im selben Patch mitgeführt werden, ist aber nicht zwingend Teil von F-02.

### 6.5 Testfokus (später, ohne Hardware)

- `fastpath_done` aus einem Python-Thread emittieren; Timer muss im GUI-Thread angelegt sein und dort feuern.
- Zwei Fastpaths kurz hintereinander; Deadline wird zurückgesetzt, nicht doppelt gefeuert.
- Fenster schließen, während der Timer läuft; kein `QObject::startTimer`-Warnungssturm, kein Zugriff auf zerstörtes Objekt.
- Kein Test in Job 4 ausgeführt.

---

## 7. F-03 – DXCAM-Zugriffe serialisieren und mehrere Consumer entkoppeln

### 7.1 Ursache im aktuellen Code

`FastCapture` ist ein Singleton (`rtc_screen.py:64-100`). `grab_full_rgb()` (`198-229`) ruft `_start_outs()` und danach für jeden Monitor `cam.get_latest_frame()` auf. Es gibt keinen Capture-Lock. Die vorhandene Kopie `np.array(frame, copy=True)` (`208-212`) schützt den Ringpuffer-Lebensdauer, aber nicht den nativen DXCAM-Zustand.

Aktuelle Zugriffspfade:

| Pfad | Einstieg | Aufruf |
|---|---|---|
| RTC | `ScreenVideoTrack._producer_loop` (`rtc_screen.py:388-394`) | `fast_snapshot_rgb` → `_grab_rgb_full` → `FastCapture.grab_full_rgb` |
| REST | `/api/screen` (`web_bridge.py:938-943`) | `_capture_screen_jpeg` (`405-420`) → `fast_snapshot_rgb` |
| WebSocket | `/ws/screen` (`web_bridge.py:1410-1434`) | pro Client `_capture_screen_jpeg` → `fast_snapshot_rgb` |
| Warmstart | `_warm_capture_thread` (`web_bridge.py:869-873`) | `warm_capture()` → `FastCapture.get()` |
| RTC-Erstframe | `ScreenVideoTrack._next_frame` (`rtc_screen.py:437-453`) | `fast_snapshot_rgb` |

Jeder `/ws/screen`-Client läuft in einem eigenen Flask-Thread; jeder RTC-Peer kann einen eigenen `ScreenVideoTrack` erzeugen. Damit existieren mehrere Producer und direkte REST-Aufrufe parallel.

### 7.2 Empfohlene Zielarchitektur: ein Capture-Broker mit einem Besitzerthread

**Grundsatz:** Nur der Broker-Thread darf `FastCapture` und DXCAM berühren. Alle anderen Threads erhalten ausschließlich Kopien des zuletzt veröffentlichten Frames.

```text
DXCAM / FastCapture
        │  (nur dieser Thread)
        ▼
  CaptureBroker-Thread  ──►  latest_frame + sequence
        │                         │
        ├── RTC ScreenVideoTrack ─┤  (Kopie)
        ├── /api/screen ──────────┤  (Kopie, JPEG-Encoding im Request-Thread)
        └── /ws/screen ───────────┘  (Kopie, pro Client gedrosselt)
```

#### Öffentliche Schnittstelle (Vorschlag)

```python
class CaptureBroker:
    @classmethod
    def get(cls) -> "CaptureBroker": ...

    def start(self) -> None: ...
    def stop(self) -> None: ...

    def latest(self, after_seq: int | None = None,
               timeout: float = 0.2) -> tuple[int, np.ndarray] | None:
        """Kopie des neuesten Frames; None bei Timeout/Stop."""

    def snapshot_rgb(self, max_width: int | None = None,
                     draw_cursor: bool = True):
        """Kopie + optionale Skalierung/Cursor; kein DXCAM im Aufrufer."""

    def jpeg(self, max_width: int = 720, quality: int = 50) -> bytes:
        """JPEG aus einer Kopie; Encoding im Aufrufer-Thread."""
```

#### Broker-Thread (Pseudocode)

```python
class CaptureBroker:
    def __init__(self):
        self._frame = None          # np.ndarray, nur unter _frame_lock
        self._seq = 0
        self._frame_lock = threading.Lock()
        self._ready = threading.Condition(self._frame_lock)
        self._stop = threading.Event()
        self._thread = None
        self._capture = None

    def _run(self):
        self._capture = FastCapture.get()   # nur hier erzeugt/benutzt
        while not self._stop.is_set():
            try:
                frame = self._capture.grab_full_rgb()
                if frame is None:
                    frame = _mss_full_rgb()  # Fallback ebenfalls nur hier
            except Exception:
                log.exception("Capture fehlgeschlagen")
                frame = None
            if frame is not None:
                with self._ready:
                    self._frame = np.array(frame, copy=True)
                    self._seq += 1
                    self._ready.notify_all()
            self._stop.wait(0.015)
        try:
            self._capture.release()          # nur Besitzerthread
        except Exception:
            pass
```

`latest()` wartet auf `_seq > after_seq`, kopiert den Frame unter `_frame_lock` und gibt ihn frei. Es hält den Lock **nicht** während Skalierung, Cursor-Zeichnung oder JPEG-Encoding.

#### REST `/api/screen`

```python
def _capture_screen_jpeg(self, fast: bool = False) -> bytes:
    broker = CaptureBroker.get()
    snap = broker.snapshot_rgb(max_width=540 if fast else 720,
                               draw_cursor=True)
    if snap is None:
        raise RuntimeError("Kein Capture-Frame verfügbar")
    return encode_jpeg(snap, quality=40 if fast else 50)
```

Kein direkter `fast_snapshot_rgb`-Aufruf mehr aus dem Flask-Thread. Bei fehlendem Frame antwortet die Route mit 503; sie startet keinen zweiten DXCAM-Zugriff.

#### WebSocket `/ws/screen`

Jeder Client konsumiert denselben Broker-Frame, aber mit eigenem Sequenzstand und eigener Drosselung:

```python
def scr_ws(ws):
    after = None
    while not bridge._stop_event.is_set():
        item = broker.latest(after_seq=after, timeout=0.5)
        if item is None:
            continue
        after, frame = item
        jpeg = encode_jpeg(frame, quality=50)
        ws.send(jpeg)
        time.sleep(0.12 if bridge._remote_active() else 0.25)
```

Die Route darf pro Client keinen eigenen DXCAM-Producer starten. Bei zu vielen oder zu langsamen Clients: maximale Clientzahl, Frame-Drop und ein kurzes Timeout vorsehen, statt den Broker-Thread zu blockieren.

#### RTC `ScreenVideoTrack`

`ScreenVideoTrack` wird zum reinen Consumer:

```python
class ScreenVideoTrack(MediaStreamTrack):
    def __init__(...):
        super().__init__()
        self._broker = CaptureBroker.get()
        self._closed = False
        self._last_seq = None

    def _next_frame(self):
        item = self._broker.latest(after_seq=self._last_seq, timeout=0.1)
        if item is None:
            raise MediaStreamError
        self._last_seq, frame = item
        frame = frame.copy()
        self._draw_cursor_np(frame, ...)
        return frame

    def stop(self):
        self._closed = True
        # Kein eigener Producer, kein DXCAM-Release hier.
```

Der Broker bleibt global; `FastCapture.release()` wird nur von `CaptureBroker.stop()` aufgerufen, wenn der letzte Consumer bzw. die App beendet wird.

### 7.3 Alternative: globaler Capture-Lock

Die minimale Variante wäre ein `threading.RLock` in `FastCapture.get/grab_full_rgb/_start_outs/release`. Sie verhindert parallele native Zugriffe, aber:

- REST- und WebSocket-Threads blockieren sich gegenseitig und den RTC-Producer.
- Ein langsamer Client kann den Bildschirmstream ausbremsen.
- Es gibt weiterhin mehrere Producer und keine klare Besitzerfreigabe.

Der Lock ist als **Interimsmaßnahme** akzeptabel, wenn der Broker noch nicht umgesetzt werden kann. Die Zielarchitektur ist der einzelne Besitzerthread.

### 7.4 Nebenwirkungen und Risiken

- **Latenz:** Consumer sehen den zuletzt veröffentlichten Frame, nicht den absolut aktuellen. Bei 15-30 fps ist das für RTC und REST unkritisch.
- **CPU:** Jeder WebSocket-Client enkodiert sein eigenes JPEG. Das ist gewollt, kann aber bei vielen Clients teuer werden; Clientlimit und Drosselung sind Pflicht.
- **Speicher:** Jeder Consumer erhält eine Kopie. Die Kopie ist notwendig, damit DXCAM den Puffer wiederverwenden kann.
- **Hängender DXCAM-Aufruf:** Der Besitzerthread kann blockieren; Consumer laufen in ihr Timeout. Es darf **kein** zweiter DXCAM-Thread als „Reparatur“ gestartet werden. Ein Watchdog kann den Broker als unhealthy markieren und mss-Fallback im selben Thread verwenden.
- **Fallback:** `mss` darf nicht aus beliebigen Flask-Threads parallel zum Broker laufen; entweder im Broker-Thread oder über eine separate, klar synchronisierte Fallback-Instanz.
- **Shutdown:** Erst Web-/RTC-Consumer stoppen, dann Broker stoppen und `release()` ausführen. Reihenfolge ist Teil von F-09.
- **OpenCode:** F-03 ersetzt die aktuellen Producer in `rtc_screen.py` und die Capture-Routen in `web_bridge.py`. Nicht parallel zu JOB 11.12 implementieren; zuerst Schnittstelle und Handoff klären.

### 7.5 Testfokus (später, ohne echte Bildschirmaufnahme)

- Fake-`FastCapture`, das Thread-IDs und parallele Aufrufe protokolliert; mehrere RTC-/REST-/WS-Consumer simulieren.
- Assertion: Alle `grab_full_rgb`-Aufrufe kommen aus genau einem Thread; kein Aufruf erfolgt parallel.
- Zwei WebSocket-Clients und ein RTC-Track erhalten jeweils eine eigene Kopie; Mutationen beim Consumer verändern den Broker-Frame nicht.
- Broker-Stop ruft `release()` genau einmal auf; keine Callbacks nach Stop.
- Lasttest mit künstlich langsamem Encoding: Broker bleibt responsiv, Frames werden gedroppt, kein unbegrenztes Queue-Wachstum.
- Kein Test in Job 4 ausgeführt; kein Zugriff auf die laufende Jarvis-Instanz.

---

## 8. F-04 – SAPI/COM an einen festen Thread binden

### 8.1 Ursache im aktuellen Code

`TTSEngine.__init__()` startet den TTS-Kontrollthread (`engine.py:56`). `_run()` startet für **jede Äußerung** einen neuen Thread (`186-193`) und wartet mit `TTS_TIMEOUT` auf dessen Ende (`194-219`). `_synthesize_sapi()` erzeugt beim ersten Job `pyttsx3.init()` und speichert das Objekt in `self._sapi_engine` (`355-371`). Dieses Objekt wird in späteren Jobs aus jeweils anderen Threads wiederverwendet. `_sapi_lock` serialisiert die Aufrufe, aber COM-Objekte sind apartment-gebunden; ein Lock ist keine Thread-Migration.

Hinzu kommt: `shutdown()` (`171-173`) legt nur ein `None` in die Queue und joint den Worker nicht. Ein laufender `pyttsx3`-/SAPI-Aufruf kann beim anschließenden `os._exit(0)` mitten im COM-Aufruf abgeschnitten werden.

### 8.2 Empfohlene Lösung: ein dedizierter SAPI-Besitzerthread

**Grundsatz:** Das COM-Objekt wird in genau einem Thread erzeugt, benutzt und freigegeben. Andere Threads senden nur Aufträge dorthin.

```text
TTSEngine-Kontrollthread
        │  Queue[SapiJob]
        ▼
SAPI-Owner-Thread  ── pyttsx3.init()
        │               save_to_file()
        │               runAndWait()
        │               engine.stop()
        ▼
   Ergebnis/Event an TTSEngine
```

#### Schnittstelle

```python
@dataclass
class SapiJob:
    text: str
    out_path: str
    cancel: threading.Event
    done: threading.Event
    error: Exception | None = None

class SapiOwner(threading.Thread):
    def __init__(self):
        super().__init__(name="JarvisTTS-SAPI", daemon=True)
        self._q: queue.Queue[SapiJob | None] = queue.Queue()
        self._engine = None

    def submit(self, job: SapiJob) -> None:
        self._q.put(job)

    def shutdown(self, timeout: float = 5.0) -> bool:
        self._q.put(None)
        self.join(timeout)
        return not self.is_alive()

    def run(self) -> None:
        # COM-Initialisierung und Engine-Erzeugung ausschließlich hier.
        # Falls pythoncom verfügbar ist: CoInitializeEx(COINIT_APARTMENTTHREADED).
        import pyttsx3
        self._engine = pyttsx3.init()
        try:
            while True:
                job = self._q.get()
                if job is None:
                    break
                try:
                    if job.cancel.is_set():
                        continue
                    self._engine.save_to_file(job.text, job.out_path)
                    self._engine.runAndWait()
                except Exception as exc:
                    job.error = exc
                finally:
                    job.done.set()
        finally:
            try:
                self._engine.stop()
            except Exception:
                pass
            self._engine = None
            # CoUninitialize nur, wenn oben CoInitializeEx erfolgreich war.
```

#### Einbindung in `TTSEngine`

- `SapiOwner` wird einmal in `TTSEngine.__init__()` erzeugt und gestartet; `_sapi_engine` und `_sapi_lock` entfallen als geteilte Felder.
- `_run()` erkennt `engine_name == "sapi"` und reicht den Job an `SapiOwner` weiter. Für Piper/Kokoro kann die bestehende Job-Thread-Logik bleiben, sofern deren native Bibliotheken keinen vergleichbaren Affinitätszwang haben.
- `_synthesize_sapi()` wird zu einer Methode, die nur noch `submit()` und `job.done.wait(timeout)` ausführt; das eigentliche COM-Arbeiten bleibt im Owner.
- `list_voices()` darf nicht mehr im GUI-/Settings-Thread `pyttsx3.init()` aufrufen. Es wird ein `SapiJob` mit einer Listen-Operation an den Owner geschickt (oder der Owner bietet `voices()` mit `Event`-Antwort).
- `stop()` setzt `cancel` für den aktuellen Job, leert die Warteschlange und ruft `winsound.PlaySound(None, SND_PURGE)`; `engine.stop()` bleibt im Owner.
- `shutdown()` setzt ein `_closing`-Flag, leert die Queue, sendet `None`, joint den Kontroll- und den SAPI-Thread und meldet `False`, wenn der Owner nicht innerhalb des Timeouts endet. Kein `os._exit` im Erfolgsfall.

#### Option für stärkste Isolation: SAPI-Subprozess

Wenn `runAndWait()` trotz Timeout hängen bleibt, kann SAPI wie Web-TTS in einen kurzlebigen Subprozess ausgelagert werden. Der Parent schreibt Text und Zielpfad, der Kindprozess initialisiert COM und beendet sich nach der Synthese. Bei Timeout kann der Parent den Prozess beenden, ohne den Hauptprozess zu gefährden. Diese Variante ist robuster, aber aufwendiger (PyInstaller-/`freeze_support`, Prozessstart, Temp-Dateien, Fehlerkanal). Sie sollte erst nach F-04-Grundlage und nur bei nachgewiesenem Hänger erwogen werden.

### 8.3 Nebenwirkungen und Risiken

- **Serialisierung:** SAPI-Ausgaben laufen nacheinander; parallele Äußerungen sind nicht mehr möglich. Das ist für eine Stimme korrekt und verhindert COM-Races.
- **Latenz:** Der erste Job initialisiert die Engine im Owner; das kann beim Start einige hundert Millisekunden dauern. Ein Warmup im Owner ist sinnvoll.
- **Nicht unterbrechbarer `runAndWait()`:** Ein laufender SAPI-Aufruf kann nicht sicher von außen abgebrochen werden. `cancel` wirkt vor dem nächsten Job; für einen hängenden Aufruf bleibt nur Prozessisolation oder kontrolliertes Warten.
- **Shutdown-Dauer:** Der Join kann bis zum Timeout dauern. Das gehört in den Shutdown-Worker (F-09), nicht in den GUI-Thread.
- **Temp-Dateien:** Bei Abbruch müssen angefangene WAV-Dateien aufgeräumt werden.
- **Settings-Dialog:** `list_voices()` darf die GUI nicht blockieren; ein asynchroner Stimmen-Loader ist nötig, falls die Liste groß ist.

### 8.4 Testfokus (später, ohne Audioausgabe)

- Fake-`pyttsx3`-Engine, die `threading.get_ident()` bei `init`, `save_to_file`, `runAndWait`, `stop` protokolliert; alle IDs müssen identisch sein.
- Zwei Jobs nacheinander; `_sapi_engine` wird nicht aus einem anderen Thread berührt.
- `shutdown()` mit blockierendem Fake: Timeout wird gemeldet, kein `os._exit`, kein zweiter Job startet.
- `list_voices()` aus einem simulierten GUI-Thread blockiert nicht.
- Kein Test in Job 4 ausgeführt; keine echte Sprachausgabe.

---

## 9. F-05 – Whisper-Inferenz und Modell-Reset serialisieren

### 9.1 Ursache im aktuellen Code

`Transcriber._lock` (`stt.py:325`) schützt in `ensure_loaded()` (`331-416`) nur das Laden. `transcribe()` (`417-427`) und `transcribe_file()` (`429-448)` rufen danach `_transcribe_source()` (`485-505`) und `_run_transcribe()` (`507-561)` ohne denselben Schutz auf. VoiceController (`controller.py:603-615`, `831-842`) und WebBridge (`web_bridge.py:1663-1684`) teilen sich dieselbe `Transcriber`-Instanz aus `MainWindow` (`main_window.py:169-175`).

Der CUDA-Fallback setzt `self._model = None` und lädt neu (`stt.py:493-503`), während eine andere Inferenz denselben `_model` benutzen kann. Das ist ein nativer Use-after-free-/Session-Race.

### 9.2 Minimale sichere Lösung: ein RLock um den gesamten Modellzugriff

Ein einziges reentrantes Lock schützt Laden, Inferenz und Reset. Der Lock muss **vor** jedem Modellzugriff erworben werden; es darf keine zweite Lock-Reihenfolge geben.

```python
class Transcriber:
    def __init__(...):
        ...
        self._model_lock = threading.RLock()  # ersetzt/ergänzt _lock

    @property
    def is_loaded(self) -> bool:
        with self._model_lock:
            return self._model is not None

    def ensure_loaded(self, on_progress=None) -> None:
        with self._model_lock:
            ...  # bisheriger Ladepad, inkl. Modellaufbau

    def transcribe(self, audio, language="de", on_progress=None, quick=False) -> str:
        if audio is None or audio.size < SAMPLE_RATE // 4:
            return ""
        audio = np.clip(audio.reshape(-1), -1.0, 1.0).astype(np.float32)
        with self._model_lock:
            self.ensure_loaded(on_progress=on_progress)
            return self._transcribe_source(audio, language=language,
                                           on_progress=on_progress, quick=quick)

    def transcribe_file(self, path, language="de", on_progress=None) -> str:
        if not path or not os.path.isfile(path):
            return ""
        wav = self._to_wav(path)          # ffmpeg darf außerhalb des Modell-Locks laufen
        try:
            with self._model_lock:
                self.ensure_loaded(on_progress=on_progress)
                return self._transcribe_source(wav or path, language=language,
                                               on_progress=on_progress)
        finally:
            ...  # Temp-WAV löschen
```

Der CUDA-Fallback in `_transcribe_source()` läuft bereits innerhalb des `RLock`; `self._model = None` und `ensure_loaded()` sind durch die Reentranz desselben Threads sicher. Andere Threads können weder parallel inferieren noch den Modellzeiger wechseln.

### 9.3 Zielausbau: STT-Queue mit Barge-In-Priorität

Das RLock ist sicher, kann aber die Barge-In-Erkennung hinter einer langen Web-Transkription warten lassen. Für die UX ist eine Queue besser:

```python
class TranscriptionJob:
    audio: np.ndarray | str
    language: str
    quick: bool
    done: threading.Event
    result: str = ""
    error: Exception | None = None

class Transcriber:
    def _inference_loop(self):
        self.ensure_loaded()
        while not self._closed:
            priority, job = self._queue.get()
            if job is None:
                break
            try:
                self._model_lock.acquire()
                job.result = self._transcribe_source(
                    job.audio, job.language, None, quick=job.quick)
            except Exception as exc:
                job.error = exc
            finally:
                self._model_lock.release()
                job.done.set()
```

- `quick=True` (Barge-In) bekommt Priorität 0, normale Transkription Priorität 1.
- Innerhalb einer Prioritätsstufe FIFO, damit keine Anfrage verhungert.
- Die öffentliche `transcribe()`-API bleibt synchron: Sie stellt den Job ein und wartet auf `job.done`; der Aufrufer-Thread blockiert, der Modellzugriff bleibt im Worker.
- Bei Überlast: Queue-Limit, `TranscriberBusy` oder kontrolliertes Dropen alter Web-Jobs; nicht unbegrenzt speichern.
- Ein Abbruch einer laufenden CTranslate2-Inferenz ist nicht möglich; nur wartende Jobs können verworfen werden.

**Empfehlung:** Zuerst das RLock als Sicherheitsfix (klein, reviewbar), danach die Queue als Latenzverbesserung. Der Shutdown (F-09) muss den STT-Worker ebenfalls stoppen und joinen.

### 9.4 Nebenwirkungen und Risiken

- **Blockierung:** Das RLock serialisiert Voice und Web. Eine lange Web-Aufnahme kann die Barge-In-Prüfung verzögern; die Queue mit Priorität ist die Ziel Lösung.
- **Modellwechsel:** Ein Wechsel von `whisper_model`/Device muss unter demselben Lock erfolgen; `ensure_loaded()` darf nicht außerhalb aufgerufen werden.
- **CUDA-Fallback:** Der Reset ist nur sicher, wenn keine andere Inferenz läuft. Das RLock garantiert das; die Queue ebenfalls.
- **Web-Anfragen:** Mehrere Uploads dürfen nicht parallel auf demselben `_model` laufen. Die WebBridge darf keinen zweiten Transcriber erzeugen, solange die gemeinsame Instanz genutzt wird.
- **Shutdown:** Ein laufender Whisper-Aufruf kann lange dauern. Der STT-Stop muss im Shutdown-Worker mit Timeout erfolgen; kein `terminate()` eines Python-Threads.

### 9.5 Testfokus (später, ohne Audio/Hardware)

- Fake-Modell mit Barrier: Zwei Threads rufen `transcribe()`; Assertion, dass nie zwei Modellaufrufe gleichzeitig aktiv sind.
- Fake-Modell, das beim ersten Aufruf einen CUDA-Fehler wirft; Reset und zweiter Aufruf laufen unter demselben Lock, kein anderer Thread sieht `_model=None`.
- Web- und Voice-Aufruf gleichzeitig; beide erhalten korrekte Ergebnisse, keine parallele Modellnutzung.
- Queue-Variante: `quick=True` wird vor einem bereits wartenden Full-Job ausgeführt; kein Verhungern.
- Kein Test in Job 4 ausgeführt; kein Mikrofon, keine Audiodatei, keine GPU.

---

## 10. F-06 – Guardian-QThread bis zum bestätigten Ende halten

### 10.1 Ursache im aktuellen Code

`_guardian` ist eine globale Referenz (`system_guardian.py:221`). `_stop_guardian_thread()` setzt `requestInterruption()` und `quit()` und wartet 6000 ms (`224-239`). `stop_guardian()` setzt danach **bedingungslos** `_guardian = None` (`262-268`). Läuft der QThread nach dem Timeout weiter, kann die einzige Referenz verloren gehen. Beim QThread-Destruktor drohen `QThread: Destroyed while thread is still running` und ein Qt-Fatal. Zusätzlich kann `start_guardian()` nach dem `None`-Setzen einen zweiten Guardian starten, obwohl der alte noch läuft.

### 10.2 Empfohlene Lösung: asynchron stoppen, Referenz behalten

**Regel:** `_guardian` wird niemals auf `None` gesetzt, solange `guard.isRunning()` true ist. Das Ende wird über das QThread-Signal `finished` bestätigt.

```python
_guardian_lock = threading.Lock()
_guardian: Optional[SystemGuardian] = None
_guardian_stop_pending = False

def _clear_guardian_if_finished(guard: SystemGuardian) -> None:
    global _guardian, _guardian_stop_pending
    with _guardian_lock:
        if _guardian is guard and not guard.isRunning():
            _guardian = None
            _guardian_stop_pending = False

def stop_guardian() -> tuple:
    """Fordert den Stop an; blockiert nicht auf das Thread-Ende."""
    global _guardian_stop_pending
    with _guardian_lock:
        guard = _guardian
        if guard is None:
            return (True, "System-Guardian war nicht aktiv.")
        _guardian_stop_pending = True
        guard.requestInterruption()
        guard.quit()
    # finished-Verbindung wurde beim Start eingerichtet:
    # guard.finished.connect(lambda g=guard: _clear_guardian_if_finished(g))
    return (True, "System-Guardian wird gestoppt.")
```

Beim Start:

```python
def start_guardian(...) -> tuple:
    global _guardian
    with _guardian_lock:
        if _guardian is not None:
            if _guardian.isRunning():
                if _guardian_stop_pending:
                    return (False, "System-Guardian stoppt noch.")
                return (True, "System-Guardian laeuft bereits.")
            _guardian = None  # fertig, kein laufender Thread
        guard = SystemGuardian(...)
        guard.vpn_dropped.connect(_bridge.vpn_dropped)
        # ... weitere Signale ...
        guard.finished.connect(
            lambda g=guard: _clear_guardian_if_finished(g)
        )
        _guardian = guard
        guard.start()
    return (True, "System-Guardian aktiv.")
```

Wichtig: Die `finished`-Verbindung darf nicht als Lambda ohne QObject-Kontext missverstanden werden. In der Praxis wird ein kleiner QObject-Bridge-Slot (`_GuardianBridge.on_thread_finished`) verwendet, der per Qt-Queued-Connection im GUI-Thread läuft und dort `_clear_guardian_if_finished()` aufruft. Das vermeidet, dass die Aufräumfunktion im Guardian-Thread läuft.

### 10.3 Shutdown-Variante

Für den Close-Pfad gibt es eine separate, nur im Shutdown-Worker aufgerufene Funktion:

```python
def shutdown_guardian(timeout: float = 6.0) -> bool:
    with _guardian_lock:
        guard = _guardian
    if guard is None:
        return True
    guard.requestInterruption()
    guard.quit()
    if guard.wait(int(timeout * 1000)):
        _clear_guardian_if_finished(guard)
        return True
    # Referenz bewusst behalten; QThread darf nicht zerstört werden.
    log.warning("Guardian-Thread läuft nach %.1fs noch; Referenz bleibt erhalten", timeout)
    return False
```

Wenn der Guardian nach dem Timeout weiterläuft, ist das kein Grund, den QThread freizugeben. Die Referenz bleibt bis zum Prozessende erhalten; der Thread wird nicht zerstört. Ein hartes `os._exit` ist dann ein separater Notfallpfad, nicht der normale Shutdown.

### 10.4 Warum kein `terminate()`?

`QThread.terminate()` ist nicht thread-sicher und kann Python-/psutil-/NVML-Zustand mitten in einer nativen Operation zerstören. Der bestehende Code verzichtet zu Recht darauf (`system_guardian.py:229-233`). Die Lösung ist nicht „härter terminieren“, sondern „Referenz behalten, kooperativ interrupten und im Zweifel den Thread nicht zerstören“.

### 10.5 Nebenwirkungen und Risiken

- **Verzögerter Neustart:** Nach einem Stop kann ein neuer Guardian erst starten, wenn der alte `finished` gemeldet hat. Das ist gewollt und verhindert Doppelinstanzen.
- **Hängender Hardware-Call:** psutil/NVML kann einen Zyklus blockieren. Der Interrupt greift erst am nächsten Prüfpunkt; die 6-s-Frist ist dann nicht garantiert. Die Referenz bleibt bestehen.
- **Shutdown-Wartezeit:** Der Coordinator wartet im Hintergrund, nicht im GUI-Thread. Bei Timeout wird geloggt und die Referenz behalten.
- **QObject-Lebensdauer:** Kein Parent, keine vorzeitige Zerstörung; die globale Referenz ist die Lebensdauer-Garantie. Ein `deleteLater` erst nach `finished` ist zulässig, aber nicht zwingend.
- **OpenCode:** `system_guardian.py` ist Teil von JOB 11.12. Diese Änderung erst nach Handoff umsetzen und die dortige Stop-API übernehmen, falls sie bereits existiert.

### 10.6 Testfokus (später, ohne echte Hardware)

- Fake-Guardian mit langem `run()`; `stop_guardian()` kehrt sofort zurück, `_guardian` bleibt bis `finished` gesetzt.
- Zweiter `start_guardian()` während des Stopps erzeugt keinen zweiten Thread.
- `finished` setzt die Referenz genau einmal auf `None`; danach ist ein Neustart möglich.
- Timeout-Fall: keine QThread-Zerstörung, keine Qt-Fatal-Meldung, Referenz bleibt.
- Kein Test in Job 4 ausgeführt.

---

## 11. F-07 – WebBridge vollständig starten und stoppen

### 11.1 Ursache im aktuellen Code

`WebBridge.start()` (`web_bridge.py:222-264`) setzt `_started`, startet einen Warm-Capture-Thread und einen Daemon-Thread für `_run()`. `_run()` (`620-640`) verwendet `self._app.run(...)`; bei HTTPS wird zusätzlich ein HTTP-Fallback-Thread auf `port + 1` gestartet. `shutdown()` (`266-276`) trennt nur Agent-Signale und den Confirmation-Provider; es gibt keinen Server-Stop, keinen RTC-Loop-Stop, kein Peer-/Client-Schließen und keinen Join.

Im Hauptfenster wird `WebBridge.shutdown()` weder in `closeEvent` (`2924-2978`) noch in `_quit_app` (`661-716`) aufgerufen. Der Dienst läuft bis zum harten `os._exit(0)` weiter.

### 11.2 Ziel-Lifecycle

```text
start()
  ├─ Lifecycle-Lock, Stop-Event zurücksetzen
  ├─ Agent-Signale verbinden
  ├─ Server 1 (HTTPS oder HTTP) via make_server
  ├─ optional Server 2 (HTTP-Fallback)
  ├─ RTC-Loop/Thread referenzieren
  └─ Threads starten

shutdown()
  ├─ idempotent: keine neuen Requests/Peers annehmen
  ├─ aktive WebSocket-Clients schließen
  ├─ RTC-Peers schließen
  ├─ RTC-Loop stoppen und joinen
  ├─ Server.shutdown() + server_close()
  ├─ Server-Threads joinen
  ├─ Warm-Capture-Thread stoppen/joinen
  └─ Agent-Signale trennen
```

### 11.3 Server-Handle statt `app.run()`

`app.run()` liefert keine steuerbare Serverinstanz. Ersatz durch Werkzeugs `make_server`:

```python
from werkzeug.serving import make_server

class WebBridge:
    def __init__(...):
        self._lifecycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._servers = []          # (server, thread)
        self._rtc_thread = None
        self._peers = set()
        self._ws_clients = set()
        self._closing = False

    def _serve(self, server):
        try:
            server.serve_forever()
        except Exception:
            log.exception("Web-Server beendet")

    def _start_server(self, port, ssl_context):
        server = make_server(
            "0.0.0.0", port, self._app,
            threaded=True, ssl_context=ssl_context,
        )
        thread = threading.Thread(
            target=self._serve, args=(server,),
            daemon=True, name=f"web-bridge-{port}",
        )
        self._servers.append((server, thread))
        thread.start()
        return server
```

`shutdown()`:

```python
def shutdown(self) -> None:
    with self._lifecycle_lock:
        if self._closing:
            return
        self._closing = True
        self._started = False
        self._stop_event.set()
        servers = list(self._servers)
        self._servers.clear()
        peers = list(self._peers)
        self._peers.clear()
        clients = list(self._ws_clients)
        self._ws_clients.clear()
    for ws in clients:
        try: ws.close()
        except Exception: pass
    for peer in peers:
        try: _rtc_run(peer.close(), timeout=5)
        except Exception: pass
    for server, _ in servers:
        try: server.shutdown()
        except Exception: pass
        try: server.server_close()
        except Exception: pass
    for _, thread in servers:
        thread.join(timeout=5)
    # RTC-Loop separat stoppen; siehe 11.4.
    self._shutdown_rtc_loop()
    self._disconnect_agent_signals()
```

Wichtig: `shutdown()` wird aus dem Shutdown-Worker (F-09) aufgerufen, nicht aus dem GUI-Thread; `server.shutdown()` und Joins können blockieren.

### 11.4 RTC-Loop und Peers

Der globale Loop wird aktuell in `_rtc_running_loop()` (`web_bridge.py:60-69`) angelegt und als Daemon-Thread gestartet, ohne Referenz auf den Thread. Ergänzen:

```python
_RTC_THREAD = None

def _rtc_running_loop():
    global _RTC_LOOP, _RTC_THREAD
    ...
    _RTC_THREAD = threading.Thread(
        target=_RTC_LOOP.run_forever, daemon=True, name="jarvis-rtc"
    )
    _RTC_THREAD.start()
```

Beim Start eines Peers (`rtc_ws`, aktuell 1342-1408) den Peer unter Lock in `self._peers` eintragen; im `finally` entfernen und `peer.close()` ausführen. Beim Shutdown alle Peers schließen, dann:

```python
def _shutdown_rtc_loop():
    loop = _RTC_LOOP
    thread = _RTC_THREAD
    if loop is not None and loop.is_running():
        loop.call_soon_threadsafe(loop.stop)
    if thread is not None:
        thread.join(timeout=5)
```

Falls OpenCode den Loop bereits refcountet oder anders benennt, diese Logik übernehmen statt einen zweiten Loop zu erzeugen.

### 11.5 WebSocket-Clients

`flask_sock`-Routen (`cam_ws`, `rtc_ws`, `scr_ws`, `remote_ws`) laufen in Flask-Threads. Für einen sauberen Stop:

- Beim Betreten den `ws`-Handle in `self._ws_clients` eintragen, im `finally` entfernen.
- Beim Shutdown zuerst `_stop_event` setzen und die Handles schließen; danach Server stoppen.
- Falls ein Handle nicht thread-sicher schließbar ist, wenigstens die Schleifen über `_stop_event` beenden und den Server-Thread mit Timeout joinen; aktive Verbindungen dürfen den Shutdown nicht unbegrenzt blockieren.
- `/ws/screen` darf keine eigenen Capture-Produzenten mehr starten (F-03); es konsumiert den Broker.

### 11.6 Start-/Close-Race im Hauptfenster

`_start_web_bridge()` (`main_window.py:284-291`) läuft in einem Daemon-Thread und setzt `self.webbridge` erst nach der Erzeugung. Der Close-Pfad kann vorher laufen. Ergänzen:

- `self._closing = threading.Event()` im MainWindow.
- `_start_web_bridge()` prüft `_closing` vor und nach der Erzeugung; bei Close sofort `bridge.shutdown()`.
- Start-Thread referenzieren (`self._web_start_thread`) und im Shutdown-Worker joinen.
- `self.webbridge` unter Lock setzen/lesen.
- In `closeEvent` und `_quit_app` **immer** `webbridge.shutdown()` aufrufen, bevor der Prozess beendet wird.

### 11.7 Nebenwirkungen und Risiken

- **`make_server` statt `app.run`:** Das Serving-Verhalten bleibt vergleichbar (`threaded=True`, SSL), aber die Initialisierung und Fehlerbehandlung ändern sich. Lokal mit HTTP/HTTPS testen.
- **Aktive Clients:** Beim Stop werden WebSockets/Streams getrennt. Das ist gewollt; die UI sollte einen Reconnect anbieten.
- **Blockierender Stop:** `server.shutdown()` und Thread-Joins können einige Sekunden dauern; deshalb nur im Shutdown-Worker.
- **Portfreigabe:** `server_close()` muss aufgerufen werden, sonst bleibt der Port belegt. Bei HTTPS beide Server (Haupt + Fallback) schließen.
- **RTC-Loop:** Ein globaler Loop darf nicht von einem zweiten Bridge-Start neu erzeugt werden, solange der alte Thread lebt. Lifecycle-Lock und Idempotenz sind Pflicht.
- **OpenCode:** `web_bridge.py` ist Kern von JOB 11.12. Dieser Plan darf nicht parallel als Patch angewendet werden. Zuerst Handoff, dann die vorhandene Server-/RTC-Struktur erweitern.

### 11.8 Testfokus (später, lokal, ohne Hardware)

- Fake-Agent; Server auf Loopback-Port 0 starten; `/api/health` prüfen; `shutdown()`; Port muss wieder bindbar sein.
- HTTPS- und HTTP-Fallback gleichzeitig starten und beide schließen.
- Zwei WebSocket-Clients verbinden; Shutdown schließt sie und beendet die Threads innerhalb des Timeouts.
- RTC-Peer mit Fake-Track; `peer.close()` und `track.stop()` werden aufgerufen; Loop-Thread endet.
- Start-/Close-Race: Close während des Start-Threads; kein zweiter Server, kein offener Port.
- Kein Test in Job 4 ausgeführt; keine echten Geräte, kein PID-Eingriff.

---

## 12. F-08 – TTS-Worker und aktuellen Job geordnet beenden

### 12.1 Ursache im aktuellen Code

`TTSEngine.stop()` (`engine.py:156-169`) leert die Queue, setzt `_stop_requested` und ruft `winsound.PlaySound(None, SND_PURGE)`. `shutdown()` (`171-173`) ruft `stop()` und legt `None` in die Queue. Es gibt keinen Join. `_run()` (`176-219`) startet für jede Äußerung einen lokalen Thread (`186-193`), joint ihn nur mit `TTS_TIMEOUT` und lässt ihn bei Überschreitung weiterlaufen. Der Thread ist daemonisiert; `main_window.closeEvent` beendet den Prozess anschließend mit `os._exit(0)` (`2978`).

Zusätzlich ist die Reihenfolge kritisch: `_run()` löscht `_stop_requested` bei jedem neuen Text (`182`). Ein noch in der Queue liegender Auftrag kann dadurch den Stop aufheben.

### 12.2 Zielverhalten

`shutdown(timeout)` muss:

1. neue Aufträge ablehnen,
2. die Queue kontrolliert leeren,
3. den aktuellen Job abbrechen bzw. dessen Cancel-Event setzen,
4. den Kontroll-Worker und den aktuellen Job joinen,
5. bei SAPI zusätzlich den Besitzerthread aus F-04 joinen,
6. den Erfolg/Misserfolg zurückmelden, ohne den Prozess hart zu beenden.

### 12.3 Pseudocode

```python
class TTSEngine:
    def __init__(...):
        ...
        self._closing = threading.Event()
        self._current_job = None

    def speak(self, text: str) -> bool:
        if self._closing.is_set():
            return False
        ...

    def stop(self) -> None:
        self._stop_requested.set()
        # Queue leeren, aber nicht den Sentinel entfernen.
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is None:
                self._queue.put(None)  # Sentinel erhalten
                break
        job = self._current_job
        if job is not None:
            job.cancel.set()
        try:
            import winsound
            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass

    def shutdown(self, timeout: float = 5.0) -> bool:
        self._closing.set()
        self.stop()
        self._queue.put(None)
        self._worker.join(timeout)
        job = self._current_job
        if job is not None:
            job.join(timeout)
        # SAPI-Owner aus F-04:
        if self._sapi_owner is not None:
            self._sapi_owner.shutdown(timeout)
        ok = not self._worker.is_alive()
        if not ok:
            log.warning("TTS-Worker läuft nach Shutdown-Timeout weiter")
        return ok
```

`_run()` muss den Closing-Zustand respektieren:

```python
def _run(self):
    while not self._closing.is_set():
        text = self._queue.get()
        if text is None:
            break
        if self._closing.is_set():
            break
        self._stop_requested.clear()   # nur für einen echten neuen Job
        ...
        job = threading.Thread(target=_job, ...)
        self._current_job = job
        job.start()
        job.join(timeout=TTS_TIMEOUT)
        self._current_job = None
        ...
```

Der `_current_job` muss im `finally` des Workers zurückgesetzt werden. Bei SAPI läuft die eigentliche Arbeit im Owner; der Kontroll-Worker wartet auf dessen `done`-Event, nicht auf einen zweiten COM-Thread.

### 12.4 `os._exit(0)` entfernen

Der Shutdown darf nicht mehr direkt nach `tts.shutdown()` mit `os._exit(0)` enden. Stattdessen:

1. `tts.shutdown()` im Shutdown-Worker aufrufen.
2. Ergebnis prüfen; bei Timeout den TTS-Thread nicht zerstören und den Zustand loggen.
3. Erst wenn alle Komponenten gestoppt oder bewusst als „nicht stoppbar“ erfasst sind, `QApplication.quit()` ausführen.
4. Ein `os._exit` bleibt höchstens ein expliziter Notfallpfad nach einem UI-Hinweis und vollständigem Logging; es ist kein normaler Close-Pfad.

### 12.5 Nebenwirkungen und Risiken

- **Hörbare Unterbrechung:** Laufende Sprache wird abgeschnitten; das ist beim Beenden erwartbar.
- **Wartezeit:** Der Join kann bis zum Timeout dauern. Das gehört in den Coordinator (F-09), nicht in den GUI-Thread.
- **Nicht unterbrechbarer nativer Aufruf:** Ein hängendes `runAndWait()` kann nicht per Python-Thread beendet werden. F-04-Prozessisolation ist die einzige vollständig beherrschbare Variante.
- **Queue-Race:** `_closing` muss vor dem Leeren und vor jedem neuen Job geprüft werden, sonst kann ein alter Auftrag den Stop aufheben.
- **Signale nach Fensterzerstörung:** `speaking_changed`/`error_occurred` können beim Abbau ins Leere gehen; Qt verwirft sie, aber der Worker darf keine Widgets berühren.
- **Temp-Dateien:** Nicht abgespielte WAVs müssen aufgeräumt werden.

### 12.6 Testfokus (später, ohne Audio)

- Fake-Synth-Job mit `Event`; `shutdown()` setzt Cancel, joint und meldet `True`.
- Fake-Job, der länger als der Timeout blockiert; `shutdown()` meldet `False`, ohne den Thread zu zerstören und ohne `os._exit`.
- Neuer `speak()` nach `shutdown()` wird abgelehnt.
- Zwei Jobs, Stop zwischen beiden; kein zweiter Job startet.
- Kein Test in Job 4 ausgeführt; keine Audioausgabe.

---

## 13. F-09 – Shutdown aus dem GUI-Thread heraus verlagern

### 13.1 Ursache im aktuellen Code

`closeEvent` (`main_window.py:2924-2978`) und `_quit_app` (`661-716`) führen nacheinander aus dem GUI-Thread aus:

- `voice.stop_listening()` und `voice.wait(2500)` (`2935-2936`, `679`) – bis 2,5 s,
- `stop_guardian()` (`2962`) – intern `wait(6000)`,
- `stop_local_server()` (`2972`) – intern `process.wait(timeout=10)` (`local_server.py:396-410`),
- optional HUD-Deaktivierung – bis 1 s.

Das sind bis zu ca. 18,5 s ohne Qt-Event-Loop. Zusätzlich wird `WebBridge.shutdown()` gar nicht aufgerufen, TTS nicht gejoint und am Ende `os._exit(0)` verwendet.

### 13.2 Ziel: ein Shutdown-Coordinator im Worker-Thread

```text
GUI-Thread                    Shutdown-Worker
    │                               │
 closeEvent ── start ─────────────►│ voice.stop + wait
    │  hide/disable                 │ webbridge.shutdown
    │  event.ignore()               │ satellite.shutdown
    │                               │ guardian.shutdown
    │                               │ tts.shutdown
    │                               │ capture_broker.stop
    │                               │ viewer/dynamic bar/HUD
    │                               │ local_server.stop
    │◄──── finished(ok) ────────────┘
    │  allow_close = True
    ▼
 self.close() / QApplication.quit()
```

#### Coordinator-Skelett

```python
class ShutdownCoordinator(QObject):
    progress = Signal(str)
    finished = Signal(bool)

    def __init__(self, window):
        super().__init__(window)
        self._window = window
        self._thread = threading.Thread(
            target=self._run, name="jarvis-shutdown", daemon=True
        )

    def start(self):
        self._thread.start()

    def _run(self):
        ok = True
        steps = [
            ("voice", self._stop_voice, 3.0),
            ("web", self._stop_web, 8.0),
            ("satellite", self._stop_satellite, 3.0),
            ("guardian", self._stop_guardian, 7.0),
            ("tts", self._stop_tts, 6.0),
            ("capture", self._stop_capture, 3.0),
            ("viewer", self._stop_viewer, 3.0),
            ("local", self._stop_local, 12.0),
        ]
        for name, fn, timeout in steps:
            try:
                self.progress.emit(name)
                if not fn(timeout):
                    ok = False
                    log.warning("Shutdown-Schritt '%s' Timeout", name)
            except Exception:
                ok = False
                log.exception("Shutdown-Schritt '%s' fehlgeschlagen", name)
        self.finished.emit(ok)
```

Die Schrittfunktionen rufen nur thread-sichere APIs auf. Sie dürfen keine QWidgets anfassen. `voice.wait()` und `QThread.wait()` sind hier im Worker erlaubt.

#### `closeEvent`

```python
def closeEvent(self, event) -> None:
    if self._should_minimize_to_tray() and not self._shutdown_started:
        self.hide()
        event.ignore()
        return
    if self._allow_close:
        event.accept()
        return
    if self._shutdown_started:
        event.ignore()
        return
    self._shutdown_started = True
    self._closing.set()
    self.hide()
    self._shutdown = ShutdownCoordinator(self)
    self._shutdown.finished.connect(self._on_shutdown_finished)
    self._shutdown.start()
    event.ignore()
```

```python
def _on_shutdown_finished(self, ok: bool) -> None:
    self._allow_close = True
    if not ok:
        log.error("Shutdown mit Timeout beendet")
    self.close()          # closeEvent akzeptiert jetzt
    QApplication.quit()
```

`_quit_app()` wird zu:

```python
def _quit_app(self) -> None:
    self.close()          # startet denselben Coordinator
```

### 13.3 Reihenfolge und Abhängigkeiten

1. **Eingaben stoppen:** `voice.stop_listening()`, Web-/Satelliten-Annahmen stoppen, UI ausblenden.
2. **Web/RTC beenden:** `webbridge.shutdown()` (F-07), Satellite; danach keine neuen Capture-Consumer.
3. **Guardian stoppen:** asynchron/interrupt, im Worker warten (F-06).
4. **TTS beenden:** `tts.shutdown()` (F-08), inklusive SAPI-Owner (F-04).
5. **Capture stoppen:** Broker stoppen und `FastCapture.release()` (F-03), erst nach Web/RTC.
6. **Viewer/HUD/Dynamic Bar** schließen.
7. **Lokalen Server stoppen** (F-09): `stop_local_server()` im Worker; `process.wait(10)` darf nicht im GUI-Thread laufen.
8. **Timer stoppen:** `_fp_watch_timer`, Verbindungsretry, HUD-Timer; nur im GUI-Thread vor dem Start des Coordinators.
9. **Qt beenden:** `QApplication.quit()` nach `finished`; kein `os._exit`.

### 13.4 `stop_local_server` und Moduswechsel

`LocalServer.stop()` hält `_lock` und wartet bis zu 10 s auf den Prozess (`local_server.py:396-410`). Das ist im Shutdown-Worker akzeptabel, aber nicht im GUI-Thread. Der Aufruf beim Moduswechsel (`main_window.py:365`) muss ebenfalls ausgelagert oder in eine nicht-blockierende `stop_async()`-Variante überführt werden. Der Watchdog/`ensure_ready` darf währenddessen nicht parallel denselben Prozess starten; dafür braucht es einen Lifecycle-Status und eine klare Lock-/Join-Reihenfolge.

### 13.5 Timeouts und „keine Worker zurücklassen“

- Jeder Schritt hat ein eigenes Timeout. Ein Timeout wird geloggt und im Ergebnis gemeldet; die betroffene Referenz wird **nicht** freigegeben, solange der Thread/Prozess läuft.
- Python-Threads lassen sich nicht hart beenden. Für SAPI/Web-TTS ist Prozessisolation die einzige Möglichkeit, einen hängenden nativen Aufruf sicher zu beenden.
- QThreads dürfen nach einem Timeout nicht zerstört werden; die globale Referenz bleibt bis zum Prozessende.
- `os._exit` ist kein normales Shutdown-Werkzeug. Wenn es als Notfall verwendet wird, muss vorher ein klarer Fehlerzustand geloggt und die Konsequenz (kein geordneter COM-/CUDA-Abbau) akzeptiert werden.
- Der Coordinator darf nicht selbst im GUI-Thread auf `finished` warten; das Finish wird per Qt-Signal in den GUI-Thread gemarshallt.

### 13.6 Nebenwirkungen und Risiken

- **Verzögertes Schließen:** Das Fenster verschwindet sofort, der Prozess beendet sich erst nach den Schritten. Ein Fortschritts-Toast oder Tray-Hinweis ist sinnvoll.
- **Zweiter Close-Klick:** `_shutdown_started` verhindert einen zweiten Coordinator.
- **Tray-Verhalten:** Der X-Klick minimiert weiterhin ins Tray; nur der explizite Tray-Quit startet den Coordinator.
- **Blockierte Komponente:** Ein hängender Server/Thread kann den Abschluss über das Timeout hinaus verzögern. Dann bleibt der Prozess bewusst am Leben, statt einen laufenden QThread zu zerstören.
- **Datenverlust:** Nicht gesendete Web-Antworten, TTS-Queues und lokale Modellanfragen werden verworfen; das ist beim Beenden akzeptabel, muss aber dokumentiert sein.
- **Testbarkeit:** Der Coordinator braucht injizierbare Stop-Funktionen, damit er ohne echte Hardware und ohne PID 8264 getestet werden kann.

### 13.7 Testfokus (später, ohne Hardware)

- Fake-Komponenten mit unterschiedlichen Verzögerungen; `closeEvent` kehrt sofort zurück, GUI bleibt responsiv.
- Alle Stop-Funktionen werden genau einmal und in der definierten Reihenfolge aufgerufen.
- Ein Fake-Schritt überschreitet sein Timeout; `finished(False)` wird emittiert, keine QThread-Zerstörung, kein `os._exit`.
- Nach erfolgreichem Coordinator sind alle Fake-Threads beendet, Timer gestoppt und der lokale Server beendet.
- Kein Test in Job 4 ausgeführt; keine echte Jarvis-Instanz betroffen.

---

## 14. Abhängigkeiten zwischen den Reparaturen

| Reparatur | Setzt voraus | Blockiert / beeinflusst |
|---|---|---|
| F-01 Signalgrenze | keine | F-02, F-09 (Busy-State/Timer) |
| F-02 Timer im GUI | F-01 (gemeinsamer Ergebnis-/Done-Pfad) | F-09 (Timer-Stop) |
| F-03 Capture-Broker | OpenCode-Handoff für RTC/WebBridge | F-07, F-09 (Capture-Release) |
| F-04 SAPI-Owner | keine | F-08, F-09 |
| F-05 STT-Lock | keine | F-09 (STT-Worker-Stop), Web-/Voice-Latenz |
| F-06 Guardian-Stop | OpenCode-Handoff für Guardian | F-09 (Shutdown-Schritt) |
| F-07 WebBridge-Stop | OpenCode-Handoff, ggf. F-03 | F-09 (Web-Schritt), F-11 |
| F-08 TTS-Shutdown | F-04 | F-09 (TTS-Schritt) |
| F-09 Coordinator | F-03, F-06, F-07, F-08 | alle vorherigen Stop-APIs |

**Kritischer Pfad:** F-01/F-02 zuerst, dann F-05, F-04, F-08. F-03 und F-06/F-07 laufen nach dem OpenCode-Handoff; F-09 integriert sie am Ende. F-03 darf nicht gleichzeitig mit OpenCodes RTC-/WebBridge-Änderungen beginnen.

## 15. Zusammenfassung der Seiteneffekte und Risiken

| Bereich | Wahrscheinlicher Seiteneffekt | Gegenmaßnahme |
|---|---|---|
| Signalgrenze F-01 | Nachricht erscheint einen Tick später; doppelte Bubbles bei nicht entferntem Altcode | Alte Direktaufrufe vollständig entfernen; ein Ergebnis-Signal |
| Timer F-02 | Watchdog startet bei jedem Fastpath neu; verpasstes Done lässt Wake-Word stumm | Genau ein `finally`-Done; Timer nur im GUI; Shutdown-Stop |
| Capture F-03 | Höhere Latenz, zusätzliche Kopien, CPU-Last durch mehrere JPEG-Encoder | Latest-Frame-Slot, Clientlimit, Drosselung, ein Besitzerthread |
| SAPI F-04 | Serialisierte Ausgabe, längere Wartezeit, hängendes `runAndWait` | Fester Owner, Cancel vor Job, optional Subprozess |
| STT F-05 | Barge-In wartet hinter voller Transkription | RLock als Sofortfix, danach Prioritäts-Queue |
| Guardian F-06 | Neustart erst nach `finished`; Thread kann bei Hardware-Hänger länger leben | Referenz behalten, kein `terminate`, Timeout im Coordinator |
| WebBridge F-07 | Aktive Clients werden getrennt; Port muss neu bindbar sein | Server-Handle, `shutdown`/`server_close`, Peer-/Client-Registry |
| TTS-Shutdown F-08 | Sprache wird abgeschnitten; Join kann Timeout erreichen | Cancel + Sentinel + Join im Worker; kein `os._exit` |
| Coordinator F-09 | Fenster verschwindet vor Prozessende; Abschluss kann dauern | Fortschritt, Timeouts, keine GUI-Waits, kein stilles Hard-Exit |

## 16. Testmatrix und gemeinsame Abnahme

Alle Tests sind **Planung**, nicht ausgeführt. Sie verwenden Fakes und Loopback-Server; keine Kamera, kein Mikrofon, kein Audio, kein Zugriff auf PID 8264.

| Test | Deckt ab | Aufbau | Zentrale Assertion |
|---|---|---|---|
| T1 Fastpath-Signal | F-01 | Fake-`work` in Python-Thread, 1.000 Läufe | Slot läuft im GUI-Thread; keine direkte Widget-Erzeugung; keine doppelten Bubbles |
| T2 Timer-Lifecycle | F-02 | Zwei Fastpaths, Close während Watchdog | Timer nur im GUI-Thread; Deadline-Reset; kein `startTimer`-Cross-Thread |
| T3 Capture-Owner | F-03 | Fake-DXCAM mit Thread-ID/Barrier | Alle nativen Grabs aus genau einem Thread; keine parallelen Aufrufe |
| T4 Capture-Multi-Consumer | F-03 | Zwei WS-Clients, REST, RTC-Fake | Jeder erhält eine eigene Kopie; Broker bleibt responsiv; Frames werden gedroppt |
| T5 SAPI-Affinität | F-04 | Fake-pyttsx3 mit Thread-IDs | `init`, `save_to_file`, `runAndWait`, `stop` im selben Thread |
| T6 STT-Serialisierung | F-05 | Fake-Modell mit Barrier; zwei Threads | Nie zwei Modellaufrufe gleichzeitig; Reset exklusiv |
| T7 STT-Priorität | F-05 Queue-Ausbau | Full-Job hält Modell, Quick-Job wartet | Quick wird vor dem nächsten Full-Job bedient; kein Verhungern |
| T8 Guardian-Stop | F-06 | Fake-QThread mit langem Lauf | Referenz bleibt bis `finished`; kein zweiter Guardian; kein Qt-Fatal |
| T9 WebBridge-Lifecycle | F-07 | Fake-Agent, Loopback-Server, WS-Clients | Server/Peers/Clients gestoppt; Port wieder bindbar; Threads beendet |
| T10 TTS-Shutdown | F-08 | Fake-Synth blockiert/erfolgreich | Join oder sauberer Timeout; kein `os._exit`; kein neuer Job |
| T11 Shutdown-GUI | F-09 | Fake-Komponenten mit Delays | `closeEvent` kehrt sofort zurück; GUI bleibt responsiv; Reihenfolge korrekt |
| T12 Gesamt-Smoke | F-01-F-09 | Alle Fakes, ein Start-/Stop-Zyklus | Keine GUI-Verstöße, keine laufenden Worker, keine offenen Ports |

**Unbedingt gemeinsam testen:**

- F-01 + F-02 (ein gemeinsamer Fastpath-/Timer-Pfad).
- F-03 + F-07 + `/api/screen` + `/ws/screen` + RTC (ein Capture-/Consumer-Pfad).
- F-04 + F-08 (SAPI-Owner und TTS-Shutdown).
- F-05 + VoiceController + WebBridge-STT (gemeinsames Modell).
- F-06 + F-09 (Guardian-Timeout im Coordinator).
- F-07 + F-09 (Web-/RTC-Stop im Coordinator).
- F-03 + F-09 (Capture-Release erst nach Web/RTC).
- Alle neun Befunde im finalen Start-/Close-Smoke.

## 17. OpenCode-Handoff und Merge-Reihenfolge

1. **Keine parallelen Edits** an `web_bridge.py`, `rtc_screen.py` oder `system_guardian.py`, solange JOB 11.12 läuft.
2. Von OpenCode übernehmen: aktuelle `WebBridge`-Start-/Stop-API, RTC-Loop-/Peer-Struktur, Guardian-Stop-API und die aktuelle Capture-Anbindung.
3. F-01/F-02 zuerst als separaten, kleinen Patch vorbereiten; sie berühren keine der drei OpenCode-Dateien, aber `main_window.py` kann durch Web-Bridge-Start/-Close mitbetroffen sein.
4. F-05 als isolierten `voice/stt.py`-Patch vorbereiten; `web_bridge._voice_in_thread()` nur über die bestehende öffentliche API anbinden, nicht umbauen.
5. F-04/F-08 als TTS-Cluster vorbereiten; `main_window`-Close erst nach F-09 umstellen.
6. F-03/F-06/F-07 nach dem Handoff als gemeinsames Lifecycle-Cluster umsetzen.
7. F-09 zuletzt; der Coordinator ruft die dann stabilen Stop-APIs auf.
8. Nach jedem Cluster die Zeilenangaben gegen den aktuellen Stand prüfen; keine Patch-Anwendung auf Basis dieses Berichts ohne Re-Lookup.

## 18. Grenzen, Annahmen und Abschluss

- Die Analyse ist statisch. Es wurde kein Laufzeit-Repro und kein Crashdump ausgewertet; `0xC0000409` wird keinem bestimmten Thread fest zugeordnet.
- Es wurden keine Tests ausgeführt. Die Testmatrix beschreibt die spätere Abnahme.
- Es wurden keine Produktivdateien geändert, keine Pakete installiert und keine EXE gebaut.
- PID 8264 wurde nicht beendet, nicht verändert und nicht beeinflusst; Kamera, Mikrofon und Audio wurden nicht verwendet.
- Die Zeilennummern sind eine Momentaufnahme vom 2026-11-07. OpenCode kann sie durch parallele Änderungen verschieben.
- Der Plan ist eine technische Vorbereitung, keine Freigabe zur Implementierung. Die Umsetzung muss mit OpenCode abgestimmt und anschließend gegen die dann aktuelle Codebasis geprüft werden.

**Berichtspfad:** `D:\ki\opencode projekts\jarvis-app\jarvis-app\FREEBUFF_JOB_4_REPAIR_PLAN.md`

**Status:** Planung abgeschlossen. Keine Reparatur implementiert. Keine Produktivdatei geändert. Warten auf weitere Anweisungen.
