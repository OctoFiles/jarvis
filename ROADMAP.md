# ROADMAP – Jarvis zum vollwertigen Windows-PC-Agenten

**Stand:** 31. Oktober 2026
**Projekt:** `D:\ki\opencode projekts\jarvis-app\jarvis-app\` (aktiver Quellcode)
**Ziel:** Aus dem lokalen Sprachassistenten einen umfassenden Windows-PC-Agenten weiterentwickeln – mit ausgereifterem Agentenkern, stärkeren universellen Werkzeugen, formalem Berechtigungs-/Verifizierungssystem, tiefer Datei-, Windows-, Audio- und Bildschirmsteuerung, autonomer Aufgabenplanung und einer vollwertigen Smartphone-Weboberfläche.

---

## 1. Ausgangslage (Ergebnis der Bestandsaufnahme, Job 1)

### 1.1 Architektur im Überblick

| Ebene | Baustein | Zentrale Dateien |
|---|---|---|
| Einstieg | Qt-App, Satellite-Modus | `main.py`, `jarvis/main.py` |
| Agentenkern | Tool-Schleife, Streaming-Gate, Bestätigungssystem (GUI/Web/Telegram/Satellit), Parallel-Tool-Calls, History-Kürzung per LLM-Zusammenfassung, Direktpfade | `jarvis/ai/agent.py` (~1086 Z.), `system_prompt.py`, `tool_parser.py`, `thought_parser.py`, `command_fallback.py` |
| LLM | OpenAI-kompatible Clients, Fallback-Kette bei 429/Quota, Streaming, Vision, lokaler llama.cpp-Server mit Watchdog | `jarvis/ai/lm_studio_client.py`, `local_server.py` |
| Werkzeuge | ~95 Tools, dynamische Tool-Auswahl (Kernwerkzeuge + Alias/Stichwort-Filter), Risiko-/Bestätigungs-Caps, Typvalidierung | `jarvis/tools/registry.py` (~1658 Z.) + 23 Tool-Module |
| Spracheingabe | Wake-Gate (12 Varianten, Follow-up-Fenster), VAD-Aufnahme, faster-whisper (CUDA/CPU), Barge-In | `jarvis/voice/controller.py` (~842 Z.), `stt.py`, `wake_gate.py`, `recorder.py` |
| Sprachausgabe | Piper/Kokoro (lokal), Edge-TTS, SAPI-Fallback; Pitch/Warmth per ffmpeg; Cues | `jarvis/tts/engine.py` (~490 Z.), `piper_tts.py`, `kokoro_tts.py`, `edge_tts.py` |
| Gedächtnis | SQLite + FTS5, Langzeit/Kurzzeit/Scratch, Migration, Prompt-Injektion | `jarvis/memory/store.py` (~415 Z.) |
| Bridges | Web (Flask + flask-sock, Port 8537, HTTPS self-signed, Chats, Foto→Vision, Sprach-Upload, TTS-Audio-URLs, WebRTC-Bildschirm, Webcam rein, Fernsteuerung, WOL), Telegram, Satellit | `jarvis/bridge/web_bridge.py` (~1692 Z.), `telegram_bot.py`, `rtc_screen.py`, `jarvis/net/` |
| GUI | Plasma-Bühne (Kern/Mindmap/Radialmenü/Denkspur), Chat, Settings-Dialog (~1199 Z.), HUD, Tray, Daten-Panels | `jarvis/gui/` (insg. ~9500 Z., `main_window.py` ~2841 Z.) |
| Überwachung | Ressourcen-Wächter (Hysterese/Cooldown), VPN/Netz/Akku-Guardian, Focus-Mode | `jarvis/tools/system_guardian.py`, `focus_mode.py`, `hardware.py` |
| Tests | 26 Testskripte (`test_*.py`, Top-Level-Assertion-Skripte, nicht pytest-parametrisiert) + 4 Hilfsskripte im `tests/`-Ordner; keine pytest-Konfiguration (pytest fehlt in `requirements.txt`) | `tests/` |
| Build/Runtime | PyInstaller `Jarvis.spec`, `build_exe.bat`, llama.cpp-Runtime in `tools/llama(+cpu)`, GGUF-Modelle | Projektwurzel |

### 1.2 Vorhandene Fähigkeiten (Auswahl)

- **Apps/Programme:** fuzzy App-Erkennung (Startmenü, Registry, Store), Fokus statt Doppelstart, Starten mit Argumenten, Schließen, Alle-Apps-Schließen mit Schutzliste.
- **Windows:** Energieaktionen inkl. Shutdown-Timer/Abbruch, Sperren, Wallpaper, Theme, Papierkorb, Mikrofon-Mute, Master-/App-/Aktivfenster-Lautstärke (pycaw), WLAN/BT-Radios (WinRT), Helligkeit via Twinkle Tray, `ms-settings:`-Aufrufe, Fensterkontrolle inkl. Monitorwechsel, `system_info`, Rechner (AST-sandboxed).
- **Dateien:** rekursive Suche/Listing/Lesen/Schreiben/Anhängen/Verschieben/Löschen/Notizen innerhalb erlaubter Wurzeln (Workspace + Benutzerordner), Zeitlimit, Inhaltssuche; Anmeldedaten-Sperre (`is_credential_path`), Skript-Gate, geschützte Pfade, kritische Prozesse.
- **Medien:** Play-Music mit Quellautoauswahl (Spotify, Brave, Chrome, YouTube Music), Medien-Hotkeys inkl. Spulen, Latest-Item/Clips inkl. `E:\Medal` mit Zeitangabe-Parsing.
- **Bildschirm:** mss-Screenshots, Tesseract-OCR mit Cloud-Vision-Fallback, `look_at_screen` mit Vision-Modell (lokal VL-Modell + mmproj), Clipboard, aktives Fenster.
- **Agentik:** Fast-Path-Plaudern ohne Toolliste; Direktbefehle ohne LLM (Dateisuche, Uhr, Akku, Rechnen), Parallel-Tool-Aufrufe, Multitask-Ketten, Truncation-Retry, History-Zusammenfassung, Bestätigungs-Cache + Provider-Hierarchie, Source-Routing für TTS.
- **Remote:** Vollwertige Web-UI (Chat, Sprache, Foto, Bildschirm, Fernsteuerung, Presets, Bestätigungen), Telegram, Satellit.

### 1.3 Erkannte Lücken (Treiber der Jobs)

1. **Kein formales Rechtssystem:** Nur boolesch „risky“ + Bestätigung; keine Stufen je Quelle, kein Prüf-/Audit-Log, keine Verifizierung nach Ausführung.
2. **Web-Bridge-Lücken:** `/api/health` und statische Routen **ohne Authentifizierung** (Sicherheitsrisiko); Polling statt Push; PWA nicht voll installierbar.
3. **Dateiverwaltung begrenzt:** Nur Text-Endungen; kein Kopieren, Umbenennen, Zip, Duplikatsuche; kein Papierkorb-Löschen; Suche nur in erlaubten Wurzeln (andere Laufwerke nur für `E:\Medal` via Media-Tools).
4. **Kein kontrollierter Shell-/Befehlslauf:** Modell darf nichts ausführen – für einen PC-Agenten fehlt ein strikt erlaublistenbasierter, bestätigungspflichtiger Befehls-Tool.
5. **Windows-Steuerung unter Optimum:** `uiautomation` ist als Abhängigkeit vorhanden, wird aber **nicht** genutzt (kein Elementbaum, kein Element-Klick). Kein Toast-Notification-Tool, keine native Helligkeit (nur Umweg über Twinkle Tray), keine Taskplaner-Sicht, keine Listen von installierten Programmen/Prozessen.
6. **Audio:** Nur Hotkeys + Lautstärke; keine jetzt-spielt-Metadaten (Media-Session-API ungenutzt), kein Ausgabegeräte-Wechsel, keine lokale Musikwiedergabe.
7. **Bildschirmbedienung:** Nur Pixel-Klicks/Tasten via pyautogui; keine UIA-Elementtreffer, keine Klick-/Aktion-Verifizierung per Nachweis-Screenshot.
8. **Keine autonome Planung:** Presets nur als statische Makro-Schritte; keine Erinnerungen/Alarme/Zeitpläne, keine Plan-Zerlegung mit Wiederaufnahme nach Neustart.
9. **Stabilität (Baseline 31.10.2026 reproduziert):** Von 26 Testskripten laufen 23 grün; `test_stop_ui.py` und `test_theme_render.py` stürzen mit Native-Assertion (Exit 0xC0000409) direkt im Qt-Teardown/Renderpfad ab, `test_plasma_ui.py` findet eine echte Verhaltensabweichung (Denkpolier startet sichtbar statt verborgen); wanneer gesamte Testskipte in einem Prozess laufen, kürzt ein Native-Crash (FastFail) den kompletten Lauf ab → Härtung + pro-Test-Prozessisolation nötig.
10. **Projekthygiene:** Duplikat-Kopien (alter `jarvis/`-Datenspeicher, `Neuer Ordner`-Backup) – Gefahr, an der falschen Kopie zu arbeiten; harte Legacy-Pfade in `settings.py` (`F:\ki\…`-Rückfall, `E:\Medal`).

### 1.4 Leitplanken (Vorgaben des Auftraggebers)

- **Bestehende Dateien/Daten nicht zerstören, keine Funktionen löschen.** Alle Erweiterungen sind additiv; veraltete Pfade bleiben als Rückfall bestehen.
- **Keine unnötigen neuen Module.** Erweiterungen primär in vorhandenen Modulen (`jarvis/tools/*`, `jarvis/ai/*`, `jarvis/bridge/*`, `jarvis/voice/*`). Neue Dateien nur bei klarer Notwendigkeit und jeweils begründet (Kandidaten: `jarvis/ai/scheduler.py`, `jarvis/tools/windows_commands.py` – sonst nichts).
- Bestehende Verträge bleiben gewahrt: `ToolRegistry`-Tool-Signatur `(bool, str)`, `Settings`-Dataclass, Agent-Signale, Tools-Übergaben `(args) -> (ok, text)`; nur Erweiterung um Felder/Parameter mit Defaults.
- Deutschsprachige Bedienung/TTS-Sätze bleiben kurz sprechbar (keine Roman-Überschriften in Sprachantworten).
- Bestandsordner-Hygiene: Nur im aktiven Quellcode (`jarvis-app\jarvis-app\`) arbeiten; alte Kopien nicht anfassen.

---

## 2. Zielbild „Windows-PC-Agent“

1. **Ein Agent, viele Kanäle.** Dieselbe Agent-Logik über GUI/Stimme, Web (Handy), Telegram und Satellit – mit formalem Rechteprofil je Quelle statt Ein-Fall-„risky“.
2. **Belegbare Aktionen.** Jede Werkzeugausführung wird klassifiziert (Stufe), ggf. bestätigt und in ein Audit-Log geschrieben; Bildschirmaktionen zusätzlich per Screenshot-Verifizierung nachweisbar.
3. **Ein guter Windows-Manager.** Apps, Fenster, Audio, Ausgabegeräte, Helligkeit, Notifications, Prozesse, Tasks, Netz – sprachsteuerbar zuverlässig statt über Umwege.
4. **Dateiagent.** Suche, Verwaltung, Aufräumen, Duplikate, Zip – sicher innerhalb der erlaubten Wurzeln, mit Bestätigung bei Zerstörendem.
5. **Autonomie.** Erinnerungen, Alarme, Zeitpläne, Daily-Routines, Aufgabenketten – mit Persistenz über Neustarts und sichtbarem Fortschritt in GUI und Web.
6. **Robustheit.** Native Crashes (dxcam/pyautogui) durch Thread-Isolation + Rückfall (mss) eingedämmt; Testgrundlage nachhaltig.

---

## 3. Die 11 Jobs (Arbeitspakete)

> Formulierung: Ziel → Arbeitspakete (AP) mit Zielmodulen → Abnahme-Kriterien (AK). Alle Änderungen additiv; jedes AP nennt seine Tests.

### Job 1 – Bestandsaufnahme & Baseline (Analyse abgeschlossen, Baseline-Messung offen)

| AP | Inhalt | Zielmodule |
|---|---|---|
| 1.1 | Vollständige Quellanalyse aller Subsysteme (erledigt; hier dokumentiert in Abschnitt 1) | – |
| 1.2 | Test-Baseline etablieren: Pytest-Suite laufen lassen (Offscreen-Qt), Ergebnisse in `PROGRESS.md` festhalten; native Crash-Log (`web_crash.log`) kategorisieren | `tests/`, `PROGRESS.md` |
| 1.3 | Tool-Inventarmatrix ergänzen: Name → Risiko-Stufe (Job 4-Taxonomie), Quelle-Beschränkungen, Verifizierbarkeit | `ROADMAP.md` Anhang |
| 1.4 | Sauberkeitsliste Projekt: Duplikat-Kopien dokumentieren, Legacy-Pfad-Risiken notieren (nur dokumentieren, nichts verschieben) | `ROADMAP.md` |

**AK:** Test-Baseline und Crash-Kategorisierung in `PROGRESS.md`; Matrix-Entwurf vorhanden.

### Job 2 – Agent Core (Kern Robustheit & Native Toolcalling)

| AP | Inhalt | Zielmodule |
|---|---|---|
| 2.1 | **Optionale native Function-Calling-Unterstützung:** Wenn der Endpunkt `tools`/`tool_choice` unterstützt (Konfig-Schalter, Default aus), paralleler Pfad neben dem bestehenden Plain-JSON-Protokoll – JSON bleibt Rückfall | `jarvis/ai/lm_studio_client.py`, `jarvis/ai/agent.py`, `jarvis/config/settings.py` |
| 2.2 | **Tool-Schleifen-Härtung:** Begrenzte Wiederholungen bei unbrauchbaren Tool-JSON-Antworten (aktuell 2 Retries), konsolidierte Fehlermeldung an das Modell statt Schleifenverlängerung; keine Doppel-Ausführung bei Sig-Kollision (Schutz vorhanden, Test hinzufügen) | `jarvis/ai/agent.py` |
| 2.3 | **Source-Routing absichern:** `source` über alle Wege (Queue, Parallel-Calls, Bild-Nachreich, Streaming-Gate) konsistent führen; TTS-Unterdrückung nur Satellite; Tests | `jarvis/ai/agent.py` |
| 2.4 | **History ↔ Gedächtnis:** Vor dem Kürzen kopierte Zusammenfassung zusätzlich in Scratch-Scope des Gedächtnisses sichern (Info-Rückgewinnbarkeit) | `jarvis/ai/agent.py`, `jarvis/memory/store.py` |
| 2.5 | **Plan-Datengrundlage für Job 9:** Leichtes Plan-Objekt (Schritte, Status, Abbruch-Flag) im Agent vorbereiten – noch ohne Scheduler; neues Modul `jarvis/ai/planner.py` hier bereits angelegt (klar begründetes neues Modul) | `jarvis/ai/planner.py` (neu, minimal) oder in `agent.py` |
| 2.6 | **Prompt-Regeln aufräumen:** System-Prompt-Regeln an neue Werkzeuge (Job 3–8) anpassen – additiv, nicht restriktiver als heute nötig | `jarvis/ai/system_prompt.py` |

**AK:** Loop frisst sich bei defektem Tool-JSON nicht fest; natives Calling funktioniert mit Feature-Flag; keine Regressions im bestehenden Verhalten; Tests für Loop und Source-Routing vorhanden.

**Tests:** `tests/test_agent_loop_hardening.py` (neu), `tests/test_source_routing.py` (neu), bestehende Agent-Tests bleiben grün.

### Job 3 – Universelle Werkzeuge (ergänzend in bestehenden Modulen)

| AP | Inhalt | Zielmodule |
|---|---|---|
| 3.1 | **`run_command` (kontrolliert):** Erstes Befehlswerkzeug – *harte* Allowlist (keine freie PowerShell), Pfad-Restriktionen (keine Anmelde-/Systempfade, bestehende `safety.py`-Helfer nutzen), Timeout, Output-Kürzung, *immer* Bestätigung, nur lokal. Ohne dieses Werkzeug bleibt der „PC-Agent“ fragmentiert; deshalb bewusst neu, kein „unnötiges Modul“ | `jarvis/tools/system_tools.py` + `jarvis/tools/windows_commands.py` (neu, nur Befehlsdefinitionsliste, klein) |
| 3.2 | **Software-Präsenz & winget-Bridge:** `is_software_installed(...)`, optionale `winget uninstall ...`/`winget install` nur mit Bestätigung (falls winget vorhanden, sonst Ablehnung mit sauberem Hinweis) | `jarvis/tools/app_control.py` |
| 3.3 | **Clipboard erweitern:** Text (vorhanden), neu auch Bild → Clipboard (Screenshot), Datei → Clipboard | `jarvis/tools/screen_tools.py` |
| 3.4 | **Uhr/Zeitrechen-Tool:** `get_now_details` (Datum, KW, Zeitzone, Unix-Ts) – für Pläne/Reminder vorbereitend | `jarvis/tools/system_tools.py` |
| 3.5 | **Tool-Metadaten aufrüsten:** Alias-/Stichwort-Einträge in `_TOOL_ALIASES`/`_ACTION_HINTS` für jedes neue Werkzeug; Kurzbeschreibung Deutsch | `jarvis/tools/registry.py` |

**AK:** `run_command` läuft nur über Bestätigung und Allowlist; winget nur mit Bestätigung; jedes neue Tool in Registry + gepflegten Aliasen.

**Tests:** `tests/test_universal_tools.py` (neu): Allowlist-Verweigerungsfälle, Timeout, Argument-Validierung, ohne echte Systemwirkung (Mock).

### Job 4 – Berechtigungen & Verifizierung (Fundament der Jobs 3.1/5–8)

> Bewusst **vor** den Fähigkeits-Jobs: Neue Werkzeuge werden direkt mit Rechte-Klassifikator registriert statt nachgerüstet.

| AP | Inhalt | Zielmodule |
|---|---|---|
| 4.1 | **Rechte-Stufen in der Werkzeugregistrierung:** `Tool`-Dataclass um `tier` erweitern: 1 = lesen (immer ok), 2 = verändernd (Bestätigung empfohlen/erzwungen für Remote), 3 = zerstörend/System (Bestätigung zwingend, remote standardmäßig verweigert). Klassifikator-Tabelle als dict im Registry-Modul, pro Tool ein Eintrag; Default tier hergeleitet aus bestehendem `risky` | `jarvis/tools/registry.py` |
| 4.2 | **Quellen-Politik:** `remote_web_policy`, `remote_telegram_policy` („nurlesen“/„tier2_mit_bestätigung“/„tier3_auch“) je Quelle; Enforcement beim `execute` | `jarvis/tools/registry.py`, `jarvis/config/settings.py`, `jarvis/gui/settings_dialog.py` (Sektion Fernzugriff) |
| 4.3 | **Audit-Log + Verify-Hook:** JSONL unter `JarvisData/data/actions.log`: Zeit, Quelle, Tool, gekürzte Argumente, ok/Fehler, Bestätigungsweg, Verify-Status. Aktionen nur nach erfolgreichem Audit-Start; Rotation/Größenbegrenze (5 MB); Bestätigungs-Ablehnungen protokolliert; Sensitive Data redigiert; Verify-Hook (opt-in pro Tool) in `execute` integriert | `jarvis/tools/registry.py` (Log-Aufruf + Verify), `jarvis/ai/agent.py` (Bestätigungs-Ablehnung) |
| 4.4 | **Screenshot-/Aktions-Verifikation (opt-in pro Werkzeug):** „klicke/typisiere“-Werkzeuge können `verify=True` bekommen: nach Ausführung automatischer Screenshot/OCR-abgleich, „hat geklappt“-Meldung in Chat | `jarvis/tools/registry.py` (Hook), `jarvis/tools/screen_tools.py` |
| 4.4 | **Screenshot-/Aktions-Verifikation (opt-in pro Werkzeug):** „klickte/typisiere“-Werkzeuge können `verify=True` bekommen: nach Ausführung automatischer Screenshot/OCR-Abgleich, „hat geklappt“-Meldung in Chat — **umgesetzt 02.11.2026**: `screen_tools.verify_screen_state` (OCR/Fenster-Titel), opt-in `open_app`+`type_text`, Zustände ok/fehler/nicht_erkennbar/nicht_verifizierbar, begrenzte Retry (`verify_retries`) | `jarvis/tools/registry.py` (Hook), `jarvis/tools/screen_tools.py` |
| 4.5 | **Web-Bridge-Auth-Härtung:** `/api/health` und statische Routen vom Token-Check abdecken (health minimal halten, aber nicht unauth), Session-Token einheitlich — **umgesetzt 02.11.2026**: `/` + `/static/*` jetzt per `_check_auth` geschützt, `/api/health` minimal (ok/model/mode/busy/https) + token-geschützt, Session-Token (httponly/samesite/secure/expiry, timing-safe, brute-force) geprueft | `jarvis/bridge/web_bridge.py` |

**AK:** Web/Telegram können standardmäßig nur Stufe 1 und (konfigurierbar) Stufe 2 mit Bestätigung; Stufe 3 nur lokal; Audit-Log wird gefüllt; keine statische Route ohne auth.

**Tests:** `tests/test_permissions.py`: Tier-Klassifikator, Quellen-Politik-Matrix, Audit-Format (JSONL: started/ok/failed/denied, Redaktion, Rotation, Logfehler), Verify-Hook, ohne Netz.

### Job 5 – Rekursive Dateisuche & Dateiverwaltung

| AP | Inhalt | Zielmodule |
|---|---|---|
| 5.1 | **Erweiterte Suchfunktion:** enthält-Alias-Filter erweitern, Ergebnislimit konfigurierbar, „gefiltert nach Datum/Größe/Endung“ zusätzliche Parameter; Zeitlimit je Wurzel beibehalten, aber konfigurierbar — **umgesetzt 03.11.2026**: rekursive Suche (bestehend, unverändert) + optionale Filter `ext` (Endung), `since` (Datum ab), `min_size` (Mindestgröße); Ergebnislimit via `max_results` bzw. Setting `search_max_results` (Default 60); Zeitlimit pro Wurzel via `max_seconds` bzw. Setting `search_max_seconds` (Default 8 s) | `jarvis/tools/file_tools.py`, `jarvis/config/settings.py`, `jarvis/tools/registry.py` |
| 5.2 | **`copy_file`, `rename_file`, `move_to_recycle_bin`** (statt dauerhaft löschen; bestehendes `delete_file` bleibt unangetastet als Tier-3) — **umgesetzt 03.11.2026**: `copy_file` (Quell→Ziel, kein Ueberschreiben, Temp-Datei + Rename, Teilkopie-Integritaet), `rename_file` (Quell→Ziel, kein Ueberschreiben), `move_to_recycle_bin` (Papierkorb via PowerShell `MoveFileToRecycleBin`, bei Nichtverfuegbarkeit Abbruch, kein Permanent-Loeschen) | `jarvis/tools/file_tools.py`, `jarvis/tools/registry.py` |
| 5.3 | **`zip_files(paths)`, `unzip_file(zippfad, zielordner)`** inkl. `find_duplicates(zielordner, mode=hash)` (Größenkandidaten vorab filtern) — **umgesetzt 03.11.2026**: `zip_files` (Backup-Zip im Workspace), `unzip_file` (kein Ueberschreiben, Path-Traversal-Schutz, Eintrags-/Größenlimit, BadZip-Abbruch), `find_duplicates` (SHA-256, read-only) | `jarvis/tools/file_tools.py`, `jarvis/tools/registry.py` |
| 5.4 | **Binärformat-Unterstützung** (Lesen = Metadaten wie Größe, Typ; nicht roh lesen): neue Erweiterungsliste + Hilfsinfo für das Modell — **umgesetzt 03.11.2026**: `binary_info(path)` mit Signatur-/Header-Erkennung (max. 8192 Bytes gelesen, stdlib), Format/Typ/Groesse, read-only | `jarvis/tools/file_tools.py`, `jarvis/tools/registry.py` |
| 5.5 | **Suchliste als Bericht:** bei >25 Treffern Ergebnisbene in `Notizen.md`/Berichtsdatei im Workspace ablegen und Referenz zurückgeben statt langer Chat-Liste — **umgesetzt 03.11.2026**: `list_workspace_files` schreibt bei >`REPORT_THRESHOLD` (25) Treffern `Suchbericht.md` im Workspace (kein Ueberschreiben) und liefert kurze Referenz | `jarvis/tools/file_tools.py`, `jarvis/tools/registry.py` |
| 5.6 | **Such-Gate:** Dateioperationen respektieren zusätzlich bestehende Anmelde-/Geheimnispfad-Sperre; Unit-Test dokumentiert — **umgesetzt 03.11.2026**: Eingaben-/Grenzen-Gate in `list_workspace_files` via `_validate_search_params` (fehlende/fehlerhafte Werte → klarer Fehler statt stillschweigender Ignorierung); bestehende Pfad-/Credential-/Berechtigungsregeln unveraendert; Filter/Limits/Suchbericht unveraendert erhalten | `jarvis/tools/file_tools.py`, `jarvis/tools/safety.py` |

**AK:** „Finde alle Videos auf E:\Medal über 1 GB und packe die drei größten in eine Zip im Downloads-Ordner“ funktioniert innerhalb erlaubter Wurzeln (inkl. Konfigurierbarkeit `medal_dir` statt hartem `E:\Medal`); Kopieren/Umbenennen/Zip/Duplikate/Recycle verfügbar; nichts Zerstörendes ohne Bestätigung (Tier). **Erledigt:** Copy/Rename/Recycle Bin (5.2), ZIP/Duplikate (5.3), Binärformat-Erkennung (5.4), Suchbericht (5.5).
**Tests:** `tests/test_file_admin_tools.py` (neu): Copy/Rename/Recycle Bin, ZIP (erstellen/entpacken/BadZip/Konflikt/Traversal/Limits), Binär-Erkennung, Suchbericht (Treffer>25, Filter, Limits, Leere Liste, Zielkonflikt); bestehende `tests/test_file_tools*` bleiben grün.

### Job 6 – Windows- & Systemsteuerung (Tiefe statt Umwege)

| AP | Inhalt | Zielmodule |
|---|---|---|
| 6.1 | **Toast-Notifications:** `notify(title, text, app_id)` via `winsdk` (bereits Abhängigkeit) – für Guardian-Warnungen, Reminder (Job 9), Fokus-Ende — **umgesetzt 05.11.2026**: Einheitlicher Toast-Mechanismus (`ToastManager` in `jarvis/gui/toast.py` mit Signal `toastRequested`), Tool-Funktion `notify` in `system_tools.py` + Registry-Eintrag (Tier 2), Verdrahtung in `main_window.py` inkl. Guardian-Warnung (Toast neben Chat/Tray/TTS) | `jarvis/tools/system_tools.py`, `jarvis/gui/toast.py`, `jarvis/tools/registry.py`, `jarvis/gui/main_window.py` |
| 6.2 | **Native Helligkeit:** Monitor-Helligkeit nativ via WMI lesen/setzen (ohne Twinkle Tray); Twinkle-Pfad bleibt Fallback — **umgesetzt 05.11.2026**: `get_brightness`/`set_brightness`/`adjust_brightness` mit WMI-Vorzug + Twinkle-Fallback (`jarvis/tools/screen_tools.py`) | `jarvis/tools/screen_tools.py` |
| **Zusatz (neue Priorisierung 05.11.2026):** Einfache lokale Musiksteuerung via QMediaPlayer: `play_local_music`, `pause_local_music`, `resume_local_music`, `stop_local_music`, `next_local_music` (`jarvis/utils/sound.py`, `jarvis/tools/media.py`, `jarvis/tools/registry.py`) | `jarvis/utils/sound.py`, `jarvis/tools/media.py`, `jarvis/tools/registry.py` |
| 6.3 | **Windows-Einstellungen-Katalog:** strukturierter Katalog von `ms-settings:`-URIs in `windows_commands.py` + Tool `open_settings_page(schlüssel)` | `jarvis/tools/windows_commands.py` (neu klein) + `system_tools.py` |
| 6.4 | **Prozessansicht und Kontrolle:** `list_processes(query?, sortierung)` (nur Lesen, Tier 1) und `kill_process(name/pid)` (Tier 3, `is_critical_process`-Sperre wie heute) | `jarvis/tools/system_tools.py` |
| 6.5 | **Autostart-Übersicht:** `list_startup_apps()` + `disable_startup_app()` (Registry `Run`-Schlüssel, Tier 2, Nur auf Wunsch) | `jarvis/tools/system_tools.py` |
| 6.6 | **Netzinfo:** `network_info()` (Adapter, IP, Gateway, DNS, Wi-Fi-Level best-effort), `ping_host(host)` mit Timeout | `jarvis/tools/system_tools.py` |
| 6.7 | **Papierkorb-Status:** `recycle_bin_info()` (Größe, Anzahl; Leeren bleibt Bestätigungs-Tier 3) | `jarvis/tools/system_tools.py` |
| 6.8 | **Medal-Ordner konfigurierbar machen** (Setting statt hartem `E:\Medal`; Fallback bleibt) | `jarvis/config/settings.py`, `jarvis/tools/latest_item.py` |

**AK:** „Öffne Netzwerkeinstellungen“, „Wie voll ist mein Papierkorb?“, „Mach das WLAN aus“, „Beende Notepad mit kill_process“ funktionieren; Toast-Einblendung sichtbar; **Toast (6.1) umgesetzt 05.11.2026**; native Helligkeit ohne Twinkle-Tray-Kopplung (offen, AP 6.2).
**Tests:** `tests/test_windows_tools.py` (neu): Katalog-Mapping, network_info-Sicher (kein Crash ohne Netz), Prozess-Liste mock, kill-Sperre für kritische Prozesse.

### Job 7 – Audio- & Mediensteuerung

| AP | Inhalt | Zielmodule |
|---|---|---|
| 7.1 | **Now-Playing-Metadaten:** `media_now_playing()` via `GlobalSystemMediaTransportControlsSessionManager` (winsdk) – Titel, Interpret, App; *zusätzlich* zu Hotkeys (Fallback bleibt) | `jarvis/tools/app_control_extra.py` |
| 7.2 | **Ausgabegeräte-Wechsel:** `list_audio_devices()` + `set_audio_device(name)` – über COM-PolicyConfig (comtypes) – Tier 2; auf Win10/11-Abweichungen prüfen, Fehler sauber zurückgeben | `jarvis/tools/app_control_extra.py` |
| 7.3 | **Lokale Musikwiedergabe:** `play_local_music(suche/pfad, shuffle)` über QMediaPlayer (PySide6, keine neue Abhängigkeit), mp3/ogg/flac/wav; Anzeige im Tray; `stop_local_music` | `jarvis/tools/media.py` + Registry |
| 7.4 | **Präzises Medienkommando erweitern:** Ziel-Sekunden-Spulen und „X Minuten weiter“ statt nur ±5 s (bestehende `_detect_media_seek`-Logik nutzen) | `jarvis/ai/command_fallback.py`, `jarvis/tools/system_tools.py` |
| 7.5 | **Lautstärke auf exakte Prozentwerte:** „Stell Spotify auf 20 %“ (App-spezifisch vorhanden) und Master-Lautstärke auf „40 %“ statt nur Stufen | `jarvis/tools/app_control_extra.py` |

**AK:** „Was läuft grade?“ antwortet mit echtem Titel; „Wechsle auf Kopfhörer“ funktioniert (mit Fallback-Meldung); lokale Musik startet/pausiert; Modus-Wechsel ohne Fensterfokus nötig.
**Tests:** `tests/test_audio_tools.py` (neu): Now-Playing-Mock, Geräteliste fail-safe, Playlist-Verzeichnis-Mock.

### Job 8 – Bildschirmverständnis & PC-Bedienung

| AP | Inhalt | Zielmodule |
|---|---|---|
| 8.1 | **UIA-Fenster/Element-Baum:** `inspect_window(sitzungstitel?)` – hierarchische Struktur aus `uiautomation` (Rolle, Name, Rechteck) für das aktive Fenster; Grundlage für Elementsteuerung statt Pixel-Klicks | `jarvis/tools/screen_tools.py` (neue Funktion, bestehendes Modul) |
| 8.2 | **Element-Steuerung:** `click_ui_element(fenstertitel, elementname/rolle)` und `read_ui_text(fenstertitel)`; Klick präzise über Rect, mit Bestätigung (Tier 2 + verify) | `jarvis/tools/screen_tools.py`, `jarvis/tools/input_control.py` |
| 8.3 | **Screenshot-Verifizierung im Loop:** nach Klick-Tool (`verify=True`) automatischer Nachweis-Screenshot + OCR/Text-Prüfung, Ergebnis wiedergemeldet | `jarvis/tools/registry.py`, `jarvis/tools/screen_tools.py` |
| 8.4 | **Multi-Monitor-Screenshots:** Monitorindex Parameter + aktive-Fenster-spezifischer Screenshot; Bildname-Schema einheitlich | `jarvis/tools/screen_tools.py` |
| 8.5 | **dxcam-/Absturzhärtung:** dxcam-Threads isoliert (try/finally + Timeout + mss-Fallback wie in `rtc_screen.py` schon ansatzweise); über die Web-Bridge identisch ersetzen | `jarvis/bridge/rtc_screen.py`, `jarvis/tools/screen_tools.py` |
| 8.6 | **Fenster-Layout-Makro:** „Mach das Fenster auf die rechte Bildschirmhälfte“ – auf Basis bestehender Fenstersteuerung (kein neuer Mechanismus) | `jarvis/tools/system_tools.py` |

**AK:** „Was steht im aktiven Fenster?“ funktioniert via UIA; „Klicke auf Anmelden“ im Ziel-Fenster ist präzise und gibt Verifizierung zurück; dxcam-Crashes reduzieren sich messbar (vergleiche Crash-Log-Kategorien aus Job 1.2).
**Tests:** `tests/test_screen_agent.py` (neu): UIA-Mock (Elementbaum-Mock), Klick-Argument-Validierung, verify-Screenshot-Kette mock.

### Job 9 – Autonome Aufgabenplanung

| AP | Inhalt | Zielmodule |
|---|---|---|
| 9.1 | **Erinnerungen/Alarme/Timer:** `set_reminder(text, zeit/relativ)`, `list_reminders`, `cancel_reminder(id)`; Trigger via QTimer/QThread im GUI-Kontext; Ausgabe über Toast (Job 6.1) + TTS + Web-Event; Wiederaufnahme beim Start (überlebt Neustart); Persistenz als Tabelle in `memory.db` | `jarvis/ai/scheduler.py` (neu, begründetes Modul: Zeitplan-Laufzeit ist neuartig), `jarvis/memory/store.py`, `jarvis/tools/system_tools.py` (Registry-Verdrahtung), `jarvis/gui/main_window.py` (Verbindung) |
| 9.2 | **Zeitangaben-Parsing wiederverwenden:** bestehender eigener Parser `parse_time_hint` aus `latest_item` (heuristisch, Deutsch: „gestern um 14 Uhr“, „vor 3 Tagen“, „in 20 Minuten“) als gemeinsame Hilfsfunktion nutzen; keine neue Paket-Abhängigkeit | `jarvis/ai/scheduler.py` |
| 9.3 | **Aufgabenketten mit Fortschritt:** „Erledige X, dann Y“ als geplanter Lauf (baut auf bestehender Multitask-Erkennung im `command_fallback` auf) – Fortschrittsstatus-Feld, sichtbar im GUI-Panel und Web; Fortschritt sechs Status (offen/aktiv/done/fehler/abgebrochen/verschoben) | `jarvis/ai/planner.py` (Job 2.5; hier ausgebaut) |
| 9.4 | **Daily-Routines/Pläne:** wiederkehrende Kombinationen („jeden Morgen Wetter + Kalender-Vorlesen“) als Sequenz-Objekt, nutzt Registry-Aufrufe intern; mit Tier-Regeln (Job 4) – keine Tier-3-Aktion aus Routine ohne Bestätigung | `jarvis/ai/scheduler.py`, `jarvis/tools/registry.py` |
| 9.5 | **Abschalt-Abstimmung:** Shutdown-Timer existiert bereits – sauber mit Erinnerungen koppeln („Erinnere mich, bevor der Rechner runterfährt“) | `jarvis/tools/app_control.py` |
| 9.6 | **Web/GUI-Sichten:** Reminder-/Plan-Liste im Web-Front (bestehende Event-Leiste erweitern) + GUI-Panel (Daten-Panels) | `jarvis/bridge/web_bridge.py`, `jarvis/bridge/static/app.js`, `jarvis/gui/data_panels.py` |

**AK:** „Erinnere mich morgen um 8 an Arzttermin“ überlebt Neustart; „in 10 Minuten Rufe X an“ erzeugt Toast+Satz; Routine „jeden Montag“ läuft; Abbrechen/Verchieben sauber möglich; keine Tier-3-Aktion aus Routine ohne Bestätigung.
**Tests:** `tests/test_scheduler.py` (neu): Parse-Fällen, Persistenz (SQLite-Test-Mock), Neustart-Wiederaufnahme, Reminder-Anstoß (Mock), Tier-3-Verweigerung aus Routine.

### Job 10 – Smartphone-Weboberfläche

> Grundlage vorhanden (Chat, TTS-Audio-URLs, Bildschirm-Stream, Fernsteuerung, Kamera, Presets, Bestätigungen). Fokus: Agent-Komfort, Push, Sicherheit.

| AP | Inhalt | Zielmodule |
|---|---|---|
| 10.1 | **Auth für alle Routen (Job 4.5):** Token-Cookie auch für `/api/health` und statische Dateien; nur minimale Health-Meldung (keine vertraulichen Informationen) | `jarvis/bridge/web_bridge.py` |
| 10.2 | **WebSocket-Push statt 900-ms-Polling** (flask-sock vorhanden): Chat-/Denk-/Tool-/Erinnerungs-Events sofort, Polling als Rückfall | `jarvis/bridge/web_bridge.py`, `jarvis/bridge/static/app.js` |
| 10.3 | **Erinnerungs-/Plan-Ansicht am Handy:** Liste mit Sprache-Trigger („Neue Erinnerung“), Bestätigungsaufforderung, Abbrechen; Details Jobs 9 | `static/app.js` (+CSS klein) |
| 10.4 | **PWA-Installierbarkeit:** Icons (192/512, aus bestehendem `jarvis.ico`-Material ableitbar), Service-Worker (Offline-Shell), Manifest-Touch-Icon, „Zum Startbildschirm“-Prompt | `static/manifest.webmanifest`, `static/sw.js` (neu, beide klein) |
| 10.5 | **Dateimanager-Lite (optional, Stufe nach Priorisierung):** hochladen auf Workspace, herunterladen aus erlaubten Wurzeln – mit Tier-2-Bestätigung | `jarvis/bridge/web_bridge.py` |
| 10.6 | **Handy-Spracheingabe verfeinern:** Ruhe-Erkennung fürs Aufnahmeende statt fester Sekunden (Aufnahme läuft bereits via MediaRecorder) | `static/app.js` |
| 10.7 | **Sicherheits-Schranke für Fernsteuerung:** Tier-3-Verweigerung von Web (Job 4.2) auch in der Fernsteuerungs-Seite reflektieren (UI-Bausteine deaktiviert statt versucht) | `static/app.js`, `web_bridge.py` |

**AK:** Voll authgeschützte Web-UI; Events kommen sofort; installierbare PWA; Erinnerung/Plan steuerbar vom Handy ohne App-Only-Bindung.
**Tests:** `tests/test_web_bridge_auth.py` (neu, Mock-Flask-Request): alle Routen prüfen; manuelle Handy-QA-Checkliste in `PROGRESS.md`.

### Job 11 – Integration & Qualitätssicherung

| AP | Inhalt |
|---|---|
| 11.1 | **Testsuite komplettieren:** bestehende 26 Assertion-Skripte pytest-tauglich machen (conftest + benannte `test_*`-Funktionen ODER dokumentierter Skript-Runner), `pytest` in `requirements.txt` ergänzen, neue Tests (Jobs 2–10) benennen; Projektregeln (Signal-Arity, Tool-Registry-Dokumentation) erweitern |
| 11.2 | **Benchmark-Integration:** `tools/latency_bench.py` und `tools/voice_probe.py` als Profil-Skripte mit Ergebnis-Ablage in `PROGRESS.md` (Vorher-Nachher je Job) |
| 11.3 | **Crash-Härtung:** reproduzierte Abstürze aus der Baseline angehen (`test_stop_ui.py`/`test_theme_render.py`: Native-FailFast im Qt-Teardown/Renderpfad → Objekt-Lifetime/Teardown-Reihenfolge prüfen; `test_plasma_ui.py`: Sichtbarkeits-Bug von ThoughtTrace beheben), plus dxcam-/pyautogui-/PIL-Grenzfälle unter Last; Crash-Log nach Härtung neu analysieren – Ziel: 0 native Abstürze |
| 11.4 | **README_DEV.md erweitern:** neue Werkzeuge, Rechte-Stufen, Scheduler-Persistenz, Web-Auth – ohne bestehende Kapitel umzuschreiben |
| 11.5 | **Sicherheits-Finish:** Verbindungs-Selbsttest (Web ausschließlich mit Token, Tier-3-Verweigerung remoten, Anmeldepfad-Sperre Testfall), keine Anmeldedaten in Logs (grep-Audit) |
| 11.6 | **Build/Release-Check:** `build_exe.bat` + `Jarvis.spec` mit neuen Modulen (scheduler.py, windows_commands.py) bauen; EXE-Kaltstart auf sauberem Rechner testen; Versions-Notizen |

**AK:** Alle Tests grün; Benchmarks dokumentiert; Night-Log ohne native Crashes; EXE baut und läuft; Doku fortgeschrieben.

---

## 4. Reihenfolge & Meilensteine

| Meilenstein | Jobs | Begründung |
|---|---|---|
| **M1 Fundament** | Job 1 (Rest: Baseline) → **Job 4** → Job 3 | Rechte-Stufen zuerst, damit neue Werkzeuge (3, 5, 6) direkt klassifiziert registriert werden; Job 1-Baseline misst den Ausgangszustand |
| **M2 Fähigkeiten** | Job 5 → Job 6 → Job 3 (Rest) | Dateiagent + Windows-Tiefe auf gesichertem Rechtssystem; run_command erst nach Job 4 |
| **M3 Wahrnehmung & Bedienung** | Job 2 → Job 7 → Job 8 | Agentkern-Härtung vor autonomie-abhängigen Aufträgen; Audio/Bildschirmsteuerung baut auf Fenster-/Prozesssteuerung (Job 6) auf |
| **M4 Autonomie & Fernzugriff** | Job 9 → Job 10 | Scheduler braucht Rechtestufen + Toast; Web-Front braucht Scheduler-Daten |
| **M5 Härten & Release** | Job 11 | Nur einmal am Ende der Kette |

Jeder Meilenstein endet mit: Testsuite grün, `PROGRESS.md` aktualisiert, kurzer Demo-Bericht mit prüfbaren Beispielen.

---

## 5. Risiken & Gegenmaßnahmen

| Risiko | Auswirkung | Gegenmaßnahme |
|---|---|---|
| Native Abstürze (dxcam/pyautogui) | App-/Web-Ausfall | Thread-Isolation + Timeout + mss-Rückfall (Job 8.5); Ziel über Job 11.3 |
| Windows-Versionen (10/11) bei winsdk-APIs | Features nur teilweise | Immer Alternativpfad (Twinkle Tray, Hotkeys) + saubere Fehlermeldung |
| Komplexität der Toolliste (~95 → >110) | Tool-Auswahl-Qualität sinkt | nur dynamische Auswahl beibehalten; neue Tools über Alias/Stichwort-Filter sichtbar machen; keine aufblähende System-Prompt-Liste |
| Scheduler/Reminder kollidieren mit Bestätigungen | Hängende Pläne | Tier-Regeln im Routinelauf, Timeout pro Auftrag, Abbruch-Fallback (Satz „Aufgabe pausiert“) |
| Rechtssystem zu streng (Frustration) | Web wird unbrauchbar | Tier 1 groß halten; Verhalten per Einstellungen regulierbar; Fehlermeldung nennt die fehlende Stufe |
| Webzugriff-Freigabe falsch konfiguriert | Fremdzugriff aufs System | Standard = „nur lesen“; aktivierbare Stufen nur nach Passwort-Token; Auth für statische Routen |
| Änderungen an doppelt vorhandenen Kopien | Falsche Datei bearbeitet | Nur in `jarvis-app\jarvis-app\` arbeiten; Pfad-Check vor jedem Arbeitspaket |

---

## 6. Anhang: Rechte-Stufen-Matrix (Ausgangs-Set; verfeinert in Job 1.3/4)

- **Tier 1 – Lesen/Sicher (alle Quellen):** `system_info`, `get_clock`, `search_files`, `read_file`, `list_windows`, `list_processes`, `network_info`, `media_now_playing`, `get_weather`, `wiki_summary`, `look_at_screen`, `list_audio_devices` (Job 7), `list_installed_apps` (Job 6), `shutdown_timer_cancel` (harmlos)
- **Tier 2 – Verändernd (lokal frei; remote nur mit Bestätigung, konfigurierbar):** `open_app`, `open_url`, `start_program`, `play_music`, `play_local_music`, `set_app_volume`, `set_brightness`, `set_wallpaper`, `copy_file`, `rename_file`, `zip/unzip`, `click_ui_element`, `send_keys`, `set_audio_device`, `winget install/uninstall`, `disable_startup_app`, `screen_record`, `notify`, `move_to_recycle_bin` (rückholbar)
- **Tier 3 – Zerstörend/System (nur lokal + Bestätigung):** `delete_file`, `empty_recycle_bin`, `kill_process`, Herunterfahren/Neustart/Standby, `run_command`, `set_radio`
- **Immer gesperrt (jede Quelle):** kritische Prozesse (`safety.py`), Anmelde-/Geheimnispfade (`is_credential_path`), Skript-Dateien aus Downloads bzw. Systempfaden (`is_script_file`/`is_dangerous_path`)

---

## 7. Offene Fragen an den Auftraggeber (vor Umsetzung klären)

1. **Fernzugriff-Standard:** Web/Telegram „nur lesen“ als Werkseinstellung oder Tier 2 mit Bestätigung erlaubt?
2. **`run_command` überhaupt gewünscht?** Wenn ja: mit welcher minimalen Befehlsklasse als Einstieg? (Empfehlung: nur Informations-Befehle: `systeminfo`, `ipconfig`, `tasklist`, …)
3. **Winget-Bridge** installieren/deinstallieren ja/nein?
4. **Lokale Musikwiedergabe** zusätzlich zur bestehenden Play-Music-Funktion ja/nein?
5. **Dateimanager-Lite (10.5)** ja/nein oder spätere Priorisierung?
6. **Doppelte Kopien** (`jarvis/`-Datenspeicher, `Neuer Ordner`-Backup): unverändert lassen bis Abschluss, danach auf Wunsch archivieren?
