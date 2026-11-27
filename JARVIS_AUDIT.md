# JARVIS_AUDIT.md – Vollständige Projektanalyse und Funktionsaudit

**Projekt:** JARVIS – lokaler Windows-PC-Agent (PySide6, Whisper/Piper/Kokoro, LM-Studio/Gemini, Qt-UI, Bridges).
**Audit-Zeitpunkt:** 05.11.2026.
**Typ:** Analyse-only (keine Implementierungen, keine Reparaturen, keine neuen Abhängigkeiten, keine Änderungen an bestehenden Dateien).

---

## 1. Gesamtübersicht der Projektfunktionen

Jarvis umfasst derzeit (Stand nach der Audit-Auswertung des Quellcodes und der bisherigen
Arbeitspakete Jobs 1–6):

- **Agent Core:** zentrale Aufgabenplanung/ -Ausführung über LLM + Tool-Calling; Memory-Pfad,
  Fallback-Pfad, Hauptschleife, Presets, Parallel-Pool (Jobs 2/4.x).
- **Sprachsteuerung:** Wake-Word (OpenWakeWord), STT (faster-whisper), TTS (Piper/Kokoro/Edge),
  Audio-Cues, Push-to-Talk/Barge-in.
- **LLM:** LM-Studio Streaming + Fallback, Retries, Tool-Calling, Gedächtnis-Anbindung.
- **ToolRegistry:** 110 Tools registriert (Stand 05.11.2026: Tier 1 = 38, Tier 2 = 63, Tier 3 = 9);
  Tiers, Quellen-Policy, Audit-Log, Verify-Hook, Bestätigungen.
- **Windows-Steuerung:** Apps/Fenster steuern, Maus/Tastatur/Text/Hotkeys, Screenshots+OCR+UIA,
  Systeminfo, Lautstärke, Helligkeit (WMI + Twinkle), Medien (Spotify/Youtube/QMediaPlayer lokal).
- **Dateisystem:** Suche, Kopieren, Umbenennen, Papierkorb, ZIP, Duplikate, Binärdetektion,
  Suchbericht, Such-Gate (Jobs 5.x).
- **Medien:** lokale Wiedergabe via QMediaPlayer (seit 05.11.2026: `play_local_music` + Control),
  Streaming-Medien via Spotify/Youtube.
- **Web-/Mobile-/Remote:** Web-Bridge mit Auth (Job 4.5), Telegram, RTC/Satellite, Web-UI.
- **Daten:** Langzeitgedächtnis (SQLite/FTS5), Settings, Presets, Reminders/Scheduler (offen).
- **GUI:** Chat-Widget, HUD, Tray, Quick-HUD, Toasts (seit 06.1), Settings-Dialog.

## 2. Status jeder Funktion

Auswertung nach Kategorien – Statusnachweis durch Implementierung + Tests bzw. offen/nachweisbar:

| Kategorie | Funktion | Status |
|---|---|---|
| Agent Core | Mehrstufige Ausführung (Loop/Fallback/Preset/Parallel) | **TEILWEISE** (siehe 3) |
| Agent Core | Autonome Selbstplanung ohne Nutzer-Schritte | **FEHLT / OFFEN** (Scheduler Job 9) |
| Spracherkennung | Whisper + Wake-Word + TTS | **TEILWEISE** (Baseline vorhanden) |
| LLM | Tool-Calling, Streaming, Retry, Fallback | **TEILWEISE** (LM-Studio-Pfad; Gemini-Anbindung bruecken offen) |
| Registry | Tiers/Audit/Verify/Quellen | **VOLLSTÄNDIG** (Jobs 4.x) |
| Registry | Anzahl Tools | **TEILWEISE** (110 registriert, Klassifikation nachwachsend) |
| Windows-Steuerung | Apps/Fenster/Input/System/Helligkeit/Vollstaendig | **TEILWEISE** (Prozesse Job 6.4 offen) |
| Windows-Steuerung | Prozessliste/Kill | **FEHLT** (AP 6.4 offen) |
| Windows-Steuerung | UIA-Elementsteuerung | **FEHLT** (AP 8.2 offen; uiautomation installiert, ungenutzt) |
| Dateisuche | Suche/Gate/Bericht | **VOLLSTÄNDIG** (Jobs 5.x) |
| Musik | Lokale Wiedergabe/QMediaPlayer | **TEILWEISE** (seit 05.11.2026 umgesetzt; Streaming offen) |
| Helligkeit/Lautstaette/System | Helligkeit WMI+Twinkle; Lautstaette | **TEILWEISE** |
| Web-App/mobile | Web-UI + Bridge-Auth | **TEILWEISE** |
| Erinnerungen/Wecker | Scheduler | **FEHLT** (Job 9 offen) |
| Memory/Datenbank | Memory, Settings, Presets | **TEILWEISE** |
| GUI | Toast | **TEILWEISE** (seit 06.1; winsdk-Desktop-Toast offen) |
| Sicherheit | Enforcement/Audit/Verify/Auth | **TEILWEISE** (Residualrisiken aus 5) |

Begriffshinweis: „VOLLSTÄNDIG" = implementiert **und** durch Tests/nachvollziehbare Pfade belegt;
„TEILWEISE" = vorhanden mit Einschränkungen; „FEHLT" = nicht implementiert; „UNGESPERRT" = Code vorhanden,
tatsaechliche Funktionalitaet nicht ausreichend nachweisbar.

## 3. Agent-Core-Analyse

- **Mehrstufige Aufgaben:** Vorhanden – Hauptschleife mit Tool-Schritten, Fallback-Pfad,
  Memory-Pfad, Presets, Parallel-Pool (dokumentiert in Job 4.2-Protokoll).
- **Selbstständige Planung:** TEILWEISE – LLM plant ueber Tool-Calls; komplette autonome
  Selbstplanung ohne Nutzer-Schritte = offen (Scheduler/Job 9, Fokus-Mode-Automation).
- **Intermediate results:** TEILWEISE – Tool-Ergebnisse fließen in Folge-Schritte; Auswertung
  limitiert (keine komplexen Plan-Interpreter).
- **Error alternatives:** TEILWEISE – Fallback-Pfade; Retry nur ueber LLM/Verify-Mechanismen.
- **Success verification:** TEILWEISE – opt-in Verify-Hook fuer `open_app`/`type_text` (Job 4.4).
- **Interruption:** **VOLLSTÄNDIG** (`stop`/Fast-Path unterbrechen, getestet).
- **Context retention:** TEILWEISE – Memory + Presets; Langzeitgedaechtnis vorhanden.
- **Confirmation necessity:** **VOLLSTÄNDIG** (Tiers/remote/confirm, getestet).
- **Complex tasks without per-step user input:** TEILWEISE (Presets), nicht vollstaendig (Autonomie offen).

## 4. Windows-Steuerung-Analyse

- Programme starten/schliessen: **VOLLSTÄNDIG** (open_app/close_app, Tier 2).
- Fenster erkennen/wechseln: **VOLLSTÄCHT** (list_windows/focus_window/close_window; UIA offen).
- Maus/Tastatur/Text/Hotkeys: **TEILWEISE** (input_control; UIA-Elemente offen).
- Bildschirm erkennen/analysieren: **TEILWEISE** (capture/OCR/Vision; UIA offen).
- Systeminformationen: **VOLLSTÄNDIG** (system_info, battery, clock, volume…).
- Lautstaette: **TEILWEISE/VOLLSTÄNDIG** (set_system_volume/adjust; Job 7.5 offen).
- Helligkeit: **TEILWEISE** (WMI + Twinkle seit 05.11.2026; native WMI gesetzt/read).
- Laufende Prozesse: **FEHLT** (AP 6.4 offen; existierende Prozess-Checks nur indirekt).
- Visuelle Aktion-Verifikation: **TEILWEIS** (Job 4.4, opt-in open_app/type_text).

## 5. Sicherheitsanalyse

- Tool-Berechtigungen: **VOLLSTÄNDIG** (Jobs 4.1–4.3, 4.5): Tiers, Quellen, Audit, Verify.
- GUI/Remote-Regeln: **VOLLSTÄNDIG** (Job 4.2): GUI unbegrenzt (T3 confirm), remote nur T1, T2 mit Bestätigung.
- Fernzugriff/Auth: **TEILWEIS** (Web-Bridge Auth Job 4.5; Telegram/Web/Satellite Policies).
- Bestätigungen: **VOLLSTÄNDIG** (riskante Tools).
- Audit-Protokoll: **VOLLSTÄNDIG** (JSONL, Redaction, Rotation, Logfehler → Fail-closed).
- Datei-/Credential-Schutz: **TEILWEIS** (Job 5.6 Gate; Residualrisiken: Keyword-Substring-
  Credential-Erkennung, Content-Search-Read-before-Filter).
- Mögliche Umgehungen: dokumentierte Residualrisiken; Enforcement aktiv.

## 6. Tests und bekannte Probleme

- `test_stop_ui.py`: Logik OK, danach **bekannter Native-Crash** (Exit -1073740791 ≈ 0xC0000409
  FastFail) im Qt-Teardown → **KNOWN/PRE-EXISTING**, nicht durch aktuelle Aufträge verursacht.
- `test_theme_render.py`: Screenshots bis 07 OK, danach Crash (Settings-Dialog-Renderpfad), Exit
  `0xC0000409` → **KNOWN/PRE-EXISTING**.
- `test_parallel_tools.py`: Timing-Assertion (Startzeiten < 20 ms Abweichung) → **FLAKT/MARGINAL**, nicht sicher.
- pytest-Struktur: Projekt nutzt **eigenständige Skripte** (Top-Level-Asserter); pytest-Collection
  unbrauchbar (dokumentiert).
- `web_crash.log`: Kategorisierung offen (Job 11.3).
- Latenz/Benchmark: offen (Job 11.2).

## 7. Priorisierter Verbesserungsplan

- **Prio 1 – Muss:** Native Qt-Teardown-Crashes reduzieren; Residual-Sicherheitslücken (Credential-
  Keyword-Erkennung, Content-Filter); grundlegende Tool-/Agent-Verfügbarkeit.
- **Prio 2 – Agent Core / Windows-Steuerung:** Agent-Core-Abschluss (Selbstplanung, Fehlermeldungen,
  Verify-Abdeckung), Prozessliste/Kill (Job 6.4), Settings-Katalog (Job 6.3), UIA (Job 8).
- **Prio 3 – Coole Funktionen:** Erinnerungen/Wecker (Job 9), komplexe Medien-/Autonomie-Features.
- **Prio 4 – Später:** Komfort-/Erweiterungen.

Zusammenfassen in größere Arbeitspakete (nicht einzelne Kleinjobs).

## 8. Abschlussbericht (Struktur der Dokumentinhalte)

1. Gesamtübersicht der Projektfunktionen – s. Abschnitt 1.
2. Status jeder Funktion – s. Abschnitt 2.
3. Relevante Code-Dateien und Einstiegspunkte:
   - Agent: `jarvis/ai/agent.py`, `jarvis/ai/system_prompt.py`, `jarvis/ai/command_fallback.py`.
   - Registry: `jarvis/tools/registry.py`, `jarvis/tools/safety.py`.
   - Windows/Media: `jarvis/tools/screen_tools.py`, `jarvis/tools/media.py`, `jarvis/utils/sound.py`.
   - GUI: `jarvis/gui/main_window.py`, `jarvis/gui/toast.py`, `jarvis/gui/*`.
   - Sprache: `jarvis/voice/*`, `jarvis/tts/*`.
   - Bridge: `jarvis/bridge/*`, `jarvis/net/*`.
   - Speicher: `jarvis/memory/*`, `jarvis/config/settings.py`.
4. Fehlende/unvollständige Funktionen: Prozesse (6.4), Settings-Katalog (6.3), Erinnerungen (9.1),
   UIA (8.x), winsdk-Desktop-Toast, native Crashs.
5. Bekannte Fehler/Risiken: Abschnitt 6.
6. Agent-Core-Analyse: Abschnitt 3.
7. Windows-Steuerungsanalyse: Abschnitt 4.
8. Sicherheitsanalyse: Abschnitt 5.
9. Priorisierter Verbesserungsplan: Abschnitt 7.
10. Empfehlung für die schnellste sinnvolle Fertigstellung:
    - Kurzfristig: Native-Crash-Reduktion, Sicherheits-Residualn, Grundfunktionen stabilisieren.
    - Mittelfristig: Agent-Core schliessen, Windows-Steuerung vervollstaendigen, Toast/Medien-Helligkeit etc.
    - Langfristig: volle Autonomie (Scheduler, UIA, Web-App-MVP).

## 9. (siehe Abschnitt 7) – Priorisierter Verbesserungsplan

Siehe oben; zusammengefasst in Pakete statt Einzeljobs.

## 10. (siehe Abschnitt 8) – Empfehlung für die schnellste sinnvolle Fertigstellung

Empfehlung: Fokus auf Stabilitaet (Qt-Teardown-Crashs), dann Agent-Core- und Windows-Steuerungs-
Vervollstaendigung, danach Cool-Features (Erinnerungen etc.), dann volle Autonomie.

---

**Hinweis zur Audit-Methodik:** Analyse basiert auf Quellcode-Read, bisherigen Testausfuehrungen
(Jobs 4.x–6.1/6.2) und Dokumentation (ROADMAP.md, PROGRESS.md). Keine Implementierungen, keine
Reparaturen, keine neuen Abhaengigkeiten, keine Aenderungen an bestehenden Dateien. Nur dieses
Ergebnis-Dokument (`JARVIS_AUDIT.md`) wurde erstellt.
