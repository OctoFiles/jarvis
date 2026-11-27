# FREEBUFF – JOB 3: Thread-Sicherheit und Shutdown-Analyse

**Projektpfad:** `D:\ki\opencode projekts\jarvis-app\jarvis-app`
**Berichtsdatum:** 2026-11-07
**Art:** unabhängige statische Code-Analyse
**Ergebnis:** keine Produktivdatei geändert, keine Reparatur implementiert, keine Pakete installiert, keine EXE gebaut, keine Kamera-/Mikrofon-/Audioaktion ausgeführt.
**Laufende Instanz:** PID 8264 wurde nicht beendet, nicht beeinflusst und nicht untersucht.

## 1. Auftrag und Abgrenzung

Gesucht wurden Ursachen für native Abstürze (`0xC0000409`, Access Violation) im Zusammenspiel von Qt, Hintergrund-Threads, DXCAM, Flask/Web-Bridge, STT und TTS. Die Analyse ist rein statisch. Es wurde kein Laufzeit-Repro erzeugt und kein Minidump ausgewertet. Damit sind konkrete Codefehler und ihre möglichen Crash-Pfade belegt; welcher Pfad den konkreten Absturz der laufenden EXE ausgelöst hat, bleibt offen.

Wichtig zur Einordnung:

- `0xC0000409` (`STATUS_STACK_BUFFER_OVERRUN`, oft als Fail-Fast/Abort sichtbar) kann durch Qt-`qFatal`, C++-Runtime-Fail-Fast oder eine native Bibliothek entstehen.
- Access Violation (`0xC0000005`) entsteht typischerweise durch ungültige Zeiger, Use-after-free oder Qt-Objektzugriffe aus dem falschen Thread.
- `0xC0000409` ist daher kein Beweis für einen bestimmten Verursacher. Die im Folgenden genannten Qt-, DXCAM-, COM- und Modell-Pfade sind plausible, teils nachgewiesene Codefehler, aber keine bewiesene Ursache des beobachteten Einzelabsturzes.

## 2. Vorgehen

Untersucht wurden insbesondere:

- `jarvis/gui/main_window.py` – Start, Schnellpfade, Signale, `closeEvent`, Tray-Quit
- `jarvis/gui/chat_widget.py` – tatsächliche Widget-Erzeugung im Chat
- `jarvis/tools/system_guardian.py` – QThread-Lebensdauer und Timeout
- `jarvis/gui/jarvis_hud.py` – HUD-Monitor und QThread-Lebensdauer
- `jarvis/bridge/rtc_screen.py` – DXCAM-Singleton, Producer, Frame-Puffer
- `jarvis/bridge/web_bridge.py` – Flask, Screenshot-Routen, WebRTC, Web-STT/TTS
- `jarvis/voice/stt.py` und `jarvis/voice/controller.py` – Whisper-Laden und Inferenz
- `jarvis/tts/engine.py` – TTS-Worker, Job-Threads, SAPI/COM
- `jarvis/gui/dynamic_bar/controller.py` – Qt-Signale, Volume-Threads, Shutdown
- `jarvis/utils/qt_bridge.py` – GUI-Thread-Marshalling
- `jarvis/ai/agent.py`, `jarvis/ai/local_server.py`, `jarvis/net/satellite_server.py` – angrenzende Worker- und Stop-Pfade

Die Zeilenangaben beziehen sich auf den aktuellen Stand der Arbeitskopie. Es gibt in diesem App-Verzeichnis kein Git-Repository; parallele Änderungen (z. B. durch OpenCode) können Zeilen verschieben.

## 3. Management Summary

Die höchsten Risiken liegen nicht in einem einzelnen exotischen Native-Aufruf, sondern in klaren Thread-Grenzverletzungen:

1. **Kritisch – GUI-Zugriff aus Schnellpfad-Workern:** `_run_fastpath_async()` und `_viewer_work()` rufen `ChatWidget.add_jarvis_message()` direkt aus Python-Worker-Threads auf. Diese Methode erzeugt QWidgets, QLabels und Layouts. Zusätzlich erzeugt und startet `_finish_fastpath()` aus diesen Workern einen `QTimer`. Das ist kein Qt-Queued-Connection-Pfad, sondern ein direkter Zugriff auf GUI-Objekte außerhalb des GUI-Threads. Dieser Befund ist im Code nachgewiesen und passt unmittelbar zu sporadischen Qt-Abstürzen.
2. **Kritisch – DXCAM-Singleton ohne Zugriffsserialisierung:** RTC-Producer, `/api/screen`, `/ws/screen` und Warmstart greifen über dieselbe `FastCapture`-Instanz ohne gemeinsamen Capture-Lock auf DXCAM zu. Die vorhandene Frame-Kopie schützt nur die Puffer-Lebensdauer, nicht die konkurrierenden DXCAM-Aufrufe.
3. **Hoch – TTS/COM-Affinität:** Ein SAPI-/pyttsx3-Engine-Objekt wird im ersten TTS-Job-Thread erzeugt und in späteren, jeweils neuen Threads wiederverwendet. COM-Objekte sind apartment-gebunden; der Lock serialisiert nur, er migriert das Objekt nicht.
4. **Hoch – Whisper-Inferenz ohne durchgängigen Lock:** `Transcriber._lock` schützt nur das Laden. VoiceController und Web-Bridge können denselben `_model` parallel inferieren; der CUDA-Fallback kann den `_model` zudem während einer laufenden Inferenz ersetzen.
5. **Hoch – QThread-Lebensdauer:** `SystemGuardian` und der HUD-Monitor geben nach einem Timeout ihre QThread-Referenz auf, obwohl der Thread weiterlaufen kann. Ein zerstörter, noch laufender QThread kann Qt-Fatal/Abort auslösen.
6. **Hoch – unvollständiger Shutdown:** `WebBridge.shutdown()` stoppt weder Flask noch RTC-Loop noch Peers und wird vom Hauptfenster gar nicht aufgerufen. TTS wird nicht gejoint; beendet wird mit `os._exit(0)`. Das ist ein unsauberer, crash-anfälliger Shutdown, aber nicht automatisch die Ursache des Ursprungsabsturzes.
7. **Hoch – blockierende Waits im GUI-Thread:** Beim Schließen können `voice.wait(2500)`, `stop_guardian()` (bis 6 s) und `stop_local_server()` (bis 10 s) nacheinander im GUI-Thread laufen. Die Oberfläche kann dadurch bis zu ca. 18,5 s einfrieren.

Positiv sind einige vorhandene Signalgrenzen: Webcam-Frames werden per Qt-Signal in den GUI-Thread gegeben, der Dynamic-Bar-Controller nutzt `eventPosted`, und der Qt-Bridge marshallt Aufrufe korrekt. Diese positiven Pfade werden in Abschnitt 6 ausdrücklich gewürdigt.

## 4. Befundübersicht

Legende: **N** = Codefehler im Quelltext nachgewiesen; **V** = native Absturzfolge plausibel, aber nicht reproduziert. Die Einstufung „kritisch/hoch“ bezieht sich auf Auswirkung plus Nachweisgrad, nicht auf einen bewiesenen Zusammenhang mit dem konkreten Ereignis.

| ID | Schweregrad | Nachweis | Bereich | Kurzbefund |
|---|---|---|---|---|
| F-01 | kritisch | N | Qt/GUI | Direkte Chat-Widget-Erzeugung aus Fastpath-Workern |
| F-02 | kritisch | N | Qt/GUI | `QTimer` wird in `_finish_fastpath()` aus Workern erzeugt/gestartet |
| F-03 | kritisch | N/V | DXCAM/RTC/Web | `FastCapture`-Singleton ohne Serialisierung, mehrere Producer |
| F-04 | hoch | N/V | TTS/COM | SAPI-Engine über mehrere Job-Threads hinweg wiederverwendet |
| F-05 | hoch | N/V | STT/Whisper | Inferenz und Modell-Reset ohne durchgängigen Lock |
| F-06 | hoch | N/V | QThread | Guardian-Timeout gibt laufenden QThread frei |
| F-07 | hoch | N | Web-Bridge | `shutdown()` stoppt Server/RTC nicht; kein Aufruf beim Close |
| F-08 | hoch | N | TTS/Shutdown | TTS-Worker wird nicht gejoint, danach `os._exit` |
| F-09 | hoch | N | GUI/Shutdown | Blockierende Waits bis ca. 18,5 s im GUI-Thread |
| F-10 | mittel | N/V | HUD/QThread | HUD-Monitor-Timeout mit Referenzverlust und möglicher Doppelung |
| F-11 | mittel | N/V | RTC/Shutdown | RTC-Loop und Peers werden nicht zentral beendet |
| F-12 | mittel | N | Dynamic Bar | Volume-Threads ohne Join, Posts nach Shutdown möglich |
| F-13 | mittel | N | Start/Shutdown | Web-/Satellitenstart als Daemon-Thread ohne Abbruchsignal |
| F-14 | niedrig | N | Web-Bridge | Unsynchronisierte Shared States und privates TTS-Lesen |
| F-15 | niedrig | N | TTS | Job-Timeout kann überlappende TTS-Threads erzeugen |
| F-16 | kein Befund | – | Importe | Keine zyklischen Importe gefunden |

## 5. Nachgewiesene Fehler und begründete Verdachtsfälle

### F-01 – Kritisch: GUI-Widgets werden aus Fastpath-Workern erzeugt (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/gui/main_window.py:2301-2323` – `_run_fastpath_async()`
- `jarvis/gui/main_window.py:2325-2363` – `_viewer_work()`
- `jarvis/gui/main_window.py:2365-2381` – `_finish_fastpath()`
- `jarvis/gui/chat_widget.py:207-213` – `ChatWidget.add_jarvis_message()`
- `jarvis/gui/chat_widget.py:419-448` – `ChatWidget._add_bubble()`

**Codebefund**

`_run_fastpath_async()` startet in `main_window.py:2323` einen echten Python-Thread (`threading.Thread`). In dessen `_runner()` steht:

```python
self.chat.add_jarvis_message(msg)   # main_window.py:2315
self._finish_fastpath()             # main_window.py:2321
```

`_viewer_work()` läuft ebenfalls als Worker-Thread und ruft in `main_window.py:2347` direkt `self.chat.add_jarvis_message(msg)` auf. `ChatWidget.add_jarvis_message()` ist keine reine Datenmethode: Sie ruft `_add_bubble()` auf, und dort werden `QWidget` (`chat_widget.py:424`), `QHBoxLayout` (`425`), `QLabel` (`429`, `466`), `HudFrame` (`438`, `442`) und weitere GUI-Objekte erzeugt und in Layouts eingefügt.

Der Kommentar in `main_window.py:2313-2314` behauptet, eine gebundene QObject-Methode werde von Qt automatisch in den GUI-Thread marshallt. Das ist für einen direkten Python-Methodenaufruf falsch. Automatisches Queuing gilt für Signal-Slot-Verbindungen mit Qt-Objekt-Kontext, nicht für `obj.method()` aus einem beliebigen Thread. Der korrekte Pfad existiert im selben Fenster bereits: `self.chat_jarvis.connect(self.chat.add_jarvis_message)` in `main_window.py:841`; ein `self.chat_jarvis.emit(msg)` aus dem Worker wäre eine Qt-Queued-Verbindung. Genau dieser Signalweg wird bei `_run_preset_fastpath()` (`main_window.py:2227`) und `_run_chain_fastpath()` (`main_window.py:2284`) verwendet.

**Crash-Mechanismus (Verdacht, nicht reproduziert)**

Qt-Widgets sind nicht thread-safe. Während der Worker eine Bubble in das Layout einfügt, kann der GUI-Thread gleichzeitig layouten, malen, Scrollbars aktualisieren oder das Widget zerstören. Das kann zu Qt-Warnungen, beschädigtem internen Zustand, Access Violation oder einem Qt-Fatal führen. Der Pfad ist besonders kritisch, weil er bei alltäglichen Befehlen (Discord, Suche, Medien, 3D-Viewer) auftritt und nicht nur beim Shutdown.

**Bewertung:** Codefehler nachgewiesen; native Absturzfolge plausibel, aber ohne Repro nicht bewiesen. **Schweregrad: kritisch.**

**Reparaturhinweis:** Im Worker ausschließlich `self.chat_jarvis.emit(msg)` verwenden. `_finish_fastpath()` darf ebenfalls nur ein Signal aussenden; die eigentliche GUI-Arbeit muss in einem Slot im GUI-Thread liegen. `self.chat.add_jarvis_message()` darf aus keinem Worker aufgerufen werden.

---

### F-02 – Kritisch: `QTimer` wird in `_finish_fastpath()` aus Workern erzeugt und gestartet (nachgewiesen)

**Betroffene Datei/Methode**

- `jarvis/gui/main_window.py:2365-2381` – `_finish_fastpath()`

**Aufrufer aus Workern**

- `main_window.py:2238` – `finally` in `_run_preset_fastpath().work`
- `main_window.py:2262` – `finally` in `_run_instant_tool().work`
- `main_window.py:2294` – `finally` in `_run_chain_fastpath().work`
- `main_window.py:2321` – `_run_fastpath_async()._runner`
- `main_window.py:2363` – `_viewer_work()`

**Codebefund**

```python
self.fastpath_done.emit()                       # 2375, sicher
if getattr(self, "_fp_watch_timer", None) is None:
    self._fp_watch_timer = QTimer(self)         # 2377, ggf. im Worker
    self._fp_watch_timer.timeout.connect(self._poll_fp_watch)
self._fp_watch_deadline = time.time() + 27.0
self._fp_watch_timer.start(100)                 # 2381, ggf. im Worker
```

Die ersten vier Aufrufer laufen in Worker-Threads. Dadurch kann `QTimer(self)` im Worker erzeugt werden, obwohl `self` (das `QMainWindow`) dem GUI-Thread gehört. Der Timer hat dann keine Affinität zum GUI-Thread und keinen laufenden Qt-Event-Loop in seinem Erzeugerthread. Wird der Timer später aus dem GUI-Thread gestartet oder zerstört, meldet Qt typischerweise `QObject::startTimer: Timers cannot be started from another thread`; je nach Lebensdauer und Zerstörungsreihenfolge kann daraus ein Qt-Fatal werden.

Selbst wenn der Timer zuvor im GUI-Thread angelegt wurde, bleibt `start(100)` aus einem Worker ein Cross-Thread-Zugriff auf ein GUI-affines QObject. Zusätzlich kann der Timer im Worker gar nicht feuern. Die funktionale Folge ist ebenfalls relevant: `_poll_fp_watch()` ruft `voice.notify_answer_finished()` auf; bleibt der Timer aus, bleibt das Wake-Word stummgeschaltet.

**Bewertung:** Codefehler nachgewiesen; Qt-Fatal/Absturz plausibel. **Schweregrad: kritisch.**

**Reparaturhinweis:** Den Timer ausschließlich im GUI-Thread anlegen (z. B. in `__init__` oder `_connect_signals`). Aus Workern nur `fastpath_done.emit()` senden; ein GUI-Slot startet den Timer. Keine `QTimer`-Erzeugung und kein `start()` aus einem Worker.

---

### F-03 – Kritisch: `FastCapture`-Singleton wird ohne Serialisierung von mehreren Threads benutzt (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/bridge/rtc_screen.py:64-100` – `FastCapture` (Singleton)
- `jarvis/bridge/rtc_screen.py:178-186` – `_start_outs()`
- `jarvis/bridge/rtc_screen.py:188-196` – `release()`
- `jarvis/bridge/rtc_screen.py:198-205` – `grab_full_rgb()`
- `jarvis/bridge/rtc_screen.py:208-212` – Frame-Kopie
- `jarvis/bridge/rtc_screen.py:388-394` – `ScreenVideoTrack._producer_loop()`
- `jarvis/bridge/rtc_screen.py:409-412` – `ScreenVideoTrack.stop()`
- `jarvis/bridge/rtc_screen.py:437-446` – `_next_frame()`
- `jarvis/bridge/web_bridge.py:405-420` – `_capture_screen_jpeg()`
- `jarvis/bridge/web_bridge.py:869-873` – Warmstart
- `jarvis/bridge/web_bridge.py:938-943` – `/api/screen`
- `jarvis/bridge/web_bridge.py:1418-1421` – `/ws/screen`

**Codebefund**

`FastCapture` ist ein Singleton und kapselt die DXCAM-Ausgabeobjekte in `_outs`. `_start_outs()` legt die Ausgaben an; `grab_full_rgb()` greift ohne Lock auf `_outs` und `get_latest_frame()` zu. Es gibt keinen gemeinsamen Capture-Lock und keine einzelne Besitzer-Queue. Gleichzeitig können folgende Threads auf dieselbe Instanz zugreifen:

- der RTC-Producer (`rtc_screen.py:388-394`, ca. alle 15 ms)
- der erste-Frame-Pfad (`rtc_screen.py:437-446`)
- `/api/screen` aus einem Flask-Thread (`web_bridge.py:938-943`)
- jeder `/ws/screen`-Client über einen eigenen `ScreenVideoTrack`-Producer (`web_bridge.py:1418-1421`)
- der Warmstart (`web_bridge.py:869-873`)

Die vorhandene Kopie `frame = np.array(frame, copy=True)` in `rtc_screen.py:208-212` ist korrekt und behebt das frühere Problem, dass ein DXCAM-Ringpuffer nach dem nächsten Frame ungültig wird. Sie serialisiert aber nicht die Aufrufe auf dem DXCAM-Objekt selbst. Mehrere Producer und Flask-Threads können gleichzeitig `get_latest_frame()` auf denselben nativen Ausgaben aufrufen. Ob DXCAM das intern absichert, ist aus dem Code nicht garantiert; der Code verlässt sich darauf, ohne Lock.

`FastCapture.release()` ist definiert, im untersuchten Code aber ohne Aufrufer. Die DXCAM-Objekte werden daher nicht geordnet freigegeben.

**Crash-Mechanismus (Verdacht, nicht reproduziert)**

Konkurrierende native Capture-Aufrufe können internen Zustand (Gerätehandle, Frame-Puffer, Duplikationsobjekt) gleichzeitig verändern. Das kann zu einer Access Violation, einem Heap-Fehler oder einem Treiber-/COM-Fehler führen. Der Pfad passt zu einem sporadischen Absturz, der eher bei aktiver Web-/RTC-Nutzung auftritt. Ein Repro mit echter Bildschirmaufnahme wurde gemäß Auftrag nicht durchgeführt.

**Bewertung:** Fehlende Serialisierung nachgewiesen; konkrete native Crash-Folge plausibel, aber nicht bewiesen. **Schweregrad: kritisch.**

**Reparaturhinweis:** Einen einzigen Capture-Besitzerthread einführen. Alle DXCAM-Aufrufe (Start, Grab, Release) laufen nur dort; RTC und Web konsumieren einen thread-sicheren Latest-Frame-Slot. Kein direkter DXCAM-Zugriff aus Flask- oder RTC-Threads. Referenzzählung für RTC-Clients und ein definierter `release()`-Pfad beim Shutdown.

---

### F-04 – Hoch: SAPI-/pyttsx3-Engine wird über mehrere Job-Threads hinweg benutzt (nachgewiesen, Crash Verdacht)

**Betroffene Datei/Methoden**

- `jarvis/tts/engine.py:54-57` – `_sapi_engine`, `_sapi_lock`, TTS-Worker
- `jarvis/tts/engine.py:156-173` – `stop()` / `shutdown()` ohne Join
- `jarvis/tts/engine.py:176-219` – `_run()` und `_job()`
- `jarvis/tts/engine.py:355-371` – SAPI-Erzeugung/-Nutzung
- `jarvis/gui/main_window.py:2939-2940` – `tts.shutdown()`
- `jarvis/gui/main_window.py:2978` – `os._exit(0)`

**Codebefund**

Der TTS-Worker verarbeitet Aufträge aus einer Queue. Für jede Äußerung wird in `_job()` ein neuer Thread gestartet (`engine.py:193`). Das SAPI-Engine-Objekt `_sapi_engine` wird beim ersten Job erzeugt und in späteren Jobs wiederverwendet; `_sapi_lock` serialisiert die Aufrufe, sorgt aber nicht dafür, dass das COM-Objekt im selben Apartment wie der aufrufende Thread lebt.

COM-/SAPI-Objekte sind in der Regel apartment-gebunden. Wird ein in Thread A erzeugtes Objekt aus Thread B aufgerufen, ist das je nach Marshaller entweder ein Fehler oder ein undefinierter Zugriff. Ein Lock verhindert nur Parallelität, keine Thread-Affinität. Da pro Äußerung ein neuer Thread entsteht, ist die Wahrscheinlichkeit hoch, dass das Objekt nach dem ersten Job aus einem anderen Thread benutzt wird.

**Crash-Mechanismus (Verdacht, nicht reproduziert)**

Ein COM-Apartment-Verstoß kann zu einem native Access Violation oder einem Fail-Fast in `comtypes`/SAPI führen. Zusätzlich kann `shutdown()` den Worker nicht joinen (`engine.py:171-173`); ein laufender `runAndWait()`-Aufruf wird beim harten `os._exit(0)` abgeschnitten. Das ist ein separater Shutdown-Pfad, verstärkt aber die Wahrscheinlichkeit eines Absturzes in einer nativen Audio-API.

**Bewertung:** Objekt-Wiederverwendung über Threads nachgewiesen; COM-Crash plausibel, nicht reproduziert. **Schweregrad: hoch.**

**Reparaturhinweis:** Einen dauerhaften TTS-Thread als alleinigen Besitzer der SAPI-/pyttsx3-Engine verwenden; alle Jobs laufen in diesem Thread. Alternativ pro Thread eine eigene Engine mit korrektem `CoInitialize`/`CoUninitialize` erzeugen. `shutdown()` muss die Queue schließen, den Worker joinen und die Engine im Besitzerthread freigeben. Kein `os._exit`, solange native TTS-Aufrufe laufen.

---

### F-05 – Hoch: Whisper-Inferenz und Modell-Reset sind nicht durchgängig gelockt (nachgewiesen, Crash Verdacht)

**Betroffene Dateien/Methoden**

- `jarvis/voice/stt.py:325-338` – `_lock` und `ensure_loaded()`
- `jarvis/voice/stt.py:417-427` – `transcribe()`
- `jarvis/voice/stt.py:429-442` – `transcribe_file()`
- `jarvis/voice/stt.py:485-505` – CUDA-Fallback / Modell-Reset
- `jarvis/voice/stt.py:507-528` – `_run_transcribe()`
- `jarvis/voice/controller.py:603` – `_quick_transcribe()`
- `jarvis/voice/controller.py:831-842` – `_transcribe()`
- `jarvis/gui/main_window.py:169-175` – gemeinsamer `Transcriber`
- `jarvis/bridge/web_bridge.py:1663-1669` – Web-STT nutzt denselben Transcriber

**Codebefund**

`Transcriber._lock` wird in `ensure_loaded()` verwendet, um das Laden zu schützen. Die eigentliche Inferenz in `transcribe()` (`stt.py:417-427`), `transcribe_file()` (`429-442`) und `_run_transcribe()` (`507-528`) läuft außerhalb dieses Locks. Der VoiceController und die Web-Bridge greifen auf dieselbe `Transcriber`-Instanz aus `MainWindow` zu (`main_window.py:169-175`, `web_bridge.py:1663-1669`). Die Web-Bridge startet pro Upload einen eigenen Thread (`_voice_in_thread`), mehrere Web-Anfragen können also parallel inferieren.

Zusätzlich kann `ensure_loaded()` bei einem CUDA-Fehler den `_model` ersetzen oder auf CPU neu laden (`stt.py:485-505`). Passiert das, während eine andere Inferenz den alten `_model` benutzt, ist ein Use-after-free bzw. ein Zugriff auf ein freigegebenes CTranslate2-/CUDA-Objekt möglich.

**Crash-Mechanismus (Verdacht, nicht reproduziert)**

CTranslate2-/CUDA-Inferenz ist nicht dafür ausgelegt, dass mehrere Threads denselben Modell-/Session-Zustand gleichzeitig verändern. Ein Modell-Reset während einer laufenden Transkription ist ein besonders klarer nativer Race. Folgen können Access Violation, CUDA-Fehler mit anschließendem Fail-Fast oder ein beschädigter Heap sein.

**Bewertung:** Fehlender Inferenz-Lock und Reset-Race nachgewiesen; native Crash-Folge plausibel. **Schweregrad: hoch.**

**Reparaturhinweis:** Einen Inferenz-Lock um den gesamten Transcribe-Aufruf einschließlich Generator-Iteration legen, oder eine dedizierte STT-Queue mit einem Besitzerthread verwenden. Modell-Reset nur bei exklusivem Zugriff. Für Web und Voice entweder dieselbe Queue oder getrennte Modellinstanzen nutzen; nicht denselben `_model` parallel transkribieren.

---

### F-06 – Hoch: Guardian-Timeout gibt einen möglicherweise noch laufenden QThread frei (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/tools/system_guardian.py:94-100` – `SystemGuardian(QThread)`
- `jarvis/tools/system_guardian.py:220-238` – Start und Stop mit Timeout
- `jarvis/tools/system_guardian.py:262-267` – `_guardian = None` nach Timeout
- `jarvis/gui/main_window.py:2919` – Neustart nach Einstellungsänderung
- `jarvis/gui/main_window.py:2960-2962` – Stop im `closeEvent`

**Codebefund**

`stop_guardian()` ruft `wait(6000)` auf und setzt anschließend `_guardian = None`, wenn der Thread nicht rechtzeitig fertig wurde. Der QThread hat keinen Parent, der ihn am Leben hält. Die einzige Referenz kann damit verloren gehen, obwohl der Thread noch in `run()` steckt. Wird das Python-/Qt-Objekt danach freigegeben, kann der QThread-Destruktor bei laufendem Thread mit `QThread: Destroyed while thread is still running` terminieren; das ist ein Qt-Fatal und endet häufig als Fail-Fast/Abort.

Zusätzlich kann `_start_guardian_watch()` später einen neuen Guardian starten, weil `_guardian` inzwischen `None` ist. Der alte Thread läuft dann weiter und es gibt zwei Guardian-Instanzen. Das ist zugleich ein Fall von doppelter Hintergrunddienst-Initialisierung.

**Bewertung:** Reference-Drop und mögliche QThread-Zerstörung sind im Code nachgewiesen; ob der Guardian beim konkreten Absturz betroffen war, ist nicht bewiesen. **Schweregrad: hoch.**

**Reparaturhinweis:** Die QThread-Referenz nach einem Timeout behalten, bis `finished` eintritt. Den Thread nicht aus dem GUI-Thread heraus zerstören; `quit()`/Interruption setzen, `finished` mit `deleteLater` verbinden und bei Bedarf im Hintergrund auf das Ende warten. Kein `_guardian = None`, solange `isRunning()` true ist.

---

### F-07 – Hoch: `WebBridge.shutdown()` stoppt den Webdienst nicht; der Close-Pfad ruft ihn nicht auf (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/bridge/web_bridge.py:222-254` – `start()` und Daemon-Thread
- `jarvis/bridge/web_bridge.py:266-276` – `shutdown()`
- `jarvis/bridge/web_bridge.py:389-400` – Flask-Start
- `jarvis/bridge/web_bridge.py:60-68` – globaler RTC-Loop
- `jarvis/bridge/web_bridge.py:1341-1407` – RTC-Peers
- `jarvis/gui/main_window.py:188-199` – Web-Bridge-Start
- `jarvis/gui/main_window.py:284-290` – `_start_web_bridge()`
- `jarvis/gui/main_window.py:661-716` – Tray-Quit
- `jarvis/gui/main_window.py:2924-2978` – `closeEvent`

**Codebefund**

`WebBridge.shutdown()` trennt lediglich Signale und den Provider und setzt `_started = False`. Es gibt keinen Aufruf von `server.shutdown()`, kein Stoppen des RTC-Loops, kein Schließen der Peer-Verbindungen und kein Join des Web-Threads. Der Flask-Server läuft in einem Daemon-Thread mit `threaded=True`; `/ws/screen` und RTC-Threads können weiterlaufen.

Im Hauptfenster gibt es weder in `closeEvent` noch in `_quit_app` einen Aufruf von `self.webbridge.shutdown()`. Der Dienst wird daher bis zum harten `os._exit(0)` weiterbetrieben. Wird `shutdown()` doch einmal aufgerufen und danach erneut `start()`, ist `_started` bereits false, während der alte Thread noch lebt; ein zweiter Serverstart auf demselben Port ist möglich.

**Crash-Mechanismus (Verdacht)**

Beim Prozessende können Flask-Threads, WebSocket-Handler, RTC-Peers und DXCAM-Producer gleichzeitig in nativen Bibliotheken laufen, während Qt und die Python-Laufzeit bereits heruntergefahren werden. Das ist ein klassischer unsauberer Shutdown und kann einen ohnehin vorhandenen nativen Race verstärken. `os._exit` selbst ist eher ein abruptes Beenden als die Ursache einer Access Violation; der fehlende Stop ist trotzdem ein hochprioritärer Lifecycle-Fehler.

**Bewertung:** Lifecycle-Fehler nachgewiesen; konkrete Absturzfolge nicht bewiesen. **Schweregrad: hoch.**

**Reparaturhinweis:** `WebBridge.stop()` implementieren: Annahme verhindern, Flask/Werkzeug sauber beenden, WebSocket- und RTC-Peers schließen, RTC-Loop stoppen, Threads mit Timeout joinen. Diesen Stop vor `os._exit` aufrufen und den Close-Pfad idempotent machen.

---

### F-08 – Hoch: TTS-Worker wird beim Shutdown nicht gejoint (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/tts/engine.py:54-57` – TTS-Workerthread
- `jarvis/tts/engine.py:156-173` – `stop()`/`shutdown()`
- `jarvis/tts/engine.py:176-219` – Worker- und Job-Threads
- `jarvis/gui/main_window.py:2939-2940` – `tts.shutdown()`
- `jarvis/gui/main_window.py:2978` – `os._exit(0)`

**Codebefund**

`shutdown()` setzt ein Stop-Flag und legt ein `None` in die Queue, wartet aber nicht auf den Worker und nicht auf einen laufenden `_job`-Thread. Beide Threads sind daemonisiert. Das Hauptfenster ruft `shutdown()` auf und beendet den Prozess unmittelbar danach mit `os._exit(0)`. Ein laufendes `pyttsx3`-/SAPI-`runAndWait()` oder eine Audio-API kann dadurch mitten im nativen Aufruf abgeschnitten werden.

**Bewertung:** Fehlender Join nachgewiesen. Ob daraus ein Access Violation entsteht, ist nicht reproduziert; der Shutdown ist jedoch klar unsicher. **Schweregrad: hoch.**

**Reparaturhinweis:** Stop-Flag setzen, Queue mit Sentinel schließen, Worker und aktuellen Job mit Timeout joinen, Engine im Besitzerthread freigeben. Erst danach den Prozess regulär beenden; kein `os._exit` als Standardpfad.

---

### F-09 – Hoch: Blockierende Waits im GUI-Thread können den Shutdown bis ca. 18,5 s einfrieren (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/gui/main_window.py:2934-2936` – `voice.stop()` und `voice.wait(2500)`
- `jarvis/gui/main_window.py:2960-2962` – `stop_guardian()` (intern `wait(6000)`)
- `jarvis/gui/main_window.py:2969-2972` – `stop_local_server()` (intern `wait(10)`)
- `jarvis/gui/main_window.py:365` – `stop_local_server()` auch beim Moduswechsel im GUI-Thread
- `jarvis/tools/system_guardian.py:228` – `wait(6000)`
- `jarvis/ai/local_server.py:396-410` – `process.wait(10)` und Kill-Fallback
- `jarvis/voice/controller.py:285-286` – `stop_listening()` setzt nur `_enabled = False`

**Codebefund**

`QThread.wait()` und `subprocess.wait()` blockieren den aufrufenden Thread. Im `closeEvent` werden sie nacheinander aus dem GUI-Thread aufgerufen. Die Obergrenzen summieren sich auf 2,5 s + 6 s + 10 s = 18,5 s; der HUD-Monitor kann zusätzlich bis 1 s warten. In dieser Zeit kann das Fenster nicht neu zeichnen, nicht auf Windows-Nachrichten reagieren und keinen sauberen Qt-Shutdown ausführen.

`VoiceController.stop()` setzt nur `_enabled = False`; es gibt kein `requestInterruption()` und keinen Abbruch einer laufenden Whisper-Inferenz. Der 2,5-s-Wait kann daher regelmäßig in einen Timeout laufen, gerade wenn STT beschäftigt ist. `stop_local_server()` kann bei einem hängenden lokalen Modellserver die vollen 10 s warten und ihn danach hart killen.

**Bewertung:** Blockierung nachgewiesen. Das ist primär ein Freeze-/Shutdown-Problem, kann aber indirekt native Races verstärken, weil während des Blockierens weitere Threads weiterlaufen. **Schweregrad: hoch.**

**Reparaturhinweis:** Shutdown asynchron in einem Worker organisieren, Fenster vorher ausblenden/deaktivieren und den Abschluss per Signal melden. `wait()` nicht im GUI-Thread. Voice-Interruption und lokalen Serverstop mit kurzen, nicht-blockierenden Fristen versehen; Notfall-Kill nur als letzte Maßnahme.

---

### F-10 – Mittel: HUD-Monitor hat dasselbe QThread-Timeout-Muster wie der Guardian (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/gui/jarvis_hud.py:45-74` – `SystemMonitor`/`stop()`
- `jarvis/gui/jarvis_hud.py:178-195` – `_dispose_monitor()`
- `jarvis/gui/jarvis_hud.py:361-365` – Neustart des Monitors
- `jarvis/gui/main_window.py:2952` – HUD-Deaktivierung im Close

**Codebefund**

`SystemMonitor.stop()` wartet nur 1000 ms. Danach setzt `_dispose_monitor()` die Referenz auf `None`, auch wenn der QThread noch läuft. Beim erneuten Anzeigen kann ein neuer Monitor angelegt werden, während der alte Thread weiterläuft. Damit existieren zwei HUD-Monitor-Threads und ein QThread ohne stabile Referenz. Das ist strukturell derselbe Fehler wie F-06, nur mit kürzerem Timeout und geringerer Wahrscheinlichkeit, weil die Monitorarbeit meist schnell endet.

Zusätzlich sind im `SystemMonitor.run()` einige `psutil`-Aufrufe nicht vollständig gekapselt. Eine unerwartete Exception beendet den Thread; das ist kein nativer Crash, aber ein stiller Ausfall der Anzeige.

**Bewertung:** Referenzverlust nachgewiesen; Qt-Fatal möglich. **Schweregrad: mittel.**

**Reparaturhinweis:** Monitorreferenz bis `finished` behalten, `deleteLater` verwenden, Neustart nur nach bestätigtem Thread-Ende. Kein `None`-Setzen nach bloßem Timeout.

---

### F-11 – Mittel: RTC-Loop und Peers werden nicht zentral beendet (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/bridge/web_bridge.py:60-68` – globaler `_rtc_loop`
- `jarvis/bridge/web_bridge.py:1341-1407` – RTC-Peers und `close()`
- `jarvis/bridge/rtc_screen.py:409-412` – `ScreenVideoTrack.stop()`
- `jarvis/bridge/web_bridge.py:1418-1421` – `/ws/screen`

**Codebefund**

Der globale RTC-Event-Loop wird einmal als Daemon-Thread gestartet und nie beendet. Einzelne Peers werden in `close()` geschlossen, es gibt aber keine zentrale Registry, die beim Shutdown alle Peers, WebSocket-Tracks und Capture-Producer stoppt. `ScreenVideoTrack.stop()` joint den Producer nur 1000 ms; bei einem blockierten Encoder/Netzwerk kann der Thread weiterlaufen. Da `FastCapture.release()` nicht aufgerufen wird, bleibt auch der DXCAM-Zustand bis zum Prozessende bestehen.

**Bewertung:** Lifecycle-Lücke nachgewiesen; native Folge nur im Zusammenspiel mit F-03/F-07 plausibel. **Schweregrad: mittel.**

**Reparaturhinweis:** Peers und Tracks in einer Registry führen, beim Stop alle schließen, Producer joinen und den RTC-Loop sauber beenden. Capture erst freigeben, wenn der letzte Consumer fertig ist.

---

### F-12 – Mittel: Dynamic-Bar-Volume-Threads werden nicht gejoint; Posts nach Shutdown möglich (nachgewiesen)

**Betroffene Datei/Methoden**

- `jarvis/gui/dynamic_bar/controller.py:153-157` – thread-sicheres `post()` über `eventPosted`
- `jarvis/gui/dynamic_bar/controller.py:478-500` – Volume-Thread pro Intervall
- `jarvis/gui/dynamic_bar/controller.py:625-637` – `shutdown()`

**Codebefund**

Der Dynamic-Bar-Controller macht die wichtigste Sache richtig: `post()` wird nicht direkt aus Fremdthreads auf Widgets angewendet, sondern über ein Qt-Signal (`eventPosted`) in den GUI-Thread gegeben. Es wurde kein direkter GUI-Thread-Verstoß in diesem Controller gefunden.

Trotzdem startet `_volume_watch` bei jedem Intervall einen neuen Thread für die Systemlautstärke. Wenn ein solcher Aufruf länger als das Intervall blockiert, überlappen mehrere Volume-Threads. `shutdown()` beendet den Controller, joint diese Threads aber nicht. Ein danach noch laufender Thread kann ein `post()` auslösen; das Signal geht an ein bereits zerstörtes QObject und wird von Qt verworfen. Das ist meist nur ein Log-/Zustandsproblem, kann aber in Kombination mit dem restlichen Shutdown unschön werden.

**Bewertung:** Kein direkter Qt-Verstoß, aber unvollständiger Thread-Lifecycle. **Schweregrad: mittel.**

**Reparaturhinweis:** Volume-Abfrage über einen einzelnen Worker oder einen `QThreadPool` mit Generationen-/Stop-Flag; `shutdown()` setzt zuerst ein `_closed`-Flag, stoppt den Timer und joint bzw. invalidiert laufende Abfragen.

---

### F-13 – Mittel: Web- und Satellitenstart laufen als Daemon-Threads ohne Abbruchsignal (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/gui/main_window.py:188-199` – `_start_web_bridge()` mit Start-Thread
- `jarvis/gui/main_window.py:201-212` – Satellitenstart
- `jarvis/net/satellite_server.py:119-147` – `shutdown()`

**Codebefund**

Die Web-Bridge wird in einem Hintergrundthread erzeugt und gestartet, damit der GUI-Start nicht blockiert. Wird das Fenster in dieser Phase geschlossen, gibt es kein `_closing`-/Cancellation-Signal. Der Start-Thread kann danach noch `self.webbridge` setzen und den Dienst starten, obwohl der Close-Pfad bereits läuft. Beim Satelliten gilt dasselbe Muster; `shutdown()` setzt ein Stop-Event, joint den Uvicorn-Thread aber nicht.

**Bewertung:** Lifecycle-Race nachgewiesen; konkrete native Folge nicht bewiesen. **Schweregrad: mittel.**

**Reparaturhinweis:** Vor dem Start ein `_closing`-Event prüfen, den Start abbrechen können und beim Close auf das Ende des Start-Threads warten (mit Timeout). Den Server erst nach erfolgreichem Start als aktiv markieren.

---

### F-14 – Niedrig: Einzelne Web-Bridge-Zustände sind unsynchronisiert (nachgewiesen)

**Betroffene Dateien/Methoden**

- `jarvis/bridge/web_bridge.py:1460-1476` – `_speak()`/`_speak_blocking()`
- `jarvis/bridge/web_bridge.py:1663-1684` – `_voice_in_thread()` und `_web_pending`
- `jarvis/bridge/web_bridge.py:590-595` – `_on_camframe()`

**Codebefund**

`_web_pending` und einige TTS-Zustände werden aus Web- und Agenten-Threads gelesen/gesetzt, ohne einen gemeinsamen Lock. `_speak_blocking()` liest private TTS-Felder, während der TTS-Worker sie verändert. Das kann zu falscher Zuordnung einer Antwort, doppelter Ausgabe oder einem veralteten Zustand führen. Ein direkter nativer Crash ist daraus nicht ableitbar; die Events-/Session-Locks der Web-Bridge sind positiv zu erwähnen.

**Bewertung:** Race mit funktionalen Folgen, kein belegter Crash-Pfad. **Schweregrad: niedrig.**

**Reparaturhinweis:** Shared States unter einem Lock oder in einem Queue-/Snapshot-Modell führen; TTS-Status nur über eine öffentliche, thread-sichere API abfragen.

---

### F-15 – Niedrig: TTS-Job-Timeout kann überlappende TTS-Threads erzeugen (nachgewiesen)

**Betroffene Datei/Methoden**

- `jarvis/tts/engine.py:176-219` – Worker-Loop und `_job()`
- `jarvis/tts/engine.py:193` – neuer Thread pro Äußerung

**Codebefund**

Der TTS-Worker wartet mit einem Timeout auf einen Job und startet für jede Äußerung einen neuen Thread. Läuft ein Job in den Timeout, kann der nächste Job starten, während der alte Thread noch in einer nativen Audio-API steckt. Der `_sapi_lock` serialisiert zwar den SAPI-Zugriff, verhindert aber nicht, dass mehrere Job-Threads und native Aufrufe parallel existieren. In Kombination mit F-04/F-08 erhöht das die Unsicherheit beim Beenden.

**Bewertung:** Überlappung nachgewiesen; native Folge nur als Verdacht. **Schweregrad: niedrig.**

**Reparaturhinweis:** Keine neuen Jobs starten, solange der vorherige Job nicht beendet ist; Timeout nur mit echtem Abbruch und Join, nicht durch bloßes Weiterlaufenlassen.

---

### F-16 – Kein Befund: keine zyklischen Importe gefunden

Die untersuchten Module vermeiden harte Zyklen durch lokale Imports (z. B. `hardware` im Guardian, `thought_parser` im TTS, `threed_viewer` im Viewer-Pfad). Es wurde kein Importzyklus gefunden, der einen Start- oder Shutdown-Fehler erklären würde. Das schließt Laufzeitprobleme durch Modulinitialisierung nicht aus, ist aber kein Schwerpunkt dieser Analyse.

---

## 6. Positive Befunde und korrekte Thread-Grenzen

Die folgenden Pfade sind ausdrücklich nicht als Fehler zu werten:

1. **Chat-Signale:** `chat_system.connect(self._on_chat_system)` und `chat_jarvis.connect(self.chat.add_jarvis_message)` in `main_window.py:840-841` sind echte Qt-Signalverbindungen mit QObject-Empfänger. Sie werden aus Workern korrekt in den GUI-Thread marshallt. Der direkte Aufruf in F-01 umgeht genau diesen Mechanismus.
2. **Webcam:** `WebBridge._on_camframe()` (`web_bridge.py:590-595`) ruft `win.on_webcam_frame(jpeg)` auf; diese Methode emittiert in `main_window.py:1501-1507` nur ein Qt-Signal. Die eigentliche Anzeige läuft über `_show_webcam_frame()` im GUI-Thread. Das ist korrekt.
3. **Dynamic Bar:** `DynamicBarController.post()` (`controller.py:153-157`) verwendet `eventPosted`; die Widget-Arbeit bleibt im GUI-Thread. Kein direkter Widget-Zugriff aus dem Volume-Thread gefunden.
4. **Qt-Bridge:** `jarvis/utils/qt_bridge.py:31-50` und `101-121` marshallt Aufrufe per Signal/`QTimer.singleShot` in den GUI-Thread. Der Worker blockiert bei `run_on_gui_thread()` zwar bis zu 2 s, aber der eigentliche Widget-Zugriff erfolgt im GUI-Thread.
5. **Agent:** `Agent` startet Worker-Threads (`agent.py:395-396`) und kommuniziert über Signale (`423-429`) mit dem GUI-Thread. In den untersuchten Pfaden wurde kein direkter Widget-Zugriff aus dem Agenten-Thread gefunden.
6. **Frame-Kopie:** `rtc_screen.py:208-212` kopiert den DXCAM-Frame. Das ist ein korrekter Lifetime-Fix und sollte erhalten bleiben; er löst nur F-03 nicht.
7. **Web-TTS-Isolation:** Die Web-Bridge startet TTS in einem Subprozess (`web_bridge.py:1463-1464`). Das isoliert die native TTS-Bibliothek vom Flask-Prozess und ist ein sinnvoller Schutz.
8. **Guardian ohne `terminate()`:** `system_guardian.py:229-233` beendet den Thread nicht hart. Das ist richtig; das Problem ist der Referenzverlust nach dem Timeout, nicht das fehlende `terminate()`.
9. **Exceptions:** Die meisten Worker-Loops (Agent, RTC, Web-Routen, TTS-Jobs) fangen Exceptions und loggen sie. Ein unhandled Exception-Pfad bleibt in `_run_fastpath_async()`/`_viewer_work()` nach dem direkten Chat-Aufruf und in einzelnen `psutil`-Aufrufen des HUD-Monitors.

---

## 7. Shutdown-Zeitleiste und Lifecycle-Analyse

### 7.1 `closeEvent` (`main_window.py:2924-2978`)

| Reihenfolge | Aktion | Zeile | Blockiert GUI? | Risiko |
|---|---|---|---|---|
| 1 | Dynamic-Bar-Controller herunterfahren | 2932-2934 | kurz | Volume-Threads laufen ggf. weiter (F-12) |
| 2 | `voice.stop()` | 2935 | nein | setzt nur `_enabled=False` |
| 3 | `voice.wait(2500)` | 2936 | **ja, bis 2,5 s** | Timeout bei laufender STT (F-09) |
| 4 | `tts.shutdown()` | 2939-2940 | nein | kein Join, native TTS kann weiterlaufen (F-08) |
| 5 | `satellite.shutdown()` | 2946 | kurz | Uvicorn-Thread wird nicht gejoint (F-13) |
| 6 | HUD deaktivieren | 2952 | ggf. bis 1 s | Monitor-Timeout/Referenzverlust (F-10) |
| 7 | 3D-Viewer schließen | 2957 | kurz | externer Server/Browser, nicht Qt |
| 8 | `stop_guardian()` | 2960-2962 | **ja, bis 6 s** | QThread-Referenzverlust (F-06) |
| 9 | `stop_local_server()` | 2969-2972 | **ja, bis 10 s** | Prozess-Wait/Kill im GUI-Thread (F-09) |
| 10 | `event.accept()` | 2977 | nein | keine echte Qt-Aufräumphase |
| 11 | `os._exit(0)` | 2978 | nein | harter Prozessabbruch |

Der Tray-Quit in `_quit_app()` (`main_window.py:661-716`) folgt demselben Muster und endet ebenfalls in `os._exit(0)` (`716`). In keinem der beiden Pfade wird `WebBridge.shutdown()` aufgerufen. Die Web-Bridge bleibt bis zum harten Prozessende aktiv.

### 7.2 Was beim Shutdown nicht passiert

- Kein `WebBridge.shutdown()` und kein Flask-/Werkzeug-Stop.
- Kein Stopp des globalen RTC-Loops und kein zentrales Schließen aller Peers.
- Kein Join des TTS-Workers und des aktuellen TTS-Job-Threads.
- Kein geordnetes Freigeben von `FastCapture`/DXCAM.
- Kein Join des Web-/Satelliten-Start-Threads.
- Kein Warten auf laufende Agenten- oder Web-Requests.
- Keine Qt-`aboutToQuit`-Aufräumsequenz; `os._exit` überspringt sie.

### 7.3 Einordnung von `os._exit(0)`

`os._exit(0)` beendet den Prozess ohne Python-`atexit`-Handler, ohne Qt-Destruktoren und ohne native Bibliotheken geordnet zu entladen. Es ist wahrscheinlich nicht selbst die Ursache einer Access Violation, kann aber einen laufenden nativen Fehler verdecken oder einen bereits begonnenen Crash abrupt beenden. Für die Fehlersuche ist es problematisch, weil kein sauberer Qt-/COM-/CUDA-Shutdown stattfindet und keine geordneten Logs mehr geschrieben werden.

## 8. Konkurrenzmatrix der gemeinsam genutzten Objekte

| Objekt | Zugreifer | Schutz | Bewertung |
|---|---|---|---|
| `FastCapture._outs` / DXCAM | RTC-Producer, `/api/screen`, mehrere `/ws/screen`, Warmstart | kein Capture-Lock | **kritisch (F-03)** |
| `Transcriber._model` | VoiceController, Web-Bridge, Warmup, Modell-Reset | `_lock` nur beim Laden | **hoch (F-05)** |
| `_sapi_engine` | mehrere TTS-Job-Threads | `_sapi_lock` nur Serialisierung | **hoch (F-04)** |
| `_fp_watch_timer` | GUI-Thread und Fastpath-Worker | kein Thread-Check | **kritisch (F-02)** |
| `ChatWidget`-Layout/Widgets | GUI-Thread und zwei Fastpath-Worker | kein Qt-Queuing bei Direktaufruf | **kritisch (F-01)** |
| `SystemGuardian._guardian` | GUI-Thread, Guardian-Thread, Neustart | nur Referenz/Timeout | **hoch (F-06)** |
| `WebBridge._server` / `_thread` | Start-Thread, Flask-Threads, Close | kein Stop/Join | **hoch (F-07)** |
| `TTSEngine._stop_requested` / `_queue` | TTS-Worker, Job-Threads, GUI | Queue + Lock, aber kein Join | **hoch (F-08)** |
| RTC-Peers / Screen-Tracks | RTC-Loop, Flask-WebSocket, Close | keine zentrale Registry | **mittel (F-11)** |
| Dynamic-Bar-Volume-Threads | Timer, Volume-Thread, Shutdown | kein Join/Generationenflag | **mittel (F-12)** |
| `WebBridge._web_pending` / TTS-Status | Web-Thread, Agenten-Thread | kein gemeinsamer Lock | **niedrig (F-14)** |
| `Agent`-Worker | Agenten-Thread, GUI-Signale | Qt-Signale | **kein Befund** |

## 9. Empfohlene Reparaturreihenfolge

Die Reihenfolge ist nach Crash-Risiko und Abhängigkeiten sortiert. Sie ist eine Empfehlung; im Rahmen von Job 3 wurde nichts davon implementiert.

### Priorität 0 – sofort, weil direkt GUI-/nativ relevant

1. **F-01/F-02: Fastpath-GUI-Zugriffe entfernen.**
   - `_run_fastpath_async()` und `_viewer_work()` dürfen `ChatWidget` nicht direkt aufrufen; stattdessen `chat_jarvis.emit(...)`.
   - `_finish_fastpath()` darf nur `fastpath_done.emit()`; Timer-Erzeugung und `start()` gehören in einen GUI-Slot.
   - `QTimer` in `__init__`/`_connect_signals` anlegen.
   - Danach mit einem Fake-`work()` und einer GUI-Thread-Assertion testen.

2. **F-03: DXCAM serialisieren.**
   - Einen Capture-Besitzerthread und einen Latest-Frame-Slot einführen.
   - Keine direkten DXCAM-Aufrufe aus Flask-/RTC-Threads.
   - Referenzzählung und `release()` beim letzten Consumer.
   - Die vorhandene Frame-Kopie aus `rtc_screen.py:208-212` beibehalten.

### Priorität 1 – native Bibliotheken und QThread-Lebensdauer

3. **F-04: TTS/COM an einen Thread binden.**
   - Ein dauerhafter TTS-Besitzerthread; keine SAPI-Engine über Job-Threads hinweg.
   - `shutdown()` mit Queue-Sentinel, Join und Freigabe im Besitzerthread.

4. **F-05: STT-Inferenz serialisieren.**
   - Lock/Queue um den gesamten Transcribe-Aufruf, inklusive Generator-Iteration.
   - Modell-Reset nur exklusiv; Web und Voice nicht parallel auf demselben `_model`.

5. **F-06/F-10: QThread-Referenzen behalten.**
   - Guardian/HUD nach Timeout nicht auf `None` setzen; `finished` + `deleteLater`.
   - Neustart erst nach bestätigtem Thread-Ende.

### Priorität 2 – Shutdown und Lifecycle

6. **F-07/F-08/F-09: Shutdown geordnet und nicht blockierend.**
   - `WebBridge.stop()` implementieren und im Close-Pfad aufrufen.
   - TTS joinen; RTC/Peers/Tracks schließen.
   - `voice.wait`, `stop_guardian`, `stop_local_server` aus dem GUI-Thread verbannen.
   - `os._exit` nur als letzte Notfallmaßnahme.

7. **F-11/F-12/F-13: RTC-, Dynamic-Bar- und Start-Threads aufräumen.**
   - Peer-/Track-Registry, Stop-Flags, Joins mit Timeout, Start-Cancellation.

8. **F-14/F-15: verbleibende Shared States und TTS-Job-Überlappung.**
   - Locks/Snapshots, keine neuen TTS-Jobs bei laufendem altem Job.

### Priorität 3 – Verifikation

9. **Gezielte Tests ohne echte Geräte:**
   - GUI-Thread-Assertion in `ChatWidget`/`_finish_fastpath` (nur im Test, nicht als Produktionsnebenwirkung).
   - Fake-DXCAM mit Barrieren, um parallele Zugriffe zu erkennen.
   - Fake-Transcriber mit Blockierung, um fehlende Inferenz-Serialisierung zu zeigen.
   - Fake-TTS ohne Audio, um Thread-IDs und Join zu prüfen.
   - Shutdown-Test mit aktiver Web-/RTC-Simulation und anschließender Thread-Inventur.

Keine dieser Tests wurde in Job 3 ausgeführt, weil keine Kamera-, Mikrofon- oder Audioaktion und kein Eingriff in PID 8264 erlaubt war.

## 10. Hinweise auf OpenCode und bereits sichtbare Parallelmaßnahmen

Es wurde kein OpenCode-Protokoll, kein Branch und kein Commit gelesen; im App-Verzeichnis existiert kein Git-Repository. Die folgenden Stellen enthalten jedoch Kommentare oder Schutzmaßnahmen, die nach einer früheren oder parallelen Untersuchung aussehen. Sie werden hier als **mögliche OpenCode-Arbeiten** markiert, nicht als deren urkundlicher Nachweis:

1. **DXCAM-Frame-Kopie:** `rtc_screen.py:208-212` kopiert den Frame und erwähnt ausdrücklich frühere Access Violations. Das ist ein sinnvoller Lifetime-Fix. Er behebt nicht die fehlende Serialisierung der DXCAM-Aufrufe (F-03).
2. **Web-TTS im Subprozess:** `web_bridge.py:1463-1464` begründet den Subprozess mit einem Absturz der nativen TTS-Bibliothek. Das isoliert Web-TTS, behebt aber nicht die COM-Affinität des lokalen TTS-Workers (F-04).
3. **Qt-Bridge:** `jarvis/utils/qt_bridge.py:31-50` und `101-121` marshallt GUI-Arbeit korrekt. Das ist ein guter Baustein, wird aber von den Fastpath-Direktaufrufen umgangen (F-01).
4. **Dynamic-Bar-Signal:** `dynamic_bar/controller.py:153-157` nutzt `eventPosted` und beschreibt die Qt-Thread-Grenze. Der Pfad ist korrekt; offen bleibt der Volume-Thread-Lifecycle (F-12).
5. **Guardian ohne `terminate()`:** `system_guardian.py:229-233` verweigert das harte Beenden. Das ist richtig, verhindert aber nicht den Referenzverlust nach dem Timeout (F-06).
6. **Chat-Signale:** `main_window.py:835-841` dokumentiert ausdrücklich, warum Lambdas und direkte Worker-Aufrufe gefährlich sind. Die direkten Aufrufe in `_run_fastpath_async()`/`_viewer_work()` widersprechen dieser dokumentierten Regel.

**Was OpenCode vermutlich parallel prüft:** DXCAM/`FastCapture`, TTS-Isolation, Qt-Signalbrücke, Guardian-/HUD-Timeouts, Dynamic-Bar-Shutdown. **Was aus dieser Analyse zusätzlich auf die Liste gehört:** die direkten `ChatWidget`-Aufrufe und der `QTimer` in `_finish_fastpath()` (F-01/F-02), die fehlende STT-Inferenzsperre (F-05) und der nicht implementierte Web-Bridge-Stop (F-07).

Da OpenCode parallel Änderungen vornehmen kann, sind alle Zeilenangaben vor dem nächsten Patch erneut zu prüfen. Besonders betroffen sind `main_window.py`, `rtc_screen.py`, `web_bridge.py`, `tts/engine.py`, `voice/stt.py` und `system_guardian.py`.

## 11. Grenzen der Analyse und Aussagekraft

- **Rein statisch:** Es wurde kein Jarvis-Prozess gestartet, keine echte Kamera, kein Mikrofon und keine Audioausgabe verwendet. PID 8264 blieb unberührt.
- **Kein Repro:** Es wurde kein kontrollierter Fastpath-/Shutdown-/DXCAM-/STT-/TTS-Repro gefahren. Die Codefehler sind nachgewiesen, die konkrete native Absturzfolge ist Verdacht.
- **Kein Minidump/ETW/ProcDump:** Ohne Crashdump lässt sich nicht feststellen, welcher Thread und welches Modul den beobachteten Fehler ausgelöst hat.
- **`0xC0000409` ist mehrdeutig:** Qt-Fatal, C++-Fail-Fast, `abort()` und andere native Fehler können ähnlich erscheinen. Die Analyse liefert Kandidaten, keine forensische Zuordnung.
- **Zeilen können sich verschieben:** Kein Git, parallele Änderungen möglich. Die Datei-/Methodennamen bleiben aussagekräftig, die Zeilennummern sind Momentaufnahmen.
- **Keine Produktivänderung:** Es wurde ausschließlich diese Berichtsdatei neu angelegt. Es wurden keine Pakete installiert, keine EXE gebaut und keine Reparatur implementiert.

## 12. Fazit

Die wahrscheinlichste Erklärung ist ein **Zusammenspiel mehrerer Thread-Grenzverletzungen**, nicht ein einzelner Fehler:

- Der direkteste und im Code eindeutigste Crash-Kandidat ist **F-01/F-02**: GUI-Widgets und ein QTimer werden aus Fastpath-Workern benutzt. Das passt zu sporadischen Qt-Abstürzen bei alltäglichen Befehlen.
- **F-03** ist der stärkste native Kandidat im Bereich Bildschirmaufnahme: mehrere Threads greifen ohne Serialisierung auf dasselbe DXCAM-Singleton zu.
- **F-04/F-05** sind starke native Kandidaten im Bereich COM/CTranslate2, besonders bei Sprachbedienung und Web-STT.
- **F-06/F-10** können über einen zerstörten, noch laufenden QThread einen Qt-Fatal auslösen.
- **F-07/F-08/F-09** machen den Shutdown unsicher und können einen laufenden nativen Fehler verdecken; sie sind eher Verstärker als alleinige Ursache.

Die erste Reparatur sollte **nicht** mit TTS/STT oder DXCAM beginnen, sondern mit der Beseitigung der direkten GUI-Zugriffe in `_run_fastpath_async()`, `_viewer_work()` und `_finish_fastpath()`. Dieser Fix ist klein, lokal prüfbar und beseitigt eine eindeutige Qt-Regelverletzung. Danach folgen DXCAM-Serialisierung und die nativen Bibliotheksgrenzen.

## 13. Schnellindex der wichtigsten Stellen

| Thema | Datei | Methode/Zeilen |
|---|---|---|
| GUI-Direktaufruf Chat | `jarvis/gui/main_window.py` | `_run_fastpath_async` 2301-2323, `_viewer_work` 2325-2363 |
| Chat-Widget-Erzeugung | `jarvis/gui/chat_widget.py` | `add_jarvis_message` 207-213, `_add_bubble` 419-448 |
| QTimer im Worker | `jarvis/gui/main_window.py` | `_finish_fastpath` 2365-2381 |
| DXCAM-Singleton | `jarvis/bridge/rtc_screen.py` | `FastCapture` 64-100, `grab_full_rgb` 198-205, Producer 388-394 |
| Web-Screen-Routen | `jarvis/bridge/web_bridge.py` | `/api/screen` 938-943, `/ws/screen` 1418-1421 |
| TTS/COM | `jarvis/tts/engine.py` | `_sapi_engine` 54-57, `_job` 193, SAPI 355-371 |
| TTS-Shutdown | `jarvis/tts/engine.py` | `shutdown` 156-173 |
| STT-Inferenz | `jarvis/voice/stt.py` | `_lock` 325-338, `transcribe` 417-427, Reset 485-505 |
| STT-Sharing | `jarvis/bridge/web_bridge.py` | `_voice_in_thread` 1663-1669 |
| Guardian | `jarvis/tools/system_guardian.py` | Stop/Timeout 220-238, Referenzverlust 262-267 |
| HUD-Monitor | `jarvis/gui/jarvis_hud.py` | `stop` 45-74, `_dispose_monitor` 178-195 |
| Web-Bridge-Lifecycle | `jarvis/bridge/web_bridge.py` | `start` 222-254, `shutdown` 266-276, RTC 1341-1407 |
| Close/Tray-Quit | `jarvis/gui/main_window.py` | `_quit_app` 661-716, `closeEvent` 2924-2978 |
| Blockierende Waits | `jarvis/gui/main_window.py` | 2936, 2962, 2972 |
| Dynamic Bar | `jarvis/gui/dynamic_bar/controller.py` | `post` 153-157, Volume 478-500, `shutdown` 625-637 |
| Qt-Bridge | `jarvis/utils/qt_bridge.py` | 31-50, 101-121 |

**Berichtspfad:** `D:\ki\opencode projekts\jarvis-app\jarvis-app\FREEBUFF_JOB_3_THREAD_SAFETY.md`

**Status:** Analyse abgeschlossen. Keine Produktivdateien geändert. Keine Reparaturen implementiert. Warten auf weitere Anweisungen.
