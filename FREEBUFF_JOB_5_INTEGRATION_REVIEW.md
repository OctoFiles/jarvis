# FREEBUFF – JOB 5: Integrationsreview gegen OpenCode-Arbeiten

**Projektpfad:** `D:\ki\opencode projekts\jarvis-app\jarvis-app`
**Berichtsdatum:** 2026-11-07
**Grundlage:** `FREEBUFF_JOB_4_REPAIR_PLAN.md`, F-01 bis F-09; aktueller Quellcode
**OpenCode-Kontext:** JOB 11.12 (Web Bridge / RTC / Guardian)
**Art:** statische Integrationsprüfung, keine Implementierung
**Status:** Es wurden keine Produktivdateien geändert, keine Reparaturen implementiert, keine Tests ausgeführt, keine Pakete installiert und keine EXE gebaut. PID 8264 wurde nicht beendet, nicht beeinflusst und nicht untersucht. Kamera, Mikrofon und Audio wurden nicht verwendet.

## 0. Kurzfassung

Der Job-4-Plan beschreibt die neun Befunde technisch schlüssig. Für eine Umsetzung neben oder nach OpenCodes JOB 11.12 ist er aber **noch nicht integrierbar**, weil drei Bereiche unterschätzt werden:

1. **`main_window.py` ist der zentrale Kollisionspunkt.** Fast jeder Befund braucht dort einen Start-, Stop- oder Close-Aufruf. OpenCode wird diese Datei für die Web-Bridge-, RTC- und Guardian-Verdrahtung voraussichtlich ebenfalls ändern.
2. **Der CaptureBroker hat noch keine vollständige Lebensdauer.** Ein globaler Besitzerthread löst das native DXCAM-Race, aber Start/Stop, Referenzzählung, Stop-Benachrichtigung, Verhalten bei hängendem Grab und der RTC-Erstframe sind nicht ausreichend festgelegt.
3. **Der ShutdownCoordinator kann die Anwendung verstecken, ohne sie zu beenden.** Die Mischung aus `threading.Event` und booleschem `_closing`, die Tray-Prüfung vor `_allow_close`, UI-Aufrufe im Worker und ein nicht garantiertes `finished` sind echte Blocker.

**Unabhängig reparierbar:** F-05 (`voice/stt.py`) und der engine-interne Teil von F-04. F-01/F-02 sind technisch lokal, aber wegen `main_window.py` organisatorisch an den Handoff gebunden. F-03, F-06 und F-07 sind ohne OpenCode-Handoff nicht sicher. F-09 ist immer zuletzt umzusetzen.

**Zwingend gemeinsam:** F-01 + F-02, F-04 + F-08, F-03 + F-07 sowie die Abnahme von F-06/F-07/F-08 zusammen mit F-09.

**Empfehlung:** Erst nach einem vollständigen OpenCode-Handoff und Datei-Freeze mit F-01/F-02 beginnen, dann F-05, F-04/F-08, F-07/F-03, F-06 und zuletzt F-09. Vor jedem Cluster eine neue Symbol- und Zeilenprüfung; keine Patches aus diesem Bericht direkt anwenden.

**Wichtigste Planfehler, die vor der Umsetzung korrigiert werden müssen:**

- `_closing` darf nicht gleichzeitig als `threading.Event` und als Wahrheitswert behandelt werden.
- `_allow_close` muss in `closeEvent` **vor** der Tray-Minimierung geprüft werden.
- Der Tray-Quit darf nicht einfach `self.close()` aufrufen, wenn Tray-Minimierung aktiv ist.
- UI-Aufrufe wie `_shutdown_dynamic_bar`, `_set_hud_enabled` und `close_viewer` gehören nicht in den Shutdown-Worker.
- `ShutdownCoordinator._run()` braucht ein garantiertes `finished` in `finally` und ein Gesamtzeitlimit.
- Der CaptureBroker braucht eine explizite, idempotente Start-/Stop-/Refcount-Spezifikation.

## 1. Auftrag, Methode und Abgrenzung

Geprüft wurden:

- der vollständige Job-4-Plan, insbesondere die Abschnitte zu F-01 bis F-09, Abhängigkeiten und OpenCode-Schutz,
- die aktuellen Aufrufpfade in `main_window.py`, `web_bridge.py`, `rtc_screen.py`, `system_guardian.py`, `tts/engine.py`, `voice/stt.py`, `voice/controller.py` und `ai/local_server.py`,
- die vorhandenen Lifecycle- und Start-/Stop-Methoden sowie die Tray- und Close-Pfade.

**Methode:** rein statische Quelltextprüfung. Es wurde kein Prozess gestartet, keine laufende Jarvis-Instanz untersucht, kein Crashdump ausgewertet und kein Hardwarezugriff durchgeführt. Es liegt kein Git-Kontext vor, aus dem sich OpenCodes tatsächlicher Diff ableiten ließe; die Dateierwartung ist deshalb eine begründete Annahme, keine bestätigte Liste.

**Grenzen:**

- Zeilennummern sind eine Momentaufnahme vom 2026-11-07 und können durch OpenCode verschoben sein.
- OpenCodes tatsächlicher Arbeitsstand ist nicht einsehbar. Die Matrix markiert deshalb Wahrscheinlichkeiten, keine Gewissheiten.
- Die Prüfung ersetzt keinen Laufzeit-Deadlock-Test. Sie identifiziert Pfade, die später mit Fakes und Timeouts geprüft werden müssen.
- Es wurden keine Produktivdateien, Prozesse, Dienste oder Einstellungen verändert.

## 2. Voraussichtliche OpenCode-Dateien bei JOB 11.12

Die Zuordnung folgt dem JOB-Titel „Web Bridge / RTC / Guardian“ und den aktuellen Import-/Aufrufpfaden. Sie ist bewusst konservativ: Lieber eine Datei zu viel als einen unbemerkten Parallel-Edit.

| Datei | OpenCode-Wahrscheinlichkeit | Begründung | Bedeutung für Freebuff |
|---|---|---|---|
| `jarvis/bridge/web_bridge.py` | **hoch** | Start/Stop, Flask-Server, RTC-Loop, `/api/screen`, `/ws/screen`, `/ws/rtc`, `_voice_in_thread` | F-03, F-05, F-07, F-09 |
| `jarvis/bridge/rtc_screen.py` | **hoch** | `FastCapture`, `ScreenVideoTrack`, Producer und Frame-Kopie | F-03, F-07 |
| `jarvis/tools/system_guardian.py` | **hoch** | Guardian-Start/Stop, QThread-Lebensdauer | F-06, F-09 |
| `jarvis/gui/main_window.py` | **hoch** | Start der Web-Bridge/des Guardians, Close-/Tray-Pfad, gemeinsame Integrationsstelle | F-01, F-02, F-03, F-06, F-07, F-08, F-09 |
| `jarvis/bridge/static/app.js` | **hoch** | `/ws/rtc`, `/ws/screen`, `/api/screen`, Reconnect-/Stream-Logik | F-03, F-07 |
| `jarvis/bridge/static/index.html` | **mittel** | Web-UI für RTC-/Screen-Funktionen | F-07 |
| `jarvis/bridge/static/app.css` | **mittel** | UI-Zustände für Stream/Verbindung | F-07 |
| `jarvis/net/satellite_server.py` | **niedrig** | wird im Shutdown mitgestoppt, gehört aber nicht zum genannten JOB-Titel | F-09 |
| `jarvis/tts/engine.py` | **niedrig** | kein Web-/RTC-/Guardian-Kern; TTS wird nur indirekt berührt | F-04, F-08 |
| `jarvis/voice/stt.py` | **niedrig** | wird von WebBridge für Sprache genutzt, aber nicht Teil des JOB-Titels | F-05 |
| `jarvis/voice/controller.py` | **niedrig** | gemeinsamer Transcriber, aber kein Web-Bridge-Kern | F-05 |
| `jarvis/ai/local_server.py` | **niedrig** | nur Shutdown-Aufruf aus `main_window.py` | F-09 |

**Wichtige Einschränkung:** Wenn OpenCode eine dieser Dateien nicht anfasst, bleibt die Kollisionsgefahr trotzdem bestehen, sobald Freebuff und OpenCode denselben Arbeitsbaum benutzen. Die sichere Regel ist ein **Single-Writer-Modell pro Datei**, nicht die Annahme „OpenCode wird diese Datei schon nicht ändern“.

## 3. Konfliktmatrix nach Datei und Befund

**Legende:**

- **D** = Freebuff ändert die Datei direkt für diesen Befund.
- **I** = indirekte Integration: Aufruf, Start/Stop, Lifecycle oder API-Anpassung.
- **—** = keine geplante Änderung in dieser Datei.
- **OpenCode** = voraussichtliche Wahrscheinlichkeit einer parallelen Änderung.

| Datei | F-01 | F-02 | F-03 | F-04 | F-05 | F-06 | F-07 | F-08 | F-09 | OpenCode |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `jarvis/gui/main_window.py` | D | D | I | I | I | I | I | D | D | **hoch** |
| `jarvis/gui/chat_widget.py` | D | — | — | — | — | — | — | — | — | niedrig |
| `jarvis/bridge/rtc_screen.py` | — | — | D | — | — | — | I | — | — | **hoch** |
| `jarvis/bridge/web_bridge.py` | — | — | D | — | I | — | D | — | I | **hoch** |
| `jarvis/tools/system_guardian.py` | — | — | — | — | — | D | — | — | I | **hoch** |
| `jarvis/tts/engine.py` | — | — | — | D | — | — | — | D | — | niedrig |
| `jarvis/voice/stt.py` | — | — | — | — | D | — | — | — | — | niedrig |
| `jarvis/voice/controller.py` | — | — | — | — | I | — | — | — | — | niedrig |
| `jarvis/ai/local_server.py` | — | — | — | — | — | — | — | — | D | niedrig |
| `jarvis/bridge/static/app.js` | — | — | I | — | — | — | I | — | — | **hoch** |
| `jarvis/bridge/static/index.html` | — | — | — | — | — | — | I | — | — | mittel |
| `jarvis/bridge/static/app.css` | — | — | — | — | — | — | I | — | — | mittel |
| `jarvis/net/satellite_server.py` | — | — | — | — | — | — | — | — | I | niedrig |

### 3.1 Konfliktgrad und empfohlene Dateihoheit

| Datei | Anzahl Berührungen | Konfliktklasse | Empfehlung |
|---|---:|---|---|
| `main_window.py` | 8 Befunde | **kritisch** | Nur ein Writer; nach OpenCode-Handoff und mit vollständigem Re-Lookup bearbeiten |
| `web_bridge.py` | 4 Befunde | **kritisch** | F-07/F-03 in einem eigenen Integrationsbranch; keine parallele Einzelpatches |
| `rtc_screen.py` | 2 Befunde | **kritisch** | Zusammen mit F-03/F-07; Producer- und Track-Lifecycle nur einmal umbauen |
| `system_guardian.py` | 2 Befunde | **hoch** | Guardian-Stop-API von OpenCode übernehmen; keine zweite Stop-Logik |
| `static/app.js` | 2 Befunde | **hoch** | Nur anpassen, wenn sich Endpunkte/Reconnect-Semantik ändern; sonst unverändert lassen |
| `tts/engine.py` | 2 Befunde | niedrig | F-04/F-08 als TTS-Cluster; unabhängig von OpenCode |
| `voice/stt.py` | 1 Befund | niedrig | F-05 zuerst als isolierter Patch; keine WebBridge-API ändern |

### 3.2 Methodenbezogene Überschneidungen

| Methode / Bereich | Relevante Befunde | Warum kritisch |
|---|---|---|
| `MainWindow._start_web_bridge` (`main_window.py:284`) | F-03, F-07, F-09 | Startet im Daemon-Thread; `self.webbridge` wird erst nach der Erzeugung gesetzt. Close kann vorher laufen. |
| `MainWindow._start_guardian_watch` (`1037`) | F-06, F-09 | Startet Guardian und verdrahtet Signale; OpenCode kann diese Verdrahtung ändern. |
| `MainWindow._quit_app` (`661`) | F-08, F-09 | Aktueller Tray-Quit beendet direkt mit `os._exit(0)`; ein einfaches `self.close()` würde bei aktivem Tray nur minimieren. |
| `MainWindow.closeEvent` (`2924`) | F-01, F-02, F-06, F-07, F-08, F-09 | Zentrale Reihenfolge von Tray, UI-Cleanup, blockierenden Waits und Prozessende. |
| `MainWindow._finish_fastpath` (`2365`) | F-01, F-02, F-09 | Erzeugt/startet den QTimer heute aus Workern; wird von F-09 beim Schließen gestoppt. |
| `MainWindow._run_fastpath_async` (`2301`) / `_viewer_work` (`2325`) | F-01, F-02, F-09 | Direkte Chat-/TTS-Zugriffe aus Workern; Quelle der Qt-Grenzverletzung. |
| `WebBridge.start` (`222`) / `shutdown` (`266`) | F-03, F-07 | Kein Server-Handle, kein RTC-Stop, kein Join; OpenCode wird diese API voraussichtlich anfassen. |
| `WebBridge._safe_run_app` (`389`) / `_run` (`620`) | F-07 | `app.run()` ist nicht steuerbar; Ersatz durch `make_server` kollidiert mit OpenCodes Serverumbau. |
| `WebBridge._capture_screen_jpeg` (`405`) / `warm` (`869`) | F-03 | Direkter Capture-Zugriff aus Flask-/Warm-Thread; muss in den Broker wandern. |
| `WebBridge.rtc_ws` (`1342`) / `scr_ws` (`1410`) | F-03, F-07 | Pro Client eigene Capture-/Producer-Pfade; RTC-Peer-/Track-Lifecycle. |
| `FastCapture` (`rtc_screen.py:64`) / `ScreenVideoTrack` (`356`) | F-03 | Einziger nativer Besitzer und RTC-Consumer; OpenCode kann beide umbauen. |
| `SystemGuardian`-Stop (`system_guardian.py:220-268`) | F-06, F-09 | Timeout, `_guardian = None` und QThread-Zerstörung; OpenCode kann Stop-API ändern. |
| `LocalServer.stop` (`local_server.py:396`) | F-09 | Hält `_lock` während `process.wait(timeout=10)`; im GUI-Thread unzulässig. |

## 4. Unabhängige und gekoppelte Reparaturen

### 4.1 Unabhängigkeit: technisch vs. organisatorisch

„Unabhängig“ heißt hier: Der Patch kann ohne Änderung einer anderen Reparatur kompiliert, geprüft und zurückgerollt werden. „Organisatorisch unabhängig“ heißt zusätzlich: Er kollidiert nicht mit OpenCodes Dateien.

| Befund | Technisch unabhängig? | Organisatorisch unabhängig? | Begründung |
|---|---|---|---|
| **F-05** STT-Lock | **ja** | **ja** | Nur `voice/stt.py`; die öffentliche `transcribe*`-API bleibt gleich. |
| **F-04** SAPI-Owner | **ja** | **ja** | Nur `tts/engine.py`; keine OpenCode-Kerndatei. |
| **F-08** TTS-Shutdown | teilweise | teilweise | Engine-Teil ja; der vollständige Close-Teil berührt `main_window.py` und braucht F-09. |
| **F-01** Signal | teilweise | **nein** | `main_window.py`/`chat_widget.py`; technisch lokalisierbar, aber MainWindow ist OpenCode-Kollisionsfläche. |
| **F-02** Timer | teilweise | **nein** | Gleiche Datei wie F-01; ohne F-01 kein sauberer Done-Pfad. |
| **F-03** CaptureBroker | **nein** | **nein** | Ersetzt Producer in `rtc_screen.py` und Capture-Pfade in `web_bridge.py`; ohne Broker-Design nicht sinnvoll. |
| **F-06** Guardian | teilweise | **nein** | `system_guardian.py` ist OpenCode-Kerndatei; MainWindow-Verdrahtung kommt hinzu. |
| **F-07** WebBridge | **nein** | **nein** | `start`/`shutdown`/`_run`/RTC sind OpenCode-Kern; hängt mit F-03 zusammen. |
| **F-09** Coordinator | **nein** | **nein** | Ruft die Stop-APIs aus F-03, F-06, F-07 und F-08 auf. |

### 4.2 Zwingend gemeinsam umzusetzen

| Cluster | Befunde | Warum nicht getrennt mergebar? | Merge-Gate |
|---|---|---|---|
| **Qt-Grenze** | F-01 + F-02 | F-01 liefert das Ergebnis, F-02 startet den Timer nach `fastpath_done`. Getrennt entsteht ein Zwischenzustand mit doppelter Ausgabe oder ohne Watchdog. | Ein Patch, ein Test mit Fake-Worker |
| **TTS-Lebensdauer** | F-04 + F-08 | F-04 erzeugt den SAPI-Owner; F-08 muss ihn joinen. F-08 ohne F-04 beendet weiterhin einen falsch gebundenen COM-Thread. | Gemeinsamer Engine-Patch; Close-Integration erst mit F-09 |
| **Web/Capture** | F-03 + F-07 | Beide ändern `web_bridge.py` und `rtc_screen.py`; der Broker braucht den neuen Server-/RTC-Stop, der Stop braucht die neue Capture-Hoheit. | Ein Integrationsbranch, F-07-Skelett vor F-03-Broker |
| **Guardian/Shutdown** | F-06 + F-09 | F-09 muss den Guardian mit Timeout stoppen; F-06 darf die Referenz nicht vor `finished` freigeben. | F-06 zuerst, F-09 danach |
| **Web/Shutdown** | F-07 + F-09 | Der Coordinator ruft `WebBridge.shutdown()`; ohne echten Server-Stop bleibt der Prozess offen. | F-07 vor F-09 |
| **Capture/Shutdown** | F-03 + F-09 | Der Broker darf erst nach Web/RTC-Consumern gestoppt und released werden. | F-03 vor F-09 |

### 4.3 Parallelisierbare Arbeit

- **F-05 und F-04** betreffen disjunkte Dateien (`voice/stt.py` vs. `tts/engine.py`) und können nach dem Freeze von zwei Bearbeitern parallel vorbereitet werden.
- **F-01/F-02 und F-05** sind technisch disjunkt, aber F-01/F-02 dürfen erst nach dem MainWindow-Handoff beginnen.
- **F-06 und F-03/F-07** sind dateidisjunkt (`system_guardian.py` vs. `web_bridge.py`/`rtc_screen.py`), aber beide sind OpenCode-nah. Parallel nur mit getrennten Branches und einem gemeinsamen Merge-Gate; nicht im selben Arbeitsbaum.
- **F-09** ist mit nichts parallelisierbar, weil es die fertigen Stop-APIs und den finalen Close-Pfad benötigt.

## 5. OpenCode-Übergabe und sichere Merge-Reihenfolge

### 5.1 Vor dem Handoff

1. **OpenCode JOB 11.12 abschließen lassen.** Keine Freebuff-Edits an `web_bridge.py`, `rtc_screen.py`, `system_guardian.py` oder `main_window.py`, solange OpenCode dort schreibt.
2. **Read-only-Snapshot** der betroffenen Dateien anlegen (Kopie/Hashes, keine Produktivänderung). Kein `git reset`, kein `checkout`, kein Überschreiben.
3. Von OpenCode schriftlich übernehmen:
   - Liste der geänderten Dateien und Methoden,
   - finale Signaturen von `WebBridge.start/shutdown`, RTC-Loop/Peer-Lifecycle, Guardian-Stop,
   - Umgang mit `warm_capture` und `/ws/screen`,
   - ausgeführte Tests und bekannte Restfehler,
   - Branch/Commit oder Dateistand, auf dem Freebuff aufsetzt.
4. **Ein Writer pro Datei.** `main_window.py` geht erst nach OpenCodes letztem Commit an Freebuff. `web_bridge.py`/`rtc_screen.py`/`system_guardian.py` dürfen nicht gleichzeitig von beiden bearbeitet werden.
5. **Re-Lookup:** Alle Zeilennummern aus Job 4 mit `grep`/Symbolsuche neu bestimmen. Der Plan ist eine Absichtserklärung, kein anwendbarer Patch.

### 5.2 Soll-Schnittstellen für die Übergabe

Diese Schnittstellen sind einzuhalten oder durch die bereits von OpenCode eingeführte äquivalente API zu ersetzen. Nicht duplizieren.

| Komponente | Erwartete Schnittstelle | Invariante |
|---|---|---|
| `WebBridge` | `start() -> bool`, `shutdown(timeout: float) -> bool`, `_stop_event` | Idempotent; kein `app.run()`; Server/Peers/WS werden geschlossen und gejoint |
| `CaptureBroker` | `start()`, `stop(timeout: float) -> bool`, `latest(after_seq=None, timeout=...)`, `snapshot_rgb()`, `jpeg()` | Nur ein DXCAM-Besitzerthread; Consumer erhalten Kopien; Stop weckt Wartende |
| `SystemGuardian` | `stop(timeout: float) -> bool` oder `request_stop()` + `finished` | `_guardian` bleibt bis `finished` gesetzt; kein `terminate()` |
| `TTSEngine` | `shutdown(timeout: float) -> bool` | Kein neuer Job nach Closing; Worker und SAPI-Owner werden gejoint oder sauber als Timeout gemeldet |
| `MainWindow` | `request_shutdown(reason: str)` | Genau ein Coordinator; Tray-Quit und X-Close benutzen denselben Pfad, aber unterschiedliche Tray-Semantik |
| `ShutdownCoordinator` | `start()`, `finished(bool)`, `progress(str)` | Genau ein `finished`; kein UI-Zugriff im Worker; Gesamt-Deadline |

Wenn OpenCode bereits eine dieser APIs eingeführt hat, gilt **OpenCodes Signatur**. Der Job-4-Plan wird dann angepasst, nicht die bestehende API überschrieben.

### 5.3 Merge-Protokoll

1. Branch von OpenCodes finalem Stand; kein Cherry-Pick eines Job-4-Entwurfs.
2. Zuerst nur die Dateien eines Clusters ändern; keine großflächige Formatierung, keine Umbenennung.
3. Nach jedem Cluster:
   - Symbol-/Zeilenprüfung,
   - Import-/Syntaxprüfung (kein Hardwaretest),
   - Diff-Review gegen OpenCodes Änderungen,
   - `grep` auf verbotene Altpfade: `app.run(`, direkter `FastCapture.get()` außerhalb des Brokers, `_guardian = None` bei laufendem Thread, `os._exit` im normalen Close.
4. Keine Hardware-, Mikrofon-, Kamera- oder PID-8264-Tests während der Merge-Phase.
5. Erst nach dem letzten Cluster den integrierten Fake-Smoke-Test (siehe Job 4, Testmatrix) vorbereiten.

### 5.4 Konkrete Fragen an OpenCode

- Gibt es nach JOB 11.12 bereits ein echtes Server-Handle oder weiterhin `app.run()`?
- Wird der RTC-Loop zentral referenziert, oder startet jeder Peer einen eigenen Loop?
- Wer besitzt nach dem Umbau den DXCAM-Capture: `ScreenVideoTrack`, ein Warm-Thread oder ein neuer Broker?
- Bleibt `warm_capture()` bestehen, oder wird es durch einen anderen Startpfad ersetzt?
- Wurde `system_guardian.stop_guardian()` bereits auf asynchrones Warten/`finished` umgestellt?
- Wird `main_window.closeEvent` in JOB 11.12 verändert? Wenn ja: exakter Diff und neue Reihenfolge.
- Ändern sich `/api/screen`, `/ws/screen` oder `/ws/rtc` so, dass `static/app.js` angepasst werden muss?
- Welche Fakes/Loopback-Tests existieren bereits, die Freebuff ohne Hardware wiederverwenden kann?

## 6. Empfohlene Reihenfolge nach Abschluss von JOB 11.12

### 6.1 Leitregeln

1. **Ein Clusterschritt, ein Merge.** Keine zwei Clusters gleichzeitig in `main_window.py` oder `web_bridge.py`.
2. **OpenCode-API gewinnt.** Wenn JOB 11.12 bereits eine Server-/RTC-/Guardian-Schnittstelle eingeführt hat, wird der Job-4-Plan daran angepasst.
3. **Keine Zwischenmerges mit halber Capture-Hoheit.** F-03 und F-07 werden zusammen fertiggestellt; ein Merge von F-03 ohne F-07 würde zwei Capture-Besitzer riskieren.
4. **F-09 ist immer der letzte Code-Cluster.** Es integriert die Stop-APIs und darf nicht auf Entwürfe aufsetzen.
5. **Nach jedem Cluster ein Stop-Point:** Statische Prüfung, Diff-Review, keine Hardware; erst dann der nächste Cluster.

### 6.2 Phasen

| Phase | Inhalt | Dateien | Warum diese Position? | Stop-Point |
|---|---|---|---|---|
| **0** | Handoff, Freeze, Read-only-Snapshot, Re-Lookup | keine Produktivänderung | Verhindert Parallel-Edits und veraltete Zeilennummern | OpenCode final bestätigt; Dateihoheit klar |
| **1** | **F-01 + F-02** als ein Patch | `main_window.py`, `chat_widget.py` | Kleinster Qt-Fix, keine Web-/RTC-/Guardian-Änderung; setzt den Timer- und `_closing`-Vertrag für F-09 | Fake-Worker; keine GUI-Verstöße; Timer im GUI-Thread |
| **2** | **F-05** RLock | `voice/stt.py` | Vollständig isoliert; kann mit Phase 1 parallel vorbereitet, aber separat gemergt werden | Zwei Threads, nie parallele Modellnutzung |
| **3** | **F-04 + F-08** Engine-Teil | `tts/engine.py` | SAPI-Owner und TTS-Shutdown gehören zusammen; kein MainWindow-Close in dieser Phase | Thread-Affinität; Join/Timeout; kein `os._exit` |
| **4** | **F-07 + F-03** als ein Integrationsbranch | `web_bridge.py`, `rtc_screen.py`, ggf. `static/*` | Größter Umbau; F-07-Server-/RTC-Lifecycle zuerst, danach Broker; beide brauchen denselben Besitzer | Server/Port/WS/RTC gestoppt; ein Capture-Thread; keine direkten DXCAM-Aufrufe |
| **5** | **F-06** Guardian | `system_guardian.py`, `main_window.py` (Start/Stop) | Kann technisch früher, wird aber nach dem Web-/RTC-Umbau leichter gegen OpenCodes Guardian-API geprüft | `_guardian` bleibt bis `finished`; kein Doppelstart |
| **6** | **F-09** ShutdownCoordinator | `main_window.py`, Stop-APIs aus Phase 3–5 | Ruft alle fertigen Stop-APIs; letzter Codepfad vor dem Gesamttest | Close blockiert GUI nicht; `finished` genau einmal; kein UI-Zugriff im Worker |
| **7** | Integrierte Abnahme | Fakes, Loopback, keine Hardware | Prüft das Zusammenspiel aller Cluster | Keine offenen Ports, keine laufenden Worker, kein Qt-Fatal |

### 6.3 Austauschbare, aber nicht empfohlene Reihenfolgen

- **F-05 vor F-01/F-02:** technisch möglich, weil disjunkte Dateien. Es ändert nichts an der Freigabe von F-09.
- **F-06 vor F-07/F-03:** technisch möglich, weil `system_guardian.py` getrennt ist. Es erhöht aber die Zahl paralleler OpenCode-naher Branches und wird nicht empfohlen.
- **F-04 ohne F-08:** nicht empfehlenswert; der SAPI-Owner würde beim Beenden weiterhin nicht gejoint.
- **F-03 ohne F-07:** nicht empfehlenswert; der Broker wurde ohne verlässlichen Server-/RTC-Stop eingeführt.
- **F-09 vor F-03/F-06/F-07:** blockiert; der Coordinator hätte keine belastbaren Stop-APIs.

### 6.4 Harte Abhängigkeitskette

```text
F-01 + F-02 ────────────────┐
F-05 ────────────────────────┤
F-04 ──► F-08 (Engine) ──────┤
F-07 ──► F-03 ───────────────┼──► F-09 ──► Integrationsabnahme
F-06 ────────────────────────┘
```

F-01/F-02, F-05 und F-04/F-08 sind untereinander dateidisjunkt. Die Kette ist deshalb keine vollständige Serialisierung, sondern eine **Merge-Reihenfolge mit klaren Stop-Points**.

## 7. Risiken der vorgeschlagenen Lösungen

### 7.1 Planfehler mit Blockercharakter

#### P1 – `_closing`: Event und Wahrheitswert sind nicht austauschbar

Der Job-4-Plan verwendet in F-01/F-09 sowohl:

```python
self._closing.set()
```

als auch:

```python
if getattr(self, "_closing", False):
    return
```

Ein `threading.Event` ist **immer truthy**, auch wenn es nicht gesetzt ist. Wird `_closing` als Event angelegt, würde `_on_fastpath_result()` jede Antwort verwerfen und `_on_fastpath_done()` den Timer nie starten. Das Wake-Word bliebe nach dem ersten Fastpath stumm.

**Korrektur:** Entweder ein boolesches `self._closing = False` mit konsistenten Zuweisungen oder ein `threading.Event` mit ausschließlich `self._closing.is_set()`. Wegen der Worker-zu-GUI-Grenze ist ein Event sinnvoll, aber dann darf es keine Wahrheitswertprüfung geben. Die Entscheidung muss vor F-01/F-02 und F-09 einmalig fallen.

**Schwere:** Blocker.

#### P2 – Tray-Minimierung vor `_allow_close`

Der Plan prüft in `closeEvent` zuerst `_should_minimize_to_tray()` und erst danach `_allow_close`. Nach dem Shutdown ruft `_on_shutdown_finished()` `self.close()` auf. Bei aktivem Tray würde dieses Close erneut minimieren, statt das Fenster zu akzeptieren. Der Prozess könnte trotz `QApplication.quit()` in einem unklaren Zustand bleiben.

Zusätzlich ist der vorgeschlagene Tray-Quit falsch:

```python
def _quit_app(self) -> None:
    self.close()   # bei aktivem Tray: nur hide(), kein Shutdown
```

Der aktuelle `_quit_app()` beendet direkt und umgeht `closeEvent`; ein einfaches `self.close()` ist kein Ersatz.

**Korrektur:** Eine explizite `request_shutdown(reason)`-Methode, die den Coordinator startet, unabhängig davon, ob das Fenster sichtbar ist. `_quit_app()` ruft diese Methode direkt auf. `closeEvent` prüft in dieser Reihenfolge:

```text
1. _allow_close?          -> accept
2. _shutdown_started?     -> hide/ignore
3. Tray-Minimierung?      -> hide/ignore
4. sonst                  -> request_shutdown(); ignore
```

**Schwere:** Blocker.

#### P3 – UI-Aufrufe im Shutdown-Worker

Der Job-4-Plan listet im Coordinator „Viewer/HUD/Dynamic Bar schließen“. Diese Bereiche sind Qt-nah:

- `MainWindow._shutdown_dynamic_bar()` (`main_window.py:1019`),
- `MainWindow._set_hud_enabled()` (`1106`),
- `threed_viewer.close_viewer()` (`threed_viewer.py:297`).

Ein Aufruf aus dem Shutdown-Worker kann QWidgets, QWebEngine oder Top-Level-Fenster aus dem falschen Thread berühren. Das ist keine Nebensache, sondern ein Qt-Lifecycle-Risiko.

**Korrektur:** UI-Cleanup vor dem Start des Coordinators im GUI-Thread ausführen oder per Signal in den GUI-Thread marshallen und dort bestätigen lassen. Der Worker darf nur thread-sichere Komponenten (Voice-Flag, WebBridge, Guardian, TTS, Broker, LocalServer) stoppen.

**Schwere:** Blocker.

#### P4 – `finished` ist nicht garantiert

Das Coordinator-Skelett hat kein `try/finally` um die Schrittfolge. Ein unerwarteter Fehler vor `self.finished.emit(ok)` – etwa beim Aufbau der Schrittliste oder bei einem `progress.emit()` – lässt das Fenster versteckt und den Coordinator ohne Abschluss zurück. Der Benutzer sieht kein Fenster und keinen Fehler.

**Korrektur:** `finished` in einem äußeren `finally` genau einmal emittieren; Ergebnis und Fehlerzustand vorher setzen. Zusätzlich einen Watchdog im GUI-Thread vorsehen, der nach einer Gesamtfrist einen sichtbaren Fehler/Notfallpfad anbietet.

**Schwere:** Hoch.

#### P5 – Schritt-Timeouts sind nicht durchsetzbar

Der Plan übergibt `timeout` an Schrittfunktionen, aber die aktuellen APIs nehmen ihn nicht überall an:

- `WebBridge.shutdown()` hat keinen Timeout-Parameter.
- `LocalServer.stop()` wartet fest bis zu 10 s und hält dabei `_lock`.
- `VoiceController.wait()` wird separat mit 2500 ms aufgerufen.
- Die Summe der geplanten Schritt-Timeouts liegt bei ca. 45 s, nicht bei den bisherigen 18,5 s.

Ein Timeout in der Coordinator-Tabelle beendet keinen blockierenden Python-Aufruf. Ohne API-Vertrag wartet der Coordinator länger als geplant.

**Korrektur:** Jede Stop-Funktion muss `timeout` akzeptieren und einen booleschen Erfolg zurückgeben; der Coordinator rechnet mit einer globalen Deadline und einem Restbudget. `LocalServer.stop()` darf den Lock nicht über den gesamten `process.wait()` halten.

**Schwere:** Hoch.

#### P6 – `os._exit` zu entfernen, ohne den Prozessausstieg zu sichern

Der Plan ersetzt `os._exit(0)` durch `QApplication.quit()`. Das ist fachlich richtig, aber nicht automatisch ein garantierter Prozessausstieg. Nicht-daemonisierte QThreads (Voice, Guardian), ein laufender lokaler Server oder ein hängender nativer Aufruf können den Interpreter nach dem Qt-Ende weiter am Leben halten.

**Korrektur:** Vor F-09 eine vollständige Thread-/Prozess-Inventur erstellen. Der normale Pfad bleibt ohne `os._exit`; für den Fall, dass nach Gesamtdeadline und Logging weiterhin ein nicht beendbarer Thread existiert, braucht es eine **bewusste, dokumentierte Notfallfreigabe** (z. B. sichtbarer Fehlerhinweis und anschließendes hartes Prozessende). Dieser Notfallpfad ist kein normales Close und darf nicht still erfolgen.

**Schwere:** Hoch.

### 7.2 Weitere Risiken nach Befund

| Befund | Neues Risiko | Auslöser | Folge | Erforderliche Gegenmaßnahme |
|---|---|---|---|---|
| F-01 | Doppelte Chat-Ausgabe | Alter Direktaufruf bleibt neben `fastpath_result` | Zwei Bubbles, zwei TTS-Aufträge | Alle vier Direktpfade entfernen; ein Ergebnis-Signal |
| F-01 | Signal nach Fensterabbau | Queued Event trifft nach `hide()`/Close ein | Zugriff auf verstecktes/zerstörtes Widget | `_closing`/`_shutdown_started` korrekt prüfen; Slot früh returnen |
| F-02 | Timer startet nie | `_closing` truthy oder Done-Signal fehlt | Wake-Word bleibt stumm | Event-Semantik korrigieren; genau ein `finally`-Done |
| F-02 | Timer startet doppelt | Zwei Fastpaths parallel | Deadline-Reset, doppelte Polls | Ein Timer im GUI; Start nur im Done-Slot |
| F-03 | Broker ohne Consumer | Start beim App-Start, keine RTC/REST-Nutzung | Dauer-Capture, CPU/GPU-Last | Lazy Start oder Refcount; Idle-Stop |
| F-03 | Doppelter Broker-Thread | Zwei gleichzeitige `get()/start()` | Zwei DXCAM-Besitzer | Singleton-Lock und idempotenter Start |
| F-03 | Stop weckt `latest()` nicht | Consumer wartet auf Condition | Shutdown verzögert sich | `stop()` setzt Event und `notify_all()` |
| F-03 | `release()` bei hängendem Grab | DXCAM blockiert im Besitzerthread | Join-Timeout, Ressource bleibt | Timeout, Health-Status, kein zweiter Thread |
| F-03 | RTC-Track endet beim Start | Noch kein Frame im Broker | `MediaStreamError`, schwarzes/kein Bild | Auf ersten Frame warten oder Platzhalter liefern |
| F-04 | SAPI-Job bleibt hängen | `runAndWait()` blockiert | Owner-Thread nicht beendbar | Cancel vor Job; Timeout; optional Subprozess |
| F-04 | Neuer Job nach Shutdown | `speak()` während Closing | Queue wächst, COM-Zugriff nach Abbau | `_closing` prüfen; Submit ablehnen |
| F-05 | Fortschritts-Callback unter Lock | `on_progress` blockiert oder ruft GUI |langer Lock, UI-Indirektion | Callback außerhalb des Modell-Locks oder klar dokumentieren |
| F-05 | Uneinheitlicher Lock | Ein Pfad nutzt `_lock`, anderer `_model_lock` | Race bleibt | Genau ein RLock für alle Modellzugriffe |
| F-06 | Doppelter Guardian | `_guardian` wird zu früh freigegeben | Zwei QThreads, Qt-Fatal | Referenz bis `finished`; Start bei Pending ablehnen |
| F-06 | `finished`-Lambda im falschen Thread | Direkte Verbindung ohne QObject-Bridge | Aufräumen im Guardian-Thread | Explizite QObject-Bridge/QueuedConnection |
| F-07 | Server-Shutdown blockiert | Aktive WS-/Request-Threads | Close hängt | Stop-Event, WS schließen, Timeouts, `server_close()` |
| F-07 | Doppelter RTC-Loop | Start nach Stop oder zweiter Bridge-Start | Zwei Loops/Peers | Lifecycle-Lock, Thread-Referenz, Idempotenz |
| F-07 | Start-/Close-Race | Close vor `self.webbridge`-Zuweisung | WebBridge läuft weiter | Start-Thread referenzieren/joinen; `_closing` prüfen |
| F-08 | Stop hebt Closing auf | `_run()` löscht `_stop_requested` für alten Queue-Eintrag | Neuer Job nach Shutdown | `_closing` vor Queue/Job prüfen; Sentinel erhalten |
| F-08 | Join auf falschen Thread | `_current_job` wird parallel überschrieben | Falscher Job gejoint | `_current_job` unter Lock setzen/lesen |
| F-09 | Close ohne Ende | `finished` fehlt oder Thread hängt | Versteckter Prozess | `finally`, Gesamtdeadline, Notfallpfad |
| F-09 | UI-Cleanup im Worker | Dynamic Bar/HUD/Viewer aus Worker | Qt-Fatal/Freeze | UI-Teil im GUI-Thread |
| F-09 | Tray minimiert statt zu beenden | `_allow_close`-Reihenfolge falsch | Kein Shutdown | Reihenfolge korrigieren; `request_shutdown()` |
| F-09 | Doppelter Coordinator | X-Klick und Tray-Quit gleichzeitig | Zwei Stop-Läufe | Idempotenter Zustandsautomat |

### 7.3 Besonders kritische Kombinationen

1. **F-01/F-02 + F-09:** Ein falsch typisiertes `_closing` kann den Timer dauerhaft verhindern und gleichzeitig den Shutdown-Slot blockieren. Diese beiden Cluster müssen dieselbe Closing-Semantik verwenden.
2. **F-03 + F-07:** Ein Broker ohne verlässlichen WS-/RTC-Stop hinterlässt Consumer, die auf `latest()` warten; umgekehrt kann ein Server-Stop den Broker nicht erreichen, wenn dieser in einem hängenden Grab steht.
3. **F-06 + F-09:** Ein Guardian-Timeout mit anschließendem `_guardian = None` kann den QThread-Destruktor und damit ein Qt-Fatal auslösen, während der Coordinator bereits `QApplication.quit()` vorbereitet.
4. **F-04/F-08 + F-09:** Der TTS-Join kann die Gesamtdeadline sprengen; ohne Notfallpfad bleibt der Prozess nach dem versteckten Fenster weiter alive.

## 8. Vertiefte Prüfung: CaptureBroker (F-03)

### 8.1 Bewertung der Grundidee

Die Grundidee ist richtig: **Ein einziger Thread besitzt DXCAM; alle Consumer erhalten Kopien.** Das beseitigt die derzeitigen parallelen Zugriffe aus RTC-Producer, `/api/screen`, `/ws/screen` und Warmstart. Die Architektur ist jedoch nur dann sicher, wenn die Lebensdauer und die Stop-Semantik vollständig festgelegt werden. Der Job-4-Plan beschreibt den Datenfluss, aber noch nicht den vollständigen Lifecycle.

### 8.2 Zwingende Invarianten

1. **Einziger Besitzer:** `FastCapture.get()`, `grab_full_rgb()`, `_start_outs()` und `release()` dürfen ausschließlich im Broker-Thread laufen. Kein Flask-, RTC-, Warm- oder GUI-Thread darf DXCAM direkt berühren.
2. **Kein zweiter Producer:** `ScreenVideoTrack._producer_loop`, `fast_snapshot_rgb()` aus `/api/screen`, `_capture_screen_jpeg()` und `warm_capture()` dürfen nach der Migration keine eigenen Capture-Pfade mehr öffnen.
3. **Expliziter Start:** Der Broker wird vor dem ersten Consumer gestartet. Wenn er lazy startet, muss der erste RTC-/REST-Zugriff auf den ersten Frame warten können, statt sofort zu scheitern.
4. **Expliziter Stop:** `stop()` setzt das Stop-Event, weckt alle Wartenden, joint den Besitzerthread mit Timeout und ruft `release()` genau einmal auf. Es darf keine Consumer-Callbacks nach dem Stop geben.
5. **Kopien:** Der veröffentlichte Frame wird nach der Publikation nicht mehr verändert. Jeder Consumer erhält eine eigene Kopie; Cursorzeichnung und Skalierung erfolgen auf der Consumer-Kopie, nicht auf dem Broker-Frame.
6. **Kein unbegrenzter Puffer:** Es gibt genau einen Latest-Frame-Slot, keine Queue pro Client. Langsame Clients werden gedrosselt oder erhalten den nächsten Frame; sie dürfen den Broker nicht blockieren.
7. **Keine zweite Capture-Instanz als Reparatur:** Bei einem hängenden DXCAM-Aufruf darf kein Watchdog einen zweiten DXCAM-Thread starten. Der Broker bleibt der einzige Besitzer; ein Fallback muss im selben Thread oder als klar getrennte, synchronisierte Instanz erfolgen.
8. **Consumer-spezifische Fehler:** Ein fehlender Frame ist ein 503 für REST und ein wartender/platzhalternder Frame für RTC; er darf nicht dazu führen, dass ein RTC-Track sofort endet.

### 8.3 Lebensdauer und Referenzzählung

Der Plan sagt „letzter Consumer bzw. App-Ende“, definiert aber keinen Mechanismus. Für die Umsetzung gibt es zwei saubere Varianten:

| Variante | Verhalten | Vorteil | Nachteil |
|---|---|---|---|
| **App-weiter Singleton** | Start beim App-Start, Stop nur im Shutdown-Coordinator | Einfach, keine Refcount-Races, erster Frame ist warm | Dauer-Capture auch ohne Web/RTC; CPU/GPU-Last |
| **Lazy mit Refcount** | Erster Consumer startet, letzter Consumer stoppt | Keine Leerlauf-Capture | Start/Stop-Races, erster Frame fehlt, komplexere Tests |

**Empfehlung:** Für Jarvis ist der app-weite Singleton einfacher und sicherer, sofern der Broker im Shutdown nach Web/RTC gestoppt wird. Der Warmstart bleibt dann genau einmal bestehen. Wenn OpenCode einen lazy Start bevorzugt, muss der Broker einen expliziten `acquire()/release()`-Vertrag mit idempotentem Start und letztem Release erhalten.

### 8.4 Start-/Stop-Zustandsmaschine

```text
NEW
  │ start() [idempotent, Lock]
  ▼
RUNNING ──grab loop──► latest_frame/sequence
  │ stop()
  ▼
STOPPING ──stop_event.set(); notify_all(); join(timeout)
  │                    │
  │ fertig            │ Timeout / nativer Hänger
  ▼                    ▼
STOPPED             STOPPING (Referenz behalten, Health=unhealthy)
  │ release() einmal
  ▼
RELEASED
```

- `start()` und `stop()` müssen unter einem Lifecycle-Lock idempotent sein.
- Ein zweiter `start()` während `STOPPING` darf keinen zweiten Thread erzeugen.
- Ein `stop()` während `NEW` ist ein No-op.
- `release()` darf nur der Besitzerthread ausführen.
- Nach einem Timeout bleibt die Broker-Referenz erhalten; sie darf nicht durch `None` ersetzt werden, solange der Thread lebt.

### 8.5 `latest()`-Semantik

Die Signatur `latest(after_seq=None, timeout=...)` ist mehrdeutig. Vor der Umsetzung muss entschieden werden:

| Fall | Erwartetes Verhalten |
|---|---|
| `after_seq is None` | Sofort den aktuell veröffentlichten Frame liefern, sonst bis zum ersten Frame warten |
| `after_seq` ist aktuell | Warten, bis `_seq > after_seq`, Stop oder Timeout |
| `after_seq` ist älter | Sofort den neuesten Frame liefern; ältere Frames werden gedroppt |
| `after_seq` ist größer als `_seq` | Als veraltet behandeln und den neuesten Frame liefern, nicht ewig warten |
| Stop gesetzt | `None` zurückgeben, ohne eine Ausnahme in den Consumer zu werfen |
| Timeout | `None` zurückgeben; Consumer entscheidet über 503/Platzhalter/Reconnect |

Die Bedingung muss in einer Schleife gegen `spurious wakeups` geprüft werden. `time.monotonic()` ist für Timeouts zu verwenden. `notify_all()` im Stop ist Pflicht, sonst warten Consumer bis zum Timeout und verzögern den Shutdown.

### 8.6 Frame-Kopie und Lock-Dauer

Der Producer sollte den Frame bereits als unveränderliche Kopie veröffentlichen. `latest()` muss unter `_frame_lock` nur die Referenz/Sequenz übernehmen und **außerhalb** des Locks kopieren, skalieren, Cursor zeichnen und JPEG-encodieren. Wird die große Kopie unter dem Lock gemacht, blockiert jeder langsame Consumer den Producer und alle anderen Consumer; das ist kein Deadlock, aber ein Latenz- und Shutdown-Risiko.

Empfohlene Reihenfolge im Consumer:

```text
with _frame_lock:
    frame_ref = _frame
    seq = _seq
# Lock freigeben
copy = np.array(frame_ref, copy=True)
# scale/draw/encode auf copy
```

Der Producer darf `_frame` nach der Publikation nie mehr mutieren. Die Cursorposition kann außerhalb des Locks gelesen werden; sie ist kein DXCAM-Zustand.

### 8.7 Risiken und offene Entscheidungen

| Risiko | Ursache | Schwere | Entscheidung / Gegenmaßnahme |
|---|---|---|---|
| Doppelter DXCAM-Besitzer | `warm_capture()` oder RTC-Track bleibt neben Broker aktiv | **Blocker** | Alle Producer entfernen; `grep` auf `FastCapture.get()` außerhalb des Brokers |
| Broker-Start-Race | Zwei Consumer rufen gleichzeitig `get()/start()` | hoch | Singleton-Lock, idempotenter Start, expliziter App-Start |
| Stop hängt | `grab_full_rgb()` blockiert nativ | hoch | Join-Timeout; Health-Status; kein zweiter Thread; Notfallpfad dokumentieren |
| Consumer warten nach Stop | `notify_all()` fehlt | hoch | Stop-Event + Condition-Notify; Timeout |
| RTC-Track endet sofort | Noch kein Frame beim Track-Start | hoch | Auf ersten Frame warten oder schwarzen Platzhalter liefern |
| REST 503 beim Kaltstart | Broker noch nicht bereit | mittel | App-weiter Start oder kurzes Warten; kein direkter Fallback-Grab |
| Langsame WS-Clients | Jeder encodiert eigenes JPEG | mittel | Clientlimit, Drosselung, Latest-Frame-Drop |
| Speicherlast | Große Kopien pro Consumer | mittel | Nur bei Bedarf kopieren; maximal ein Frame pro Client; Queue begrenzen |
| Cursor-Race | Cursor wird auf Broker-Frame gezeichnet | mittel | Nur auf Consumer-Kopie zeichnen |
| `mss`-Fallback parallel | Fallback greift aus Request-Thread | hoch | Fallback ausschließlich im Broker-Thread oder klar getrennte Instanz |
| Shutdown-Reihenfolge | Broker vor Web/RTC gestoppt | hoch | Erst Consumer stoppen, dann Broker, dann `release()` |
| OpenCode-Konflikt | RTC-Producer wird parallel umgebaut | **Blocker** | Handoff abwarten; Broker an OpenCodes Track-API anpassen |

### 8.8 Deadlock-Analyse

- **Kein klassischer Zyklus** ist im Plan sichtbar: Der Broker hält keinen Lock, den ein Consumer benötigt, um den Broker zu stoppen. Das ist gut.
- **Starvation statt Deadlock:** Wenn `latest()` unter `_frame_lock` kopiert, kann ein langsamer Consumer den Producer und andere Consumer aushungern. Der Shutdown wartet dann auf einen Join, der nicht innerhalb des Timeouts fertig wird.
- **Nativer Hänger:** Ein blockierender DXCAM-Aufruf kann nicht durch Python-Locks oder Thread-Cancel beendet werden. Der Broker bleibt dann in `STOPPING`; die einzige sichere Lösung ist ein definierter Timeout plus Prozess-/Notfallstrategie, nicht ein zweiter Capture-Thread.
- **Stop-vor-Consumer:** Wird der Broker gestoppt, während `/ws/screen` noch `latest()` aufruft, muss `notify_all()` die Wartenden wecken; andernfalls warten sie bis zum Timeout und der Server-Shutdown blockiert.

### 8.9 Abnahmekriterien (später, ohne Hardware)

- Fake-DXCAM protokolliert Thread-IDs: alle Grabs aus genau einem Thread.
- Zwei RTC-/REST-/WS-Consumer gleichzeitig: jeder erhält eine eigene Kopie; keine Mutation des Broker-Frames.
- Langsamer Consumer: Broker bleibt responsiv; Frames werden gedroppt; keine unbegrenzte Queue.
- `stop()` bei wartendem Consumer: `latest()` kehrt innerhalb des Timeouts zurück; `release()` genau einmal.
- Blockierender Fake-Grab: `stop()` meldet Timeout, ohne den Thread zu zerstören oder einen zweiten zu starten.
- RTC-Start ohne ersten Frame: Track endet nicht sofort; definiertes Warten/Platzhalterverhalten.
- Keine Tests in Job 5 ausgeführt; keine echte Bildschirmaufnahme.

## 9. Vertiefte Prüfung: ShutdownCoordinator (F-09)

### 9.1 Bewertung der Grundidee

Die Verlagerung der blockierenden Waits aus dem GUI-Thread ist richtig. Der Coordinator ist aber nur sicher, wenn er einen expliziten Zustandsautomaten, eine garantierte Abschlussmeldung und eine klare Trennung zwischen UI-Cleanup und Worker-Cleanup hat. Das Job-4-Skelett erfüllt diese drei Bedingungen noch nicht vollständig.

### 9.2 Zustandsautomat

```text
RUNNING
  │ request_shutdown(reason)  [idempotent]
  ▼
SHUTDOWN_REQUESTED
  │ GUI: Timer stoppen; UI-nahe Fenster schließen; hide()
  ▼
STOPPING  (Worker)
  │ Schritte mit Timeout; Ergebnisse sammeln
  ▼
FINISHED(ok|timeout|error)
  │ GUI: _allow_close = True; close(); QApplication.quit()
  ▼
CLOSED
```

Regeln:

- `request_shutdown()` startet den Worker und ist bei wiederholtem Aufruf ein No-op.
- `closeEvent` ruft `request_shutdown()` nur auf, wenn keine Tray-Minimierung gewünscht ist.
- `_quit_app()` ruft `request_shutdown("tray")` direkt auf, nicht `self.close()`.
- `_allow_close` wird erst in `FINISHED` gesetzt.
- Der Worker kennt keine QWidgets; UI-Cleanup geschieht vorher im GUI-Thread oder über einen explizit bestätigten GUI-Slot.

### 9.3 `closeEvent` – korrigierte Reihenfolge

```python
def closeEvent(self, event) -> None:
    if self._allow_close:
        event.accept()
        return
    if self._shutdown_started:
        self.hide()
        event.ignore()
        return
    if self._should_minimize_to_tray():
        self.hide()
        event.ignore()
        return
    self.request_shutdown("window-close")
    event.ignore()
```

Wichtig: `_allow_close` muss **vor** der Tray-Prüfung stehen. Sonst kann `self.close()` aus `_on_shutdown_finished()` erneut minimieren.

### 9.4 Garantierter Abschluss

Der Worker muss unabhängig vom Ergebnis `finished` emittieren:

```python
def _run(self) -> None:
    ok = False
    try:
        ok = self._run_steps()
    except BaseException:
        log.exception("Shutdown-Coordinator fehlgeschlagen")
        ok = False
    finally:
        self._finished_emitted = True
        self.finished.emit(ok)
```

Zusätzlich braucht es:

- eine **globale Deadline** (nicht nur die Summe der Schritt-Timeouts),
- einen `stop_requested`-Event, den jeder Schritt prüft,
- einen GUI-Watchdog, der bei Überschreitung einen sichtbaren Fehler und eine bewusste Notfalloption anbietet,
- genau ein `finished` (kein doppeltes Emit bei Exception und normalem Ende).

### 9.5 Schrittvertrag

Jede Stop-Funktion muss eine der folgenden Formen haben:

```text
shutdown(timeout: float) -> bool
request_stop() + join(timeout) -> bool
stop() -> None, aber mit eigener harter Obergrenze und dokumentierter Rückkehr
```

Ohne diesen Vertrag kann der Coordinator sein Timeout nicht durchsetzen. Besonders kritisch:

- `WebBridge.shutdown()` muss einen Timeout akzeptieren und Server/Peers/WS innerhalb dieses Budgets beenden.
- `LocalServer.stop()` darf `process.wait()` nicht unter demselben Lock ausführen, das `ensure_ready()` blockiert.
- `TTSEngine.shutdown(timeout)` muss den SAPI-Owner und den Kontroll-Worker getrennt behandeln.
- `voice.wait()` und `QThread.wait()` dürfen nur im Coordinator-Thread laufen.

### 9.6 UI-Cleanup vs. Worker-Cleanup

| Aufgabe | Thread | Begründung |
|---|---|---|
| `_fp_watch_timer.stop()` | GUI | QTimer ist GUI-affin |
| `_shutdown_dynamic_bar()` | GUI | QWidget/Top-Level-Fenster |
| `_set_hud_enabled(False)` | GUI | QuickHud/QWidget |
| `close_viewer()` | GUI | 3D-/WebEngine-Fenster |
| `voice.stop_listening()` | Worker | setzt nur ein Flag |
| `voice.wait()` | Worker | QThread-Wait, nicht GUI |
| `webbridge.shutdown()` | Worker | Netzwerk/Server/Joins |
| `satellite.shutdown()` | Worker | Netzwerk/Prozess |
| `guardian`-Stop | Worker | QThread-Wait |
| `tts.shutdown()` | Worker | Queue/Join/COM |
| `capture_broker.stop()` | Worker | Join/Release |
| `local_server.stop()` | Worker | Prozess-Wait |
| `QApplication.quit()` | GUI | Qt-Event-Loop |

### 9.7 Risiken des Coordinators

| Risiko | Ursache | Schwere | Gegenmaßnahme |
|---|---|---|---|
| Versteckter Prozess | `finished` fehlt / Thread hängt | **Blocker** | `finally`, Gesamtdeadline, sichtbarer Notfallpfad |
| Qt-Fatal | UI-Aufruf aus Worker | **Blocker** | UI-Cleanup im GUI-Thread |
| Close minimiert statt zu beenden | Tray-Prüfung vor `_allow_close` | **Blocker** | Reihenfolge korrigieren |
| Doppelter Shutdown | X und Tray gleichzeitig | hoch | Idempotenter Zustandsautomat |
| 45-s-Wartezeit | Summe der Schritt-Timeouts | hoch | Globale Deadline, Restbudget |
| Nicht beendbarer QThread | Guardian/Voice hängt | hoch | Referenz behalten; kein `terminate`; Notfall dokumentieren |
| Server blockiert | Offene WS-/Request-Threads | hoch | Stop-Event, WS schließen, `server_close`, Join-Timeout |
| Lokaler Server blockiert | `_lock` + `process.wait(10)` | hoch | Stop außerhalb des Locks; Watchdog vorher stoppen |
| Progress-Signal nach Fensterzerstörung | Queued Signal trifft spät ein | mittel | Receiver-Lifecycle prüfen; kein UI-Zugriff im Worker |
| `QApplication.quit()` zu früh | Close-Reentry | mittel | `_allow_close` erst nach `finished` |

### 9.8 Abnahmekriterien (später, ohne Hardware)

- `closeEvent` kehrt sofort zurück; GUI bleibt responsiv.
- Ein Fake-Schritt blockiert; `finished(False)` kommt innerhalb der globalen Deadline; Fenster bleibt nicht unsichtbar ohne Fehlerpfad.
- Alle Stop-Funktionen werden genau einmal und in der definierten Reihenfolge aufgerufen.
- UI-Cleanup läuft im GUI-Thread; kein Widget-Zugriff aus dem Coordinator.
- Nach `finished` akzeptiert `closeEvent`; Tray-Minimierung wird übersprungen.
- Kein `os._exit` im normalen Erfolgspfad; ein dokumentierter Notfallpfad ist separat getestet.
- Keine Tests in Job 5 ausgeführt.

## 10. Querschnitt: Deadlocks, Races und Qt-Lifecycle

### 10.1 Statische Risikomatrix

| Szenario | Beteiligte Threads | Risiko | Bewertung | Gegenmaßnahme |
|---|---|---|---|---|
| Close während Web-Bridge-Start | GUI, `jarvis-web-bridge-start` | `self.webbridge` noch nicht gesetzt; Shutdown überspringt Server | **hoch** | Start-Thread referenzieren/joinen; `_closing` prüfen; Bridge unter Lock setzen |
| Close während Fastpath | GUI, Fastpath-Worker | Queued Result nach `hide()`; `_closing` falsch typisiert | **hoch** | Event mit `.is_set()`; Slot früh returnen; Timer vor Hide stoppen |
| Broker-Stop während `latest()` | Broker, WS/RTC-Consumer | Consumer wartet bis Timeout; Shutdown verzögert | hoch | Stop-Event + `notify_all()`; Timeout |
| Broker-Stop während nativen Grabs | Broker | Join scheitert; `release()` fehlt | **hoch** | Health-Status; Timeout; kein zweiter Thread; Notfallpfad |
| RTC-Start ohne Frame | Broker, RTC-Loop | `MediaStreamError` beendet Track | hoch | Auf ersten Frame warten/Platzhalter |
| TTS-Speak während Shutdown | GUI/Fastpath, TTS-Worker | Neuer Job nach Closing; Queue-Race | hoch | `_closing` vor Queue/Job; Submit ablehnen |
| STT-Reset während Inferenz | Voice, Web | Modell-Use-after-free | **hoch** | Ein RLock um Laden/Inferenz/Reset |
| Guardian-Stop während Start | GUI/Coordinator, Guardian | Zwei QThreads oder verlorene Referenz | **hoch** | `_guardian` unter Lock; `finished`-Bridge; Pending-Status |
| Web-Shutdown während WS-Send | Server, WS-Client | `server.shutdown()` wartet; Client blockiert | hoch | Stop-Event, WS schließen, Join-Timeout |
| LocalServer-Stop während Watchdog | Coordinator, Watchdog | `_lock`-Starvation; Prozess-Neustart | hoch | Watchdog stoppen; Wait außerhalb des Locks |
| `QApplication.quit()` bei Tray | GUI | CloseEvent minimiert erneut | **hoch** | `_allow_close` vor Tray prüfen |

### 10.2 Bekannte Race Conditions im Plan

1. **`self._closing`:** Event vs. bool – siehe P1. Das ist die wahrscheinlichste funktionale Regression des Gesamtplans.
2. **`self.webbridge`:** Die Zuweisung erfolgt im Start-Thread ohne Lock; der Close-Pfad kann `None` sehen und den Server verpassen.
3. **`_current_job`:** Der TTS-Worker setzt und liest den aktuellen Job; ohne Lock kann `shutdown()` den falschen Job joinen.
4. **`_guardian`:** Der globale Zeiger wird ohne durchgängigen Lock gesetzt/gelesen; `finished` und `start` können kollidieren.
5. **`CaptureBroker._seq`:** Sequenz und Frame müssen gemeinsam unter demselben Lock veröffentlicht werden; sonst sieht ein Consumer eine neue Sequenz mit altem Frame.
6. **`self._servers`/`_peers`/`_ws_clients`:** Ohne Lifecycle-Lock können Start und Shutdown gleichzeitig dieselbe Liste verändern.
7. **`LocalServer._process`:** Stop setzt `_process = None` vor dem Wait; ein paralleler Watchdog kann einen neuen Prozess starten, während der alte noch läuft.

### 10.3 Qt-Lifecycle-Regeln

- **Widgets nur im GUI-Thread.** Das gilt auch für scheinbar harmlose Methoden wie `_shutdown_dynamic_bar`, `_set_hud_enabled` und `close_viewer`.
- **QTimer nur im GUI-Thread** erzeugen, starten und stoppen. Der Timer darf niemals aus einem Worker angelegt werden.
- **QThreads nicht zerstören, solange sie laufen.** Keine `None`-Zuweisung, kein `deleteLater`, kein `terminate()` als Abkürzung.
- **Signale aus Workern nur mit definierter Verbindung.** Für GUI-Slots `Qt.QueuedConnection`; für Worker-interne Slots keine Widget-Berührung.
- **Objekt-Lebensdauer:** Der Coordinator bleibt als Attribut des Fensters referenziert; `finished` darf nicht aus einem bereits zerstörten QObject kommen.
- **Kein `os._exit` im normalen Close.** Ein Notfallpfad muss sichtbar, geloggt und vom normalen Pfad getrennt sein.
- **Prozessausstieg prüfen:** Nach `QApplication.quit()` muss die Thread-Inventur leer sein; andernfalls bleibt der Prozess ohne Fenster alive.

### 10.4 Nicht bewiesene, aber zu testende Deadlock-Kandidaten

- `LocalServer.stop()` hält `_lock` und wartet auf den Prozess; `ensure_ready()` wartet auf denselben Lock. Das ist kein zyklischer Deadlock, aber eine potenzielle Starvation, wenn der Watchdog während des Stops neu starten will.
- `WebBridge.shutdown()` wartet auf Server-Threads, während ein WS-Handler auf `CaptureBroker.latest()` wartet. Die Kette löst sich nur, wenn der Stop-Event vor dem Server-Join gesetzt und der Broker geweckt wird.
- `ShutdownCoordinator` wartet auf `voice.wait()`, während der Voice-Thread auf ein GUI-Signal oder eine Freigabe wartet. Das ist statisch nicht auszuschließen; der Voice-Thread darf im Shutdown keine GUI-Interaktion benötigen.
- `TTSEngine.shutdown()` joint den Worker, während ein SAPI-Owner auf `runAndWait()` wartet. Ohne Prozessisolation kann der Join-Timeout nur gemeldet, nicht erzwungen werden.

## 11. Bewertung, Freigaben und offene Punkte

### 11.1 Was aus Job 4 übernommen werden kann

- **F-05 RLock:** klein, lokal, technisch unabhängig; kann nach dem Freeze zuerst umgesetzt werden.
- **F-04 SAPI-Owner:** richtige Richtung; COM-Affinität wird nur durch einen festen Besitzerthread gelöst.
- **F-01/F-02 Signal + GUI-Timer:** richtige Qt-Lösung; die `_closing`-Semantik muss vorher vereinheitlicht werden.
- **F-03 Broker-Grundidee:** richtig; Lifecycle und Stop-Semantik müssen ergänzt werden.
- **F-06 Referenz bis `finished`:** richtig; `finished`-Verbindung und Locking müssen sauber verdrahtet werden.
- **F-07 Server-Handle + Stop:** richtig; WS-/Peer-Schließen und Idempotenz sind noch zu spezifizieren.
- **F-08 Join/Closing:** richtig; `_current_job`-Race und SAPI-Owner müssen berücksichtigt werden.
- **F-09 Coordinator:** richtige Grundidee; UI-Cleanup, Tray, `finished` und Gesamtdeadline sind Blocker.

### 11.2 Freigabestatus

| Bereich | Status | Bedingung |
|---|---|---|
| F-05 | **grün** | Nach Freeze; keine API-Änderung an WebBridge |
| F-04 | **grün/gelb** | Engine-intern; F-08 gemeinsam planen |
| F-01/F-02 | **gelb** | MainWindow-Handoff; `_closing`-Semantik korrigieren |
| F-08 | **gelb** | Engine-Teil grün; Close-Integration erst mit F-09 |
| F-03 | **rot** | Broker-Lifecycle + OpenCode-Handoff |
| F-06 | **rot** | Guardian-API/OpenCode-Handoff; `finished`-Bridge |
| F-07 | **rot** | OpenCode-Handoff; Server-/WS-/RTC-Stop |
| F-09 | **rot** | Alle Stop-APIs; UI-Cleanup/Tray/Deadline |

### 11.3 Vor der ersten Codezeile zu entscheiden

1. `_closing`: `threading.Event` mit `.is_set()` oder bool? Eine Entscheidung für alle Cluster.
2. CaptureBroker: app-weiter Singleton oder Lazy-Refcount?
3. Broker-Start: App-Start oder erster Consumer?
4. RTC ohne ersten Frame: warten, Platzhalter oder Track-Fehler?
5. Tray-Quit: eigener `request_shutdown("tray")`-Pfad, nicht `close()`.
6. UI-Cleanup: welche Schritte laufen vor dem Worker, welche werden per Signal bestätigt?
7. Gesamtdeadline und Notfallpfad: Wie lange darf der Prozess nach dem letzten sichtbaren Fenster weiterleben?
8. Stop-API-Vertrag: Welche Funktionen akzeptieren `timeout` und liefern `bool`?

### 11.4 Konkrete Übergabe-Checkliste

- [ ] OpenCode JOB 11.12 ist abgeschlossen und nicht mehr im selben Arbeitsbaum aktiv.
- [ ] Dateiliste, Diff und finale API-Signaturen liegen vor.
- [ ] `main_window.py` hat genau einen Writer.
- [ ] `web_bridge.py`, `rtc_screen.py`, `system_guardian.py` haben genau einen Writer.
- [ ] Zeilennummern und Symbole wurden neu geprüft.
- [ ] F-01/F-02 sind als ein Patch geschnitten.
- [ ] F-04/F-08 sind als TTS-Cluster geschnitten.
- [ ] F-07/F-03 sind als ein Integrationsbranch geschnitten.
- [ ] F-06 ist gegen OpenCodes Guardian-API abgeglichen.
- [ ] F-09 ist erst nach allen Stop-APIs begonnen.
- [ ] Keine Hardware, kein Mikrofon, keine Kamera, kein PID-8264-Eingriff.
- [ ] Kein `os._exit` im normalen Close; Notfallpfad dokumentiert.
- [ ] Kein direkter DXCAM-Zugriff außerhalb des Brokers.

### 11.5 Grenzen und Fazit

Die Prüfung ist statisch. Sie beweist keine Deadlocks und keine Laufzeitstabilität; sie zeigt die Pfade, die mit Fakes und Timeouts geprüft werden müssen. OpenCodes tatsächlicher Diff war nicht einsehbar; die Dateierwartung ist eine konservative Annahme aus dem JOB-Titel und dem aktuellen Aufrufgraph.

**Fazit:** Der Job-4-Plan ist als technische Richtung geeignet, aber nicht als direkt anwendbarer Patch. Die wichtigsten Nacharbeiten sind die Closing-/Tray-Korrektur, die Trennung von UI- und Worker-Cleanup, ein garantierter Coordinator-Abschluss und eine vollständige CaptureBroker-Lebensdauer. Nach diesen Korrekturen und dem OpenCode-Handoff ist die Reihenfolge F-01/F-02, F-05, F-04/F-08, F-07/F-03, F-06, F-09 sicher umsetzbar.

**Berichtspfad:** `D:\ki\opencode projekts\jarvis-app\jarvis-app\FREEBUFF_JOB_5_INTEGRATION_REVIEW.md`

**Status:** Integrationsreview abgeschlossen. Keine Produktivdatei geändert. Keine Reparatur implementiert. Keine Tests ausgeführt. Warten auf weitere Anweisungen.
