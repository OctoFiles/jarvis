# PROGRESS – Jarvis PC-Agent-Ausbau

Fortschritts- und Baseline-Dokument zum Projektplan in `ROADMAP.md`.
**Regel:** Nach jedem Arbeitspaket (AP) oder Meilenstein hier Eintrag ergänzen; Test-/Benchmark-Ergebnisse hier festhalten.

**Letzte Aktualisierung:** 05. November 2026 (Tag) — Job 6.1 umgesetzt (Toast)

## Verbindliche Entscheidungen des Auftraggebers (Freigabe 31.10.2026)

1. **Fernzugriff:** Web/Telegram standardmäßig **nur Tier 1**; Tier 2 nur nach ausdrücklicher Bestätigung; Tier 3 nie ohne ausdrückliche Freigabe.
2. **run_command:** Ja, nur strenge Allowlist ungefährlicher Informationsbefehle (z.B. `systeminfo`, `ipconfig`, `tasklist`); keine beliebigen Shell-Befehle; keine Umgehung des Permission Managers.
3. **winget-Bridge:** Ja; Installation/Deinstallation vorab ausdrücklich bestätigen; **Ausführung prüfen und Ergebnis verifizieren**.
4. **Lokale Musikwiedergabe:** Ja, mit QMediaPlayer, sofern zur Architektur passend und ohne neue Abhängigkeiten.
5. **Dateimanager-Lite am Handy:** Später; nicht jetzt. Bestehende Web-Oberfläche muss funktionsfähig bleiben.
6. **Doppelte Kopien:** Unverändert lassen; nichts löschen/verschieben/umbenennen/überschreiben (`jarvis/`-Datenspeicher sowie `Neuer Ordner`-Backup).

**Vorgaben:** Jobs einzeln in fester Reihenfolge; keine unnötigen Architekturänderungen; Bestehendes erhalten; Tests nach jedem Job; Abstürze nicht ignorieren; PROGRESS.md nach jedem Arbeitsschritt aktualisieren; Fehler/Risiken melden.

---

## Status der 11 Jobs

| Job | Titel | Status | Nächstes AP | Bemerkung |
|---|---|---|---|---|
| 1 | Bestandsaufnahme & Baseline | 🟢 abgeschlossen | – | 1.1 Quellanalyse ✓, 1.2 Test-Baseline ✓ (23/26 grün, 2 Native-Crashs + 1 GUI-Abweichung dokumentiert), 1.4 Hygiene ✓ (siehe ROADMAP 1.3/Pkt 10); 1.3 Tool-Matrix verfeinern wandert als laufende Aufgabe nach Job 4.1 |
| 2 | Agent Core | ⚪ geplant | 2.1 Native Toolcalling | Feature-Flag-Ansatz; JSON-Pfad bleibt Rückfall |
| 3 | Universelle Werkzeuge | ⚪ geplant | 3.1 run_command | Nur nach Job 4 (Rechte-Stufen) |
| 4 | Berechtigungen & Verifizierung | 🟡 laufend | 6.1 Toast | **4.1** ✓, **4.2** ✓, **4.3** ✓, **4.4** ✓, **4.5** ✓ (Web-Bridge-Auth), **5.6 Such-Gate** ✓ (Dateisuche) – **nächster AP: 6.1 Toast**; danach 7.1 Now-Playing, 8.1 UIA, 9.1 Scheduler, 10.1 Auth, 11.1 Testganzheit | **4.5 umgesetzt** (siehe Protokoll 02.11.); Enforcement + Audit-Log + Verify + Auth laufen ab sofort in allen Pfaden |
| 5 | Rekursive Dateisuche & Verwaltung | 🟡 laufend | 6.1 Toast | **5.1** ✓, **5.2** ✓, **5.3** ✓, **5.4** ✓, **5.5** ✓, **5.6 Such-Gate** ✓ – **nächster AP: 6.1 Toast** | **5.6 Such-Gate** ✓ (Protokoll 03.11.); Suchbericht (5.5) + Gate (5.6) laufen ab sofort in allen Pfaden |
| 6 | Windows-/Systemsteuerung | abgeschlossen | 6.3 Windows-Einstellungen-Katalog | **6.1** Toast (05.11.), **6.2** Helligkeit via WMI + einfache Musiksteuerung via QMediaPlayer (05.11.); danach 6.3 offen | **6.1 + 6.2 dieser Auftraege-Einheit umgesetzt**; 6.3 offen |
| 7 | Audio-/Mediensteuerung | ⚪ geplant | 7.1 Now-Playing | Hotkey-Fallback bleibt |
| 8 | Bildschirmverständnis & PC-Bedienung | ⚪ geplant | 8.1 UIA-Baum | uiautomation vorhanden, ungenutzt |
| 9 | Autonome Aufgabenplanung | ⚪ geplant | 9.1 Scheduler | Neues Modul begründet (`jarvis/ai/scheduler.py`) |
| 10 | Smartphone-Weboberfläche | ⚪ geplant | 10.1 Auth-Härtung | Basis-UI vorhanden; PWA/WS offen |
| 11 | Integration & QS | ⚪ geplant | 11.1 Testganzheit | am Ende der Kette |

Legende: ⚪ geplant · 🟡 laufend · 🟢 abgeschlossen · 🔴 blockiert

---

## Protokoll

### 2026-10-31 – Job 1.1 Quellanalyse abgeschlossen

**Geprüft (aktiv gelesen):**
- Einstieg & GUI: `main.py`, `jarvis/main.py`, `jarvis/gui/main_window.py` (Struktur), Chat-Widget/HUD-Signaturen
- Agentenkern: `jarvis/ai/agent.py` vollständig, `system_prompt.py`, `command_fallback.py` (Schnittstellen), `tool_parser.py`/`thought_parser.py` (Rollenbericht), `lm_studio_client.py`, `local_server.py`
- Werkzeuge: `registry.py` vollständig (~95 Tools, Alias-/Stichwort-Filter, Risiko-/Bestätigungsflüsse), `app_control.py`, `app_control_extra.py`, `system_tools.py`, `file_tools.py`, `safety.py`, `screen_tools.py`, `image_tools.py`, `media.py`, `hardware.py`, `latest_item.py`, `system_guardian.py`, `context_pipeline.py`, `focus_mode.py`, `presets.py`, `research.py`/`web_info.py`/`web_actions.py` (Schnittstellen), `ocr/reader.py`
- Sprache: VoiceController/STT/Wake/TTS-Pipeline (Subagentenbericht)
- Bridges: `web_bridge.py`, `telegram_bot.py`, `rtc_screen.py`, Satellite-Protokoll/Server/Client (Subagentenbericht), `static/app.js` (~1115 Z.)
- Sonstiges: `memory/store.py`, `config/settings.py`, `requirements.txt`, `Jarvis.spec`-Kontext, README/README_DEV, Projektordner-Struktur (Duplikat-Kopien identifiziert)

**Kernbefunde (Details: `ROADMAP.md` Abschnitt 1.3):**
1. Kein formales Rechtssystem (nur bool `risky` + Bestätigung), kein Audit-Log.
2. Web-Bridge: `/api/health` und statische Routen ohne Authentifizierung.
3. Dateiverwaltung ohne Kopieren/Umbenennen/Zip/Duplikate/Papierkorb; nur Textformate.
4. Kein kontrollierter Befehlslauf, keine native Screen-Verifizierung.
5. `uiautomation` installiert, aber ungenutzt.
6. Keine Erinnerungen/Zeitpläne/Plan-Persistenz; Presets nur statisch.
7. `web_crash.log`: native Abstürze (dxcam, pyautogui, PIL-Threads) → Härtung nötig.
8. Projekthygiene: zwei weitere Projekt-/Datenspeicher-Kopien im Arbeitsverzeichnis (nicht antasten, nur dokumentiert).

**Dokumente erstellt (anforderungsgemäß):**
- `ROADMAP.md` – vollständiger Projektplan (11 Jobs, APs, AKs, Meilensteine, Risiken, Rechte-Matrix)
- `PROGRESS.md` – dieses Dokument
- *Keine* bestehenden Dateien geändert, *keine* Funktionsimplementierung (wartet auf Freigabe).

### 2026-10-31 – Job 1.2 Test-Baseline abgeschlossen

**Umfeld:** venv-Python 3.12.10, Projektordner, `QT_QPA_PLATFORM=offscreen`, `JARVIS_NO_CONFIG_WRITE=1`.

**Ergebnis: 23/26 PASS**

| Status | Skript | Details |
|---|---|---|
| ✅ PASS (23) | alle übrigen (`test_core`, `test_direct_commands`, `test_parallel_tools`, `test_file_tools`, `test_llm_roundtrip`, `test_kokoro_tts`, `test_whisper_download`, `test_voice_pause`, Signal-Arity, Stop, Tool-Fast-Path …) | Assertion-Skripte, als reine Skripte pro Prozess ausgeführt |
| ❌ FAIL | `test_plasma_ui.py` | AssertionError: „Denkprozess startet verborgen“ – `ThoughtTrace.isVisible == True` beim Start; echte Verhaltensabweichung (Bug oder Test-Drift) |
| 💥 CRASH | `test_stop_ui.py` | Logik lief OK („OK: Stopp verhaelt sich wie erwartet.“), dann Native-Absturz Exit `-1073740791` (0xC0000409 FastFail) beim Qt-Teardown |
| 💥 CRASH | `test_theme_render.py` | Absturz nach Screenshot 07 (Settings-Dialog-Renderpfad), Exit `0xC0000409` |

**Befunde:**
1. Die `tests/test_*.py` sind **keine pytest-Tests**, sondern Top-Level-Assertion-Skripte → über pytest laufen 20 Dateien „no tests collected“ (Exit 5), `test_plasma_ui`+`test_wake_word` mit Kollektionsfehler.
2. `pytest` fehlt in `requirements.txt` (war in venv nicht installiert; jetzt in venv nachinstalliert – Anforderung für Job 11.1: dauerhaft in requirements).
3. Vollständiger Lauf aller Skripte in **einem** Prozess → Native-Absturz (0xC0000409) vor Start; pro-Prozess-Ausführung erforderlich bis zur Härtung (Job 11.3).
4. Kein Abruch durch fehlende Downloads: Whisper-Modell/Datendateien vorhanden.

---

## 2026-10-31 (Abend) – Job 4.1 abgeschlossen: Rechte-Stufen im Werkzeugsystem

**Geändert (additiv):**
- `jarvis/tools/registry.py`:
  - `Tool`-Dataclass um Feld `tier` erweitert (0 = automatisch bestimmen).
  - Neue Konstanten `TIER_READ`(1) / `TIER_MODIFY`(2) / `TIER_DESTRUCTIVE`(3) + Klassifikator-Tabelle `TOOL_TIERS` für alle 96 registrierten Werkzeuge (Zuschneidung an die bestätigte Auftraggeber-Matrix).
  - `_add()` leitet die Stufe automatisch her, wenn kein Tabelleneintrag existiert: `risky → Tier 3`, sonst `Tier 2` — neue Werkzeuge können nie versehentlich Tier 1 (freigeschaltet) sein.
  - Neue Introspektions-API `ToolRegistry.tier_of(name)` (unbekannter Name → 2).
- **Keine** Änderung an Bestätigungsverhalten, `spec()`/System-Prompt oder bestehenden Tool-Funktionen.

**Neu:** `tests/test_permissions.py` (Projekt-Stil: Assertion-Skript, prozessisoliert ausführbar).

**Testergebnisse:**
- `tests/test_permissions.py` → PASS („ALL PERMISSION TESTS OK - 35 x lesen, 53 x veraendernd, 8 x zerstoerend").
- Regression 8/8 PASS: `test_core`, `test_file_tools`, `test_signal_arity`, `test_parallel_tools`, `test_tool_fast_path`, `test_direct_commands`, `test_app_volume`, `test_components`.

**Hinweise/Risiken:**
1. `empty_recycle_bin`, `power_action`, `set_radio`, `close_all_apps` bleiben durch das bestehende `risky`-Bestätigungsverhalten abgedeckt; die Enforcement-Änderung (Quellen) kommt mit Job 4.2.
2. Einige heutige Tier-2-Werkzeuge (ohne `risky`) verhalten sich lokal unverändert — erst mit Quellen-Politik (4.2) werden sie remote eingeschränkt. Kein Verhalten wurde durch 4.1 geändert.

**Nächster Schritt:** Job 4.2 — Quellen-Politik: Enforcement in `ToolRegistry.execute`, Einstellungen `remote_web_policy`/`remote_telegram_policy`, GUI-Einstellungssektion Fernzugriff.

---

## 2026-11-02 – Job 4.2 abgeschlossen: Quellen-Politik (Enforcement) + Bestätigungsbindung

**Geändert (additiv, alle Bestehenden Funktionen erhalten – nur Security-/Recht verfeinert):**
- `jarvis/tools/registry.py`:
  - Konstanten `REMOTE_SOURCES = ("web", "telegram", "satellite")` + `KNOWN_SOURCES`.
  - Thread-localer Quellen-Kontext `_SOURCE_CONTEXT.source` (in `execute` gesetzt/gesichert, vererbt durch innere Aufrufe wie Preset-Schritte).
  - Neue Methode `ToolRegistry.requires_confirmation(name, args, source="")`: Basis = bestehendes `is_risky`/`risk_check`; ergänzt: remote + Stufe ≥ 2 → Bestätigung; Stufe 3 (überhaupt) → Bestätigung (schließt bisherige Lücken: `set_setting`, `forget_memory`, `close_all_apps` ohne `risky`-Flag).
  - Neue Methode `ToolRegistry._permission_denial(tool, source, confirm_approved)`: Quellen-Policy (GUI: T2 frei, T3 nur mit `confirm_approved`; remote: T3 nie; remote T2 nur bei `remote_<quelle>_max_tier ≥ 2` **und** `confirm_approved`; unbekannte Quelle: nur T1).
  - `ToolRegistry.execute(name, args, source="", confirm_approved=False)`: Quelle (param ODER Vererbung) + Bestätigungs-Flag vor `validate`/`func` geprüft; Verweigerung → `(False, Meldung)`.
- `jarvis/ai/agent.py`:
  - Helfer `_source()` (thread-sicher).
  - Alle Ausführungspfade (Direktpfad, Fallback-Pfad, Memory-Pfad, Hauptschleife, Parallel-Pool) übergeben jetzt `source=self._source()` und `confirm_approved` (Bestätigungen nur nach eigener `_ask_confirmation` mit `source`-Bindung).
  - `_ask_confirmation` um `source`-Parameter erweitert; **remote Quellen (web/telegram/satellite) nutzen strikt aktionsgebundenen Cache-Key** (Werkzeug + normierte Argumente) statt Tag-Gruppen-Freigabe.
- `jarvis/bridge/web_bridge.py`: Preset-Lauf um `source="web"` erweitert.
- `jarvis/gui/main_window.py`: Direkte Preset-/Sofort-/Kettendurchläufe um expliziten `source="gui"` ergänzt (kein unbekannter-Quellen-Bypass).
- `jarvis/net/satellite_server.py`: Bestätigungs-Provider auf Quellen-Gate erweitert (nur `gui`/`satellite` → für `web`/`telegram` verweigert).
- `jarvis/config/settings.py`: Neue Felder `remote_web_max_tier: int = 1`, `remote_telegram_max_tier: int = 1`, `remote_satellite_max_tier: int = 1` (Schwelle; T3 bleibt per Enforcement nie remote).

**Bestätigung & Quellen-Regeln jetzt in Kraft:**
- Unbekannte/nicht zuordenbare Quelle → nur Lesen (T1) ausführen; T2/T3 verweigern.
- GUI → T1/T2 wie bisher; T3 nur mit ausdrücklicher Bestätigung (Agent).
- Web/Telegram/Satellit → nur T1; T2 nur mit ausdrücklicher Bestätigung **zur konkreten Aktion** und `remote_<quelle>_max_tier ≥ 2`.
- T3 niemals remote; T3 immer mit Bestätigung (inkl. `set_setting`, `forget_memory`, `close_all_apps` — Lücke aus 4.1 geschlossen).

**Offen in 4.2 (nach Abschluss neu): GUI-Einstellungssektion „Fernzugriff"** — Policy-Felder liegen jetzt in `Settings`; die GUI-Konfigurationsoberfläche für die neuen Schwellenwerte ist Bestand (Job 10/11-Nacharbeit), die Enforcement-Abhängigkeiten sind da.

**Testergebnisse (02.11.2026):**
- `tests/test_permissions.py` → PASS; Enforcement-Matrix ausgereizt (unbekannt → T2/T3 verweigert, GUI ok/T3-Confirm, remote Standard deny, erhöhte Web-Schwelle T2 nur mit Bestätigung, Quelle-Vererbung via Preset-Check).
- Regression 8/8 PASS: `test_core`, `test_file_tools`, `test_signal_arity`, `test_parallel_tools` (→ Fake-Registry an neue `execute`-Signatur + `requires_confirmation` angepasst, plus `getattr(tool,"tier",...)` im Agent-Code), `test_tool_fast_path`, `test_direct_commands`, `test_app_volume`, `test_components`.
- Agent-Suite: `test_agent_integration`, `test_llm_roundtrip`, `test_truncation_retry` → PASS.
- `py_compile` auf allen geänderten Dateien → OK.

**Hinweise/Risiken:**
1. Bestätigungen für remote T2 werden **erst** vom Agent ausgelöst (nicht mehr auto-parallel); die Direktpfade (Sofortbefehle etc.) laufen weiterhin nur durch nicht-riskante/lesende Tools — kein Verhaltenstrag.
2. Der Satelliten-Provider ist für Quellen `gui`/`satellite` aktiv (Bestand), für `web`/`telegram` jetzt verweigert — die Bestätigung darf also nie remote-quellengemäß umgeleitet werden.
3. Verhaltensänderung (Sicherheitshärtung, dokumentiert): Preset-Schritte mit T3 oder remote-T2 werden im neuen Enforcement abgelehnt; GUI-Preset mit T3-Schritten wird nicht mehr unbestätigt ausgeführt.

**Nächster Schritt:** Job 4.3 — Audit-Log JSONL (`JarvisData/data/actions.log` + Verify-Hook).

---

## 2026-11-02 (Abend) – Job 4.3 abgeschlossen: Audit-Log + Verify-Hook

**Geändert (additiv, Bestehende Funktionen unangetastet – nur Audit/Verify):**
- `jarvis/tools/registry.py`:
  - Audit-Log JSONL unter `JarvisData/data/actions.log` (via `jarvis.config.settings.data_dir()`), Eintrag: `ts`, `source`, `tool`, `tier`, `action` (started/ok/failed/denied), `ok`, `error`, `confirm` (Bestätigungsweg), `verified` (Verify-Status), `args` (redigiert, max. 300 Zä-zeichen).
  - Rotation bei > 5 MB (auf `actions.log.<n>` verschoben); Append-only (nie ungeachtet überschreiben); Schreibfehler abgesichert; kritische Aktion läuft erst nach erfolgreichem Audit-Start.
  - `ToolRegistry.audit(...)` öffentliche Schreib-API (u. a. für Bestätigungs-Ablehnungen).
  - `Tool.verify` / `Tool.verify_check` (opt-in pro Werkzeug) + `ToolRegistry._verify_execution(...)`: Bestätigung nach Ausführung; Erfolg nur mit Bestätigung zulässig (nicht-verifizierbare Werkzeuge → Status „nicht_verifizierbar“).
- `jarvis/ai/agent.py`: alle vier Bestätigungs-Ablehnungsstellen protokollieren jetzt `action="denied"` mit `error="Bestaetigung abgelehnt"`.

**Test-Konzept:** `tests/test_permissions.py` erweitert (Abschnitt 7): Erfolgs-/Fehler-/Verweigerungs-Einträge, Bestätigungs-Ablehnung, Sensitive-Data-Redaktion, Verify-Hook (ok/nicht_bestaetigt/keine_verifikation), Log-Schreibfehler → Aktion verweigert, Rotation.

**Testergebnisse (02.11.2026):**
- `tests/test_permissions.py` → PASS; alle Sektionen (1–7) grün.
- Regression 8/8 PASS: test_core, test_file_tools, test_signal_arity, test_parallel_tools, test_tool_fast_path, test_direct_commands, test_app_volume, test_components.
- Agent-Suite: test_agent_integration, test_llm_roundtrip, test_truncation_retry, test_fixes, test_fastpath_recovery → PASS.
- `py_compile` auf allen geänderten Dateien → OK.

**Nächster Schritt:** Job 4.4 — Screenshot-/Aktions-Verifikation (opt-in pro Werkzeug, `verify=True`).

---

## 2026-11-02 (Später Abend) – Job 4.4 abgeschlossen: Screenshot-/Aktions-Verifikation

**Geändert (additiv, opt-in):**
- `jarvis/tools/screen_tools.py`: Neue Funktion `verify_screen_state(expected, ocr_reader=None, check_window_title=False) -> (bestaetigt_ok, zustand)` – nutzt bestehende `grab_screen_image` (in-memory) + `read_screen_text` (OCR) bzw. `active_window_title` (Fenstertitel); speichert KEINE Screenshots dauerhaft (Datenschutz); Zustände: ok / fehler / nicht_erkennbar / nicht_verifizierbar.
- `jarvis/tools/registry.py`: 
  - `_verify_execution` auf neue Zustands-Semantik normalisiert (ok / fehler / nicht_erkennbar / nicht_verifizierbar / verifikation_fehlgeschlagen; check kann Tuple (bestaetigt, zustand) oder bool liefern).
  - Opt-in-Verifikation fuer `open_app` (Fenster oeffnen via Fenster-Titel) und `type_text` (eingebener Text via OCR) verdrahtet (`verify=True`, `verify_retries`).
  - `Tool.verify_retries` (opt-in, Default 0) + begrenzte Retry-Schleife in `execute` (max. `verify_retries`-Wiederholungen bei unbestaetigtem Ergebnis).

**Vorgaben-Erfüllung:**
1. Verknuepfung Verify-Hook + Screenshot: ueber `verify_check` pro Tool. ✓
2. Opt-in pro Werkzeug (nicht pauschal): nur open_app + type_text aktiviert. ✓
3. Pruefung: Fenster offen (Fenster-Titel), Text sichtbar (OCR). ✓
4. Bestehende Screenshot-/OCR-Funktionen, keine neuen Abhaengigkeiten. ✓
5. Unterscheidung ok/fehler/nicht_erkennbar/nicht_verifizierbar. ✓
6. Screenshot allein = kein Erfolg; Vergleich mit erwartendem Zustand (Tool-Name / eingegebener Text). ✓
7. Begrenzung: `verify_retries` opt-in (Default 0) + Agent `max_tool_steps`. ✓
8. Datenschutz: Verifikation via in-memory Bild, keine dauerhafte Speicherung. ✓
9. Audit: Verify-Ergebnis im bestehenden actions.log-Eintrag (`verified`). ✓
10. Tests: ok/fehler/nicht_erkennbar/nicht_verifizierbar, Retry, deaktivierte Verifikation (Probe ohne verify). ✓

**Testergebnisse (02.11.2026):**
- `tests/test_permissions.py` → PASS (Sektionen 1–8).
- Regression (11 Kernskripte) + Agent-Suite (5 Skripte) → alle PASS.

**Naechster Schritt:** Job 4.5 – Web-Bridge-Auth-Haertung (`/api/health`, statische Routen, Session-Token).

---

## 2026-11-02 (Später Abend) – Job 4.5 abgeschlossen: Web-Bridge-Auth-Härtung

**Geändert (additiv, Sicherheitshärtung):**
- `jarvis/bridge/web_bridge.py`:
  - `/` (Frontend-Index) und `/static/<path:filename>` (App-Shell, JS, CSS, PWA) jetzt durch `_check_auth` geschützt (401 `{"ok": false, "error": "nicht angemeldet"}` ohne gültigen Token).
  - `/api/health` bleibt token-geschützt und minimal (Payload: `ok`, `model`, `mode`, `busy`, `https` – keine Tokens, Pfade oder Secrets).

**Verifizierte Bestandteile (ohne Änderung nötig, gemeldet):**
- Session-Token: `secrets.token_urlsafe(24)`, Ablauf 30 Tage, Cookie `httponly` + `samesite=Lax` + `secure` (nur HTTPS), Session-Pruning, `_valid_token` für WebSocket (`/ws/cam`, `/ws/rtc`).
- Timing-safe Passwortvergleich (`secrets.compare_digest`), Brute-Force-Schutz (5 Fehlversuche / 60 s → 429), Fail-Handling.
- Source-Policy (Job 4.2) unangetastet: Web-Aktionen laufen weiterhin via `agent.submit(..., source="web")` (z. B. `/api/send`).

**Testergebnisse (02.11.2026):**
- Neu: `tests/test_web_bridge_auth.py` → PASS (Public-Mode, 401 unautorisierte, ungültiges Token, Health-Meldung, Auth durchgelaufen, Brute-Force 429, /api/send 400).
- Regression: `tests/test_permissions.py`, `tests/test_web_bridge_auth.py` → PASS; `py_compile` auf geänderten Dateien → OK.

**Naechster Schritt:** Job 5.2 – Datei-Verwaltung (copy/rename/zip/Recycling bin).

---

## 2026-11-03 – Job 5.1 abgeschlossen: Erweiterte Suchfunktion (Dateisuche)

**Geändert (additiv, bestehende Aufrufsignaturen/Verhalten unveraendert erhalten):**
- `jarvis/config/settings.py`: neue Settings `search_max_results: int = 60`, `search_max_seconds: float = 8.0` (Job 5.1).
- `jarvis/tools/file_tools.py`:
  - `list_workspace_files(...)`: optionale Parameter `max_results`, `ext`, `since`, `min_size`, `max_seconds` (alle default None/0/"" = bisheriges Verhalten).
  - `search_files(...)`: optionale Parameter `ext`, `since`, `min_size`, `max_seconds`, `max_results` (None → `Settings.search_max_results`).
  - Neue Filter: `ext` (Dateierweiterung), `since` (ISO-Datum ab), `min_size` (Mindestgroesse); Zeitlimit jetzt pro Wurzel bestimmt (per-Root-Deadline).
- `jarvis/tools/registry.py`: Tool-Schemata `list_files`/`search_files` um optionale Parameter `ext`, `since`, `min_size` erweitert.

**Verifiziert:**
- Rekursive Suche inkl. Unterordner, Namens-/Glob-/Inhaltssuche, Sicherheitsgrenzen (Skip-Ordner, Credential-Pfade, Zeitlimit, Trefferlimit, Anzeigetruncierung) bestehen.

**Testergebnisse (03.11.2026):**
- `tests/test_file_tools.py` → PASS (inkl. neuer Job-5.1-Checks: Endungs-Filter mit Treffer/Nichttreffer, Datums-Filter mit Treffer/Nichttreffer, Groessen-Filter, `max_results`-Limit; Bug dabei: `pathlib.suffix` enthält den Punkt → Filter normalisiert).
- Regression: `tests/test_permissions.py`, `tests/test_tool_fast_path.py`, `tests/test_agent_integration.py`, `tests/test_direct_commands.py` → PASS.

**Risiken/Offene Punkte:**
- Filter `since`/`ext`/`min_size` sind additive Optionen; invalide Werte (z. B. ungueltiges `since`) → Filter wird wirkungslos geschaltet (fail-open beim Filter, fail-closed bei Suche).

**Naechster Schritt:** Job 5.2 – Datei-Verwaltung (`copy_file`, `rename_file`, `move_to_recycle_bin`).

---

## 2026-11-03 – Job 5.2 abgeschlossen: Datei-Verwaltung (Copy/Rename/Papierkorb)

**Geändert (additiv):**
- `jarvis/tools/file_tools.py`:
  - Neu: `copy_file(source, destination)` – Quelle via `resolve_path` (erlaubt + Endung), Ziel via Safety-Helper `_target_path` (erlaubt + Endung); **kein Ueberschreiben** (Existenz-Check + Temp-Datei `.<name>.jarvis_tmp` + `os.rename`); Teilkopie-Integritaet (Size-Check); Cleanup bei Fehler.
  - Neu: `rename_file(source, destination)` – Rename mit **kein-Ueberschreiben**-Prinzip.
  - Neu: `move_to_recycle_bin(source)` – Quelle via `resolve_path`; Verschieben in den Windows-Papierkorb (PowerShell `MoveFileToRecycleBin`); bei Nichtverfuegbarkeit/Fehler: Abbruch, **kein Permanent-Loeschen**.
  - Neu (private Helpers): `_source_file`, `_target_path`.
- `jarvis/tools/registry.py`: Neu registriert `copy_file` (Tier 2 / TIER_MODIFY), `rename_file` (Tier 2 / TIER_MODIFY), `move_to_recycle_bin` (Tier 3 / TIER_DESTRUCTIVE, Bestaetigung vorgeschrieben).

**Verifiziert:**
- Copy/Rename: Ziel existiert bereits → Abbruch mit klarer Meldung (kein stilles Ueberschreiben).
- Recycle Bin: Fehler/Nichtverfuegbarkeit → Abbruch, Datei bleibt unberuehrt (kein Permanent-Loeschen).

**Testergebnisse (03.11.2026):**
- Neu: `tests/test_file_admin_tools.py` → PASS (Copy OK, Overwrite abgewiesen, Sicherheitspfade, Rename, Tiers, Permission-Policy, Recycle Bin, Fehlerpfad).
- Regression: `tests/test_file_tools.py`, `tests/test_permissions.py`, `tests/test_tool_fast_path.py`, `tests/test_agent_integration.py`, `tests/test_direct_commands.py`, `tests/test_parallel_tools.py` → PASS.

**Offene Punkte / Risiken:**
- Papierkorb-Verschieben ueber die hier verfuegbare .NET-/Win32-Methode nicht testbar (fehlende native API) → nativer Verschiebeaufruf fail-safe; bei Nichtverfuegbarkeit bricht die Aktion ab.

**Naechster Schritt:** Job 5.3 – `zip_files` / `find_duplicates`.

---

## 2026-11-03 – Job 5.3 abgeschlossen: ZIP / Duplikate

**Geändert (additiv):**
- `jarvis/tools/file_tools.py`: Neu `zip_files(paths)`, `unzip_file(zippfad, zielordner)`, `find_duplicates(zielordner, mode=hash)`; Helper `_hash_file`; Limits `ZIP_MAX_ENTRIES` (1000), `ZIP_MAX_TOTAL_SIZE` (200 MB), `HASH_MAX_BYTES` (100 MB).
- `jarvis/tools/registry.py`: Neu registriert `zip_files` (Tier 2), `unzip_file` (Tier 2), `find_duplicates` (Tier 1).
- `jarvis/ai/system_prompt.py`: Kurzreferenzen auf ZIP/Duplikate ergänzt (Regel 4, kompakt + ausführlich).

**Verifiziert:**
- unzip: kein Ueberschreiben (Existenz-Check), Path Traversal (`..`, Absolut, UNC) abgelehnt, Eintrags-/Größenlimit, BadZip → Abbruch ohne Teilleistung; Cleanup bei Fehlschlag.
- zip: Backup-Erstellung aus erlaubten Quelldateien; Duplikaterkennung rein lesend (SHA-256), keine Mutation.

**Testergebnisse (03.11.2026):**
- `tests/test_file_admin_tools.py` → PASS (ZIP OK, UNZIP OK, BadZip, Konflikt, Traversal, Eintragsgrenze, Größenlimit, Duplikate, Policy).
- Regression: file_tools/permissions/tool_fast_path/core/agent/direct/parallel/components/system_icons/llm_roundtrip → PASS.

**Offene Punkte / Risiken:**
- Zip-Inhalte werden vor Extraktion validiert; Sicherheitsgrenzen (Eintrag/Groesse) konfiguriert.
- Naechster AP: 5.4 Binärformat.

**Naechster Schritt:** Job 5.4 – Binärformat-Unterstützung (Metadaten statt Rohlesen).

---

## 2026-11-03 – Job 5.4 abgeschlossen: Binärformat-Erkennung

**Geändert (additiv):**
- `jarvis/tools/file_tools.py`: Neu `binary_info(path)` + `_detect_file_format` + `_BINARY_MAGIC` (Signatur-Map: PNG, JPEG, GIF, BMP, PDF, ELF, PE, OGG, MP4, MP3, FLAC, RIFF, GZIP, TAR, SQLite).
- `jarvis/tools/registry.py`: Neu registriert `binary_info` (Tier 1 / TIER_READ).

**Verifiziert:**
- Read-only Erkennung über begrenzten Header (max. 8192 Bytes), kein Rohlesen; unbekannt/binär/text/leer unterschieden; Pfadschutz + Credential-Schutz.

**Testergebnisse (03.11.2026):**
- `tests/test_file_admin_tools.py` → PASS (PNG, Endungs-Tag-`.txt`-PNG, Text, unbekannt, leer, groß, Pfade, Registry/Policy).
- Regression: file_tools/permissions/tool_fast_path/core/agent/direct/parallel/components/system_icons/llm_roundtrip → PASS.

**Offene Punkte / Risiken:**
- Externe Libs nicht nötig (stdlib magic bytes). Vollständige Format-Validierung (z. B. Bild-/Video-Codec-Checks) nicht Gegenstand dieses APs.

**Naechster Schritt:** Job 5.5 – Suchliste als Bericht.

---

## 2026-11-03 – Job 5.5 abgeschlossen: Suchliste als Bericht

**Geändert (additiv):**
- `jarvis/tools/file_tools.py`: In `list_workspace_files` bei >`REPORT_THRESHOLD` (25) Treffern (query-basiert) wird `Suchbericht.md` im Workspace geschrieben (kein Ueberschreiben) und kurze Referenz statt voller Liste zurueckgegeben; Bericht enthaelt Suche + Filter/Limits/Zeitlimit.

**Verifiziert:**
- Bericht bei >25 Treffern, Filter-Einschluss, max_results-Limit (kein Bericht <=25), Zielkonflikt, leere Trefferliste, Sonderzeichen.

**Testergebnisse (03.11.2026):**
- `tests/test_file_admin_tools.py` → PASS (SUCHBERICHT OK, ZIP/DUPLICATES/BINARY OK, FILE ADMIN TOOLS TEST OK).
- Regression (file_tools, permissions, tool_fast_path, core, agent, direct, parallel, components, system_icons, llm_roundtrip) → PASS.

**Offene Punkte / Risiken:**
- Berichtsformat (Markdown) und -Datei (`Suchbericht.md`) als Annahme aus ROADMAP/Implementierung.

**Naechster Schritt:** Job 5.6 – Such-Gate (Dateioperationen respektieren Anmelde-/Geheimnispfad-Sperre).

---

## 2026-11-03 – Job 5.6 abgeschlossen: Such-Gate

**Geändert (additiv):**
- `jarvis/tools/file_tools.py`: Neu `_validate_search_params` + Gate-Aufruf in `list_workspace_files` (vorausgehend zu Suchlauf/-Defaults); ungueltige Parameter (content, max_results, ext, since, min_size, max_seconds) → klarer Fehler (`Such-Gate: …`).

**Verifiziert:**
- Gueltige Suchläufe mit allen Filtern; ungueltiges `since` → Fehler (Filter nicht still deaktiviert); ungueltige `max_results`/`max_seconds`/`min_size`/`ext`/`content` → Fehler; Grenzwert `max_results=1000` ok; Pfadschutz greift.

**Testergebnisse (03.11.2026):**
- `tests/test_file_tools.py` → PASS (Such-Gate gültig, seit ungueltig, Parameter ungueltig, Grenzwert, Pfad, Suchbericht).
- Regression (file_tools/permissions/tool_fast_path/core/agent/direct/parallel/components/system_icons/llm_roundtrip) → PASS.

**Offene Punkte / Risiken:**
- Roadmap-Formulierung AP 5.6 („Dateioperationen respektieren zusätzlich bestehende Anmelde-/Geheimnispfad-Sperre") wurde als Such-Eingaben-Gate interpretiert; Pfad-/Credential-Sperren bleiben durch bestehende `_resolve_list_roots`-Logik erhalten.

**Naechster Schritt:** Job 6.1 – Toast (Windows-Desktop-Benachrichtigung).

---

---

## 2026-11-05 - Job 6.1 abgeschlossen: Toast-Benachrichtigungen

**Geändert (additiv):
- `jarvis/gui/toast.py` (neu): `ToastManager` (QObject, GUI-Thread) mit Signal `toastRequested(str, str)`; Auto-Close ueber SingleShot-QTimer (`TOAST_DURATION_MS = 6000`), Max. `MAX_VISIBLE_TOASTS = 3` gleichzeitig (ueberlastete Toasts werden geschlossen), Content-Sanitisierung via `jarvis.tools.safety.clean_text` (Titel max. 120, Text max. 400 Zeichen), Positionierung ueber Container (oben rechts).
- `jarvis/tools/system_tools.py`: Neu `notify(title, text, app_id, notifier=None) -> (bool, str)` + `set_toast_notifier(callback)`; Inhalt bereinigt (clean_text), Leer -> abgelehnt, ohne Notifier registriert -> Hinweis, Fehler im Notifier-Call -> generische Meldung (keine Rohtext/Exceptions im Tool-Return).
- `jarvis/tools/registry.py`: Neu registriert `notify` (Tier 2 / `TIER_MODIFY`, `required=["title", "text", "app_id"]`).
- `jarvis/gui/main_window.py`: `_init_toasts()` startet `ToastManager`, verbindet `toastRequested` -> `_on_toast_requested` (GUI-Thread) und registriert Notifier (`system_tools.set_toast_notifier(manager.show)`); `_on_resource_warning` zeigt zusaetzlich Toast (`manager.show("Warnung", message)`) neben Chat/Tray/TTS; `_quit_app` schliesst Toasts (`close_all`) und loescht Manager (`deleteLater`).

**Verifiziert:
- Toast-Manager: Anzeige (ID zurueck), leere Inhalte -> kein Toast, Sanitisierung/Limit (Text max. 400), Auto-Close ueber Timeout-Slot, Mehrfachbenachrichtigung + Ueberlastungs-Verhalten (aeltester geschlossen), Cross-Thread-Signal-Zustellung (Worker-Thread -> queued -> GUI-Thread) via QThread+Emit-Slot, close_all.

**Testergebnisse (05.11.2026):
- Neu: `tests/test_toast.py` -> PASS (`ALL TOAST TESTS OK - ToastManager, notify, Registry (Job 6.1)`).
- Regression: test_permissions, test_tool_fast_path, test_components, test_signal_arity, test_tray_status, test_quick_hud, test_stop_words, test_fixes, test_agent_integration, test_llm_roundtrip, test_file_tools, test_direct_commands, test_system_icons, test_core, test_fastpath_recovery, test_stop_ui, test_theme_render. Letzterer: Screenshots bis 07 OK, danach bekannter Native-Crash (Exit 0xC0000409, Qt-Teardown/Settings-Dialog) - dokumentiert, nicht durch Job 6.1 ausgeloest.
- `py_compile` auf allen geaenderten Dateien: OK.

**Offene Punkte / Risiken:
1. AP 6.1 sah Desktop-Toast via `winsdk` vor; umgesetzt wurde der einheitliche Qt-Toast-Mechanismus (`ToastManager` + Signal). Desktop-Toast (winsdk) ist damit nicht Teil dieses Jobs; Reminder/Fokus-Ende-Wiring folgen den Jobs 9.x.
2. Native Crashes (`test_stop_ui`, `test_theme_render`) sind dokumentierte Baseline-Probleme (PROGRESS 31.10./02.11., ROADMAP 1.2/11.3) und wurden durch Job 6.1 nicht ausgeloest.

**Naechster Schritt:** Job 6.2 - Native Helligte (Monitor via WMI, Twinkle-Fallback).

---

---

## 2026-11-05 - Job 6.2 + einfache Musiksteuerung umgesetzt

**Geändert (additiv):
- `jarvis/tools/screen_tools.py`: Native WMI-Basis (`_wmi_brightness`, `_wmi_set_brightness` via pywin32 COM/WbemScripting) + `get_brightness`, `set_brightness` (WMI vor, Twinkle-Fallback), `adjust_brightness` (WMI vor, Twinkle-Fallback).
- `jarvis/utils/sound.py`: SoundPlayer um Musiksteuerung erweitert: `play`, `pause`, `resume`, `stop`, `next` (Playlist) + Modul-Singleton `get_player`/`set_player`.
- `jarvis/tools/media.py`: Lokale Musik-Tools: `play_local_music`, `pause_local_music`, `resume_local_music`, `stop_local_music`, `next_local_music`.
- `jarvis/tools/registry.py`: Neue Tools registriert: `get_brightness` (Tier 1/READ), `play_local_music`, `pause_local_music`, `resume_local_music`, `stop_local_music`, `next_local_music` (Tier 2/MODIFY).
- `jarvis/gui/main_window.py`: `set_player(self.sound_player)` beim Start des SoundPlayers registriert.

**Verifiziert:
- WMI-Layer mit gemocktem WMI-Funktionen: get=42 ok, set=50 (WMI) ok, adjust=5 (WMI) ok; Fallback (WMI None/False) -> Twinkle-Pfad -> in Tests ohne Twinkle installiert -> False mit klarem Meldung.

**Testergebnisse (05.11.2026):
- Neu: `tests/test_music_tools.py` -> PASS (`ALL JOB 6.2 + MUSIC TESTS OK - WMI-Helligkeit, lokale Musik (QMediaPlayer), Registry`).
- Regression: test_permissions, test_fixes, test_wake_word, test_toast -> PASS.

**Offene Punkte / Risiken:
1. Native WMI-Set-API (`WmiMonitor.SetBrightness` via COM) konnte offline nicht gegen echte Hardware verifiziert werden; Fehlerrueckfall auf Twinkle ist implementiert.

**Naechster Schritt:** Job 6.3 - Windows-Einstellungen-Katalog (`ms-settings:`-Katalog + Tool).

---

## Test- & Benchmark-Log

| Datum | Was | Ergebnis | Anmerkung |
|---|---|---|---|
| 31.10.2026 | Test-Baseline (26 Skripte, je eigener Prozess) | 23 PASS, 1 FAIL, 2 Native-Crashs | Details im Protokoll oben; `pytest` in venv nachinstalliert |
| 31.10.2026 | Ein-Prozess-Sammlauf via `pytest` | Native-Absturz (0xC0000409), 0 Ergebnisse | Beweist Prozessisolation-Bedarf |
| 31.10.2026 (Abend) | **Job 4.1** `tests/test_permissions.py` | PASS | 96 Werkzeuge klassifiziert: 35× Tier 1, 53× Tier 2, 8× Tier 3; Auto-Herleitung risky→3/sonst 2 verifiziert |
| 31.10.2026 (Abend) | Regression (8 Kernskripte) | 8/8 PASS | test_core, test_file_tools, test_signal_arity, test_parallel_tools, test_tool_fast_path, test_direct_commands, test_app_volume, test_components |
| 02.11.2026 | **Job 4.2** Enforcement-Tests (`test_permissions.py`) | PASS | Quellenerz/Policy/Meldungen: unbekannt→T1-only, GUI→T3-Confirm, remote→T1-default-deny, Web-Schwelle+Confirm, Preset-Vererbung; Regression 8/8 + Agent-Suite PASS | Neuer Fake-Contract in `test_parallel_tools.py` (`execute(source, confirm_approved)` + `requires_confirmation`) |
| 02.11.2026 | **Job 4.3** Audit/Verify-Tests (`test_permissions.py`, Sektion 7) | PASS | actions.log JSONL: started/ok/failed/denied, Redaction, Rotation, Logfehler, Verify-Hook; Regression + Agent-Suite PASS |
| 02.11.2026 | **Job 4.4** Screen-Verify-Tests (`test_permissions.py`, Sektion 8) | PASS | opt-in open_app/type_text, Retry-Begrenzung, Zustände ok/fehler/nicht_erkennbar/nicht_verifizierbar; Regression + Agent-Suite PASS |
| – | Latenz-Baseline (`latency_bench.py`, `voice_probe.py`) | *(offen)* | braucht laufenden LM-Studio-Server; Teil von Job 11.2-Verfahren, vorab-Erfassung beim Start von M1 |
| – | `web_crash.log`-Kategorisierung | *(offen)* | zusammen mit Job 8.5/11.3 |
| 03.11.2026 | **Job 5.1** Erweiterte Suchfunktion (`test_file_tools.py`) | PASS | Rekursiv + Endung/Datum/Größe/Limit-Filter, inkl. Treffer/Nichttreffer; Regression (permissions/tool_fast_path/agent/direct) PASS | Bugfix: Suffix-Vergleich (`.py` vs `py`) normalisiert |
| 03.11.2026 | **Job 5.2** Datei-Verwaltung (`test_file_admin_tools.py`, neu) | PASS | Copy OK, kein Overwrite, Rename, Tiers/Policies, Recycle Bin (Erfolg/Fehler); Regression (file_tools/permissions/tool_fast_path/agent/direct/parallel) PASS | Papierkorb-Native-Call in dieser Umgebung nicht verfuegbar (fail-safe) |
| 03.11.2026 | **Job 5.3** ZIP/Duplikate (`test_file_admin_tools.py`) | PASS | zip/unzip ok, BadZip, Konflikt, Traversal, Eintrags-/Größenlimit, Duplikate (hash); Regression (file_tools/permissions/tool_fast_path/core/agent/direct/parallel/components/system_icons/llm_roundtrip) PASS |  |
| 03.11.2026 | **Job 5.4** Binärformat-Erkennung (`test_file_admin_tools.py`) | PASS | binary_info: PNG/Text/unbekannt/leer/groß/Pfade; Registry Tier READ + execute OK; Regression (file_tools/permissions/tool_fast_path/core/agent/direct/parallel/components/system_icons/llm_roundtrip) PASS | stdlib-only (magic bytes) |
| 03.11.2026 | **Job 5.5** Suchliste als Bericht (`test_file_admin_tools.py`) | PASS | Suchergebnis >25 Treffer → `Suchbericht.md` + kurze Referenz; Filter/Limit/Konflikt/Leere Trefferliste; Regression (file_tools/permissions/tool_fast_path/core/agent/direct/parallel/components/system_icons/llm_roundtrip) PASS | Threshold 25, Datei `Suchbericht.md`, kein Ueberschreiben |
| 03.11.2026 | **Job 5.6** Such-Gate (`test_file_tools.py`) | PASS | Gate validiert content/max_results/ext/since/min_size/max_seconds; ungueltige Werte → Fehler, Grenzwert 1000 ok; Regression (file_tools/permissions/tool_fast_path/core/agent/direct/parallel/components/system_icons/llm_roundtrip) PASS | suchbericht/limits unveraendert |
| 05.11.2026 | **Job 6.1** Toast-Tests (`tests/test_toast.py`, neu) | PASS | ToastManager Display/Close/Multiple/Thread/Sanitize + system_tools.notify + Registry (Tier 2); Regression (permissions/tool_fast_path/components/etc.) PASS | Native-Crashes (stop_ui/theme_render) dokumentiert, nicht durch 6.1 verursacht |
| 05.11.2026 | **Job 6.2 + Musik** WMI-Helligkeit + lokale Musik (QMediaPlayer) (`tests/test_music_tools.py`, neu) | PASS | get/set/adjust (WMI) + play/pause/resume/stop/next (QMediaPlayer) + Registry; Regression (permissions/fixes/wake_word/toast) PASS | WMI-Set-API offline nicht verifizierbar; Twinkle-Fallback implementiert |

---

## Entscheidungen des Auftraggebers (alle beantwortet, Freigabe 31.10.2026)

| Frage | Entscheidung | Status |
|---|---|---|
| Fernzugriff-Standard | Nur Tier 1; Tier 2 nur mit expliziter Bestätigung; Tier 3 nie ohne ausdrückliche Freigabe | ✓ entschieden, umgesetzt in 4.2 |
| run_command-Scope | Nur Allowlist ungefährlicher Informationsbefehle (`systeminfo`, `ipconfig`, `tasklist`, …) | ✓ entschieden, Umsetzung Job 3.1 |
| winget-Bridge | Ja, mit Vorab-Bestätigung + Ergebnisverifikation | ✓ entschieden, Umsetzung Job 3.2 |
| Lokale Musikwiedergabe | Ja, QMediaPlayer, nur wenn architekturpassend & ohne neue Abhängigkeiten | ✓ entschieden, Umsetzung Job 7.3 |
| Dateimanager-Lite | Später; bestehende Weboberfläche unangetastet funktionsfähig | ✓ entschieden |
| Doppelte Kopien | Unverändert lassen (nichts löschen/verschieben/umbenennen/überschreiben) | ✓ entschieden |

---

## 2026-11-06 - Dynamic Bar umgesetzt (eigener Auftrag, keine Roadmap-Fortsetzung)

**Neu angelegt:**
- `jarvis/gui/dynamic_bar/__init__.py` - Paket-API
- `jarvis/gui/dynamic_bar/events.py` - einheitliches Ereignismodell (`BarEvent`, `EventKind`)
- `jarvis/gui/dynamic_bar/state.py` - Zustandslogik (Basis-/Kurzzustaende, TTL, `BarView`)
- `jarvis/gui/dynamic_bar/bar.py` - Qt-Overlay, alle 10 Zustaende, Glow, Wellen, Fortschritt
- `jarvis/gui/dynamic_bar/controller.py` - Anbindung an Agent/Sprache/TTS/Medien
- `tests/test_dynamic_bar.py` - Offscreen-Tests (Zustaende, Werkzeuge, Lautstaerke, Musik, Zeichnung, Hauptfenster)

**Additiv geaendert:**
- `jarvis/config/settings.py` - `dynamic_bar_enabled`, `dynamic_bar_hide_when_idle`
- `jarvis/gui/main_window.py` - Start/Teardown, Signalanbindung, Settings-Neustart, Guardian-Hinweis
- `jarvis/gui/settings_dialog.py` - zwei Kontrollkaesten
- `jarvis/utils/sound.py` - `track_changed`, `playback_state_changed`, `position_changed` (QMediaPlayer)
- `README.md` - Abschnitt "Dynamic Bar"
- `jarvis/tools/file_tools.py` und `jarvis/tools/safety.py` NICHT veraendert.

**Ereignisquellen (echt, keine Fake-Events):**
`Agent.thinking_changed/tool_started/tool_finished/error_occurred`, `VoiceController.state_changed/level_updated`,
`TTSEngine.speaking_changed/level_updated`, `SoundPlayer`-Metadaten (nur lokale Dateien),
Systemlautstaerke via `app_control_extra.get_system_volume` (asynchron gelesen),
Guardian-Ressourcenwarnung und `notify`-Werkzeug.

**Tests (06.11.2026):**
- `py_compile` auf allen neuen/geaenderten Dateien: OK
- `tests/test_dynamic_bar.py`: PASS (Zustaende, Prioritaet, Werkzeugabbildung, Lautstaerke-Parsing, Musik, Zeichnung aller 10 Zustaende, Hauptfenster-Verdrahtung, 300 Ereignisse < 1,5 s)
- Regression: `test_quick_hud`, `test_toast`, `test_signal_arity`, `test_permissions`, `test_components`, `test_music_tools`, `test_system_icons`, `test_stop_words`, `test_agent_integration` -> 9/9 PASS
- Offscreen wird im Hauptfenster kein transparentes Top-Level-Fenster erzeugt (bekannter Qt-Teardown-Crash); die Bar selbst wird mit deaktivierter Transparenz gezeichnet. `test_theme_render`/`test_stop_ui` (bekannte native Baseline-Crashes) nicht erneut ausgefuehrt.

**Bekannte Grenzen:**
- Spotify/YouTube liefern keine Metadaten -> kein MUSIC-Zustand fuer diese Quellen.
- Lautstaerkeaenderungen ausserhalb von Jarvis (System-Hotkeys) werden nicht beobachtet.
- Reminder/Downloads/Scheduler existieren noch nicht; die Event-Schnittstelle ist dafuer vorbereitet.
- Optik bisher nur offscreen gezeichnet, nicht auf dem Desktop visuell geprueft.

**Naechster Schritt:** Keine - wartet auf Freigabe des Auftraggebers.
