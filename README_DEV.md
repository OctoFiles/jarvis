# Jarvis – Quellcode & Weiterentwicklung

Dies ist der komplette Quellcode von Jarvis (lokaler KI-Sprachassistent, Python + PySide6).
Hier steht, wie du ihn zum Laufen bekommst und weiterentwickelst. Für die **reine Nutzung**
ohne Programmieren siehe `README_FRIEND.md`.

## 1. Voraussetzungen
- **Windows** (der Code nutzt Windows-spezifische Dinge: pycaw, pywin32, winsdk).
- **Python 3.12** von https://python.org (bei der Installation "Add to PATH" anhaken).
- **LM Studio** von https://lmstudio.ai – Jarvis denkt nicht selbst, er nutzt ein Modell darin.
  (Tab *Search* → Modell laden, z. B. `Meta Llama 3.1 8B Instruct`; Tab *Local Server* → *Start Server* auf Port 1234.)

## 2. Einrichten
Im Ordner mit `main.py` eine Eingabeaufforderung öffnen und:

```
pip install -r requirements.txt
```

## 3. Starten (aus dem Quellcode)
```
python main.py
```
oder einfach `run_jarvis.bat` doppelklicken.
- Beim **ersten Start** lädt Jarvis automatisch das Whisper-Spracherkennungs-Modell (Internet).
- Stimme (Piper) und Wake-Word werden bei Bedarf automatisch heruntergeladen; vorhandene Dateien unter `JarvisData/models/` werden genutzt.
- Alle Daten (Gedächtnis, Logs, Screenshots) liegen in `JarvisData/` neben dem Projekt.

> Du kannst den Datenordner auch überschreiben: `set JARVIS_ROOT=PFAD` vor dem Start.

## 4. Eigenständige .exe bauen
`build_exe.bat` doppelklicken (braucht PyInstaller – ist in `requirements.txt`).
Hinweis: Die EXE nutzt die GPU-Spracherkennung nur, wenn die `nvidia-*-cu12`-DLLs
mit ins Bundle wandern. `Jarvis.spec` sammelt sie automatisch ein, sofern die
Pakete installiert sind; ohne sie fällt Jarvis in der EXE auf die CPU zurück.
Ergebnis: Ordner `dist\Jarvis\` mit fensterloser `Jarvis.exe` + eingebauten Modellen.
Die Modelle werden automatisch aus `JarvisData\models` kopiert.

## 5. Tempo / Latenz
Die Wartezeit bis zur Antwort entsteht an drei Stellen. Alle drei sind einstellbar:

- **Spracherkennung (größter Posten).** Auf der CPU braucht `small` für einen kurzen
  Befehl auf einem Ryzen 5 2600 rund 5-7 s, auf der Grafikkarte ~0,4 s. Dafür sorgen die
  Pakete `nvidia-cublas-cu12` und `nvidia-cudnn-cu12` (in `requirements.txt`); Jarvis findet
  die DLLs selbst (`_register_cuda_dlls` in `jarvis/voice/stt.py`). Einstellung:
  `whisper_device` = `cuda` (oder `auto` = GPU probieren, sonst CPU) und
  `whisper_compute` = `int8_float32`.
- **Modell.** Über `api_base_url`/`model_name` in `JarvisData/data/config.json`.
  Schnell und stabil sind die Lite-Modelle (z. B. `gemini-3.5-flash-lite`, ~1,5 s bis zum
  ersten Wort). Wichtig: `reasoning_effort` NICHT bei Googles OpenAI-kompatibler
  Schnittstelle setzen - sie antwortet dann mit einem leeren Stream (der Client filtert
  das Feld für `googleapis.com` automatisch weg).
- **Denkblöcke.** `<thinking>` verzögert die sichtbare Antwort, weil der Text erst nach dem
  Block erscheint. Der System-Prompt (`jarvis/ai/system_prompt.py`) hält ihn deshalb kurz.

- **Tool-Kontext (Prompt-Größe).** Jarvis kennt rund 95 Werkzeuge. Sie alle in jeden
  Prompt zu schreiben, kostet mehrere Tausend Tokens. Deshalb gilt:
  - *Fast-Path:* Reine Plauderei („Wie geht es dir?“, „Erzähl mir einen Witz“) erkennt
    `ToolRegistry.needs_tools()` und geht **ohne Werkzeugliste** raus – der Prompt schrumpft
    von ~39.000 auf ~1.000 Zeichen (gemessen: ~200 ms schnelleres erstes Wort).
  - *Gefilterte Auswahl:* Bei Aktionen schickt `ToolRegistry.select_tools()` nur die
    passenden Werkzeuge mit (Kern + Stichwörter + `_TOOL_ALIASES`, das sind Alltagsworte
    wie „lauter“, „akku“, „fenster“). Typisch 11-30 statt 95 Tools.
  - *Sicherheitsnetz:* Passt gar nichts (unbekannte Formulierung), kommt absichtlich die
    Vollauswahl mit – lieber langsam als kaputt. Abschalten lässt sich beides über
    `tool_filter_enabled` in den Einstellungen.

- **Whisper-Modell wird automatisch geladen.** Ist das gewählte Modell (z. B.
  `medium`, ~1,5 GB) noch nicht im HuggingFace-Cache und sind Downloads erlaubt,
  lädt `jarvis/voice/stt.py` es vor dem Laden über `huggingface_hub` herunter –
  mit Größen-/Prozentmeldung im Log statt eines stummen Hängers. Voraussetzung
  ist die Einstellung „Automatische Downloads erlauben“; ein Fehlversuch wird
  5 Minuten gemerkt, damit nicht jeder Sprachbefehl erneut 1,5 GB anstößt. Der
  Download läuft in einem eigenen Thread, ist wiederholbar (vorhandene Dateien
  bleiben) und wird nach dem Laden geprüft (`model.bin` > 1 MB). Aufnahme und
  Transkription laufen ohnehin im `VoiceController`-Thread (VAD), nie im
  GUI-Thread. Das Modell ist in den Einstellungen wählbar (`tiny` … `large-v3`);
  auf der CPU ist `small` weiterhin die schnellste sinnvolle Wahl, `medium`
  lohnt sich vor allem mit GPU. Test: `tests/test_whisper_download.py`.
- **Direktbefehle ohne Modell.** Klare Befehle brauchen kein LLM und antworten in
  ~0,03 s statt ~1 s: Dateisuche/-liste („suche die Datei urlaub“, „welche Dateien
  sind im Ordner Projekte“), Uhrzeit/Datum, Akku und einfaches Rechnen. Erkannt wird
  das in `jarvis/ai/command_fallback.py` (`detect_file_command`, `detect_instant_safe`);
  `Agent._process` führt das Werkzeug sofort aus und überspringt den LLM-Aufruf.
  `search_files` ist zusätzlich `terminal=True`: Das Ergebnis geht direkt als Antwort
  zurück, ein zweiter LLM-Durchlauf entfällt. Test: `tests/test_direct_commands.py`.
- **HTTP/2 und Verbindungs-Pooling.** `jarvis/ai/lm_studio_client.py` nutzt einen
  persistenten `httpx.Client` mit `http2=True`: Google/Gemini verhandelt per ALPN
  HTTP/2 (mehrere Streams über eine Verbindung, kein neuer TCP/TLS-Handshake pro
  Anfrage). Server ohne h2 (LM Studio lokal) fallen automatisch auf HTTP/1.1 mit
  Keep-Alive zurück. Beim Start loggt der Client einmalig das echte Protokoll
  (`LLM-Verbindung: HTTP/2 ...`). Voraussetzung: `httpx[http2]` (in
  `requirements.txt`). `warmup()` baut die Verbindung schon beim Start auf.
- **Parallele Tool-Aufrufe.** Liefert das Modell mehrere unabhängige Aktionen als
  JSON-Array (`[{"tool": ...}, {"tool": ...}]`, auch in einem ```json-Block oder
  als `{"tools": [...]}`), führt `Agent._run_calls_parallel` sie gleichzeitig in
  einem `ThreadPoolExecutor` aus (max. 4 Threads) und fasst die Ergebnisse
  zusammen. Riskante oder ungültige Aufrufe bleiben bewusst sequenziell, damit
  die Bestätigung in der richtigen Reihenfolge kommt. Die Qt-Signale werden erst
  nach dem Einsammeln im Agenten-Thread emittiert. Test:
  `tests/test_parallel_tools.py`.
- **Sprechpause (`silence_after_speech`, Standard 2,6 s).** `VoiceController._capture()`
  beendet eine Äußerung erst nach dieser Ruhezeit. 1,2 s haben Sätze mitten im Satz
  abgeschnitten. Der Wert ist in den Einstellungen („Sprechpause“) live änderbar.
  Jede Aufnahme loggt Grund und Länge: `Aufnahme beendet: 6.1 s Audio nach 2.6 s Pause`.
  Ein Whisper-Stop-Befehl während der Ausgabe gilt nur noch bei **mindestens zwei
  Wörtern** und nur, wenn der Mitschnitt lauter ist als das eigene Echo – sonst hat
  Whisper aus Stille „Stop.“ halluziniert und Antworten grundlos abgebrochen.
  Beim Start des Antwort-Fensters wird die Gate-Warteschlange geleert; sonst lagen
  dort die Frames der gerade gesprochenen Frage und lösten sofort einen falschen
  Barge-In aus – die GUI brach die frische Anfrage per `agent.request_cancel()` ab
  und Jarvis antwortete nie (`tests/test_voice_pause.py`).
- **Qt-Signale immer vollständig emittieren.** `chat_system = Signal(str, bool)` wurde
  an drei Stellen mit nur einem Argument emittiert. PySide6 wirft dann einen
  `TypeError` im Worker-Thread: der Thread stirbt, `_fastpath_busy` bleibt True und
  Jarvis nimmt keine Eingabe mehr an („Jarvis verarbeitet noch eine Anfrage“).
  Die Worker setzen `_finish_fastpath()` jetzt im `finally`; `tests/test_signal_arity.py`
  prüft statisch alle `emit()`-Aufrufe gegen ihre Signal-Signatur.

Messen lässt sich alles mit `python -m tools.latency_bench` (LLM) und
`python -m tools.voice_probe` (Whisper/Piper); beide liegen im Projektordner über `jarvis-app/`.
Der Regressionstest für die Tool-Auswahl ist `tests/test_tool_fast_path.py` – er prüft,
dass keine Aktion ohne Werkzeug läuft und jedes erwartete Werkzeug in der Liste steht.
`tests/test_parallel_tools.py` prüft Mehrfach-Aufrufe, echte Parallelität und den
Risiko-Schutz; `tests/test_direct_commands.py` den LLM-freien Direktpfad.

## 5b. Betriebssystem-Schicht (Windows und Linux)

Jarvis läuft auf **Windows** und **Linux** (Nobara/Fedora, CachyOS/Arch,
Wayland und X11). Alles, was sich zwischen den Systemen unterscheidet, steht
in **`jarvis/utils/platform_compat.py`** – nicht in den Tool-Modulen:

| Aufgabe | Funktion(en) |
|---|---|
| Datei/URL öffnen | `open_path`, `open_uri` |
| Programme finden/starten | `desktop_entries`, `launch_by_name`, `find_executable`, `system_settings_command` |
| Fenster | `focus_window`, `close_window`, `set_window_state`, `move_window`, `list_windows`, `window_control`, `move_all_windows` |
| Lautstärke | `get_system_volume`, `set_system_volume`, `mute_system`, `set_microphone_mute`, `set_app_volume` |
| Medien | `media_action`, `media_seek` (Linux: MPRIS) |
| Audio-Effekte | `play_audio_file_async`, `play_wav_bytes`, `stop_audio` |
| Screenshot/Helligkeit/Funk | `grab_screen_to_file`, `get_brightness`/`set_brightness`, `set_radio` |
| System | `power_action`, `lock_screen`, `empty_trash`, `set_system_theme`, `set_wallpaper`, `set_autostart` |

Regel für neue Werkzeuge: erst eine Funktion mit **beiden** Zweigen in
`platform_compat` ergänzen, dann im Tool nur noch aufrufen. Fehlt unter Linux
ein Hilfsprogramm, liefert die Funktion eine Meldung mit dem passenden
`dnf`/`pacman`-Befehl (`install_hint`), statt eine Ausnahme zu werfen.

Details, Backend-Tabelle und Wayland-Grenzen: **`README_LINUX.md`**.

**Python:** 3.11–3.13 sind die erprobten Versionen. Python 3.14 (Nobara 44)
läuft ebenfalls; `requirements.txt` wählt dort automatisch eine neuere
`onnxruntime`-Version, weil es für 1.20.1 keine 3.14-Wheels gibt.

## 6. Projektstruktur (Kurzüberblick)
- `main.py` – Einstiegspunkt (erstellt `QApplication` + `MainWindow`).
- `jarvis/gui/` – Oberfläche: `main_window.py`, `chat_widget.py` (Sprechblasen).
- `jarvis/gui/plasma/` – die aktuelle Oberfläche: `core.py` (Kern), `mindmap.py` (Äste),
  `radial.py` (Schnellmenü), `stage.py` (Komposition), `palette.py` (Farben/Maße).
- `jarvis/config/settings.py` – Alle Pfade/Daten (zentrale `JARVIS_ROOT`).
- `jarvis/voice/` – Aufnahme, Wake-Word (`wake_gate.py`), STT (`stt.py`).
- `jarvis/tts/` – Sprachausgabe (Piper, `piper_tts.py`).
- `jarvis/ai/` – Agent/LLM-Anbindung (LM Studio), Befehlserkennung, Gedächtnis.
- `jarvis/tools/` – Werkzeuge des Agents (Dateien, Fenster, Erinnerungen, Einstellungen …).
- `jarvis/utils/`, `jarvis/ocr/`, `jarvis/audio/` – Hilfsfunktionen.

## 6a. Mini-Widget und Ressourcen-Wächter

| Baustein | Datei | Aufgabe |
|---|---|---|
| Mini-HUD | `gui/quick_hud.py` | frameless Widget (Status, Sprechen, Schnellbefehl), 400 × 156 px |
| Tray-Punkt | `gui/tray_status.py` | zeichnet das Symbol (64 px, transparenter Grund) je Zustand und Pegel neu |
| Tray-Logik | `main_window._setup_tray`, `_toggle_quick_hud` | Klick öffnet/schließt das HUD, `widget_mode = false` öffnet das Fenster |
| Schließen | `main_window.closeEvent` | `widget_mode = true` → nur ins Tray; sonst beenden |
| Wächter-Logik | `tools/system_guardian.ResourceWatch` | reine Logik: Grenzwerte, Hysterese, Cooldown – ohne Qt testbar |
| Messung | `SystemGuardian._resource_round` | RAM (psutil), GPU-Temp und CPU-Temp (`tools/hardware.py`) |

Der Wächter warnt **einmal** pro Überschreitung: Hysterese (Grenze − 3) und
Cooldown (30 min) verhindern Dauerfeuer. Ein Rechner mit LM Studio und Chrome
steht oft dauerhaft bei 90 %+ RAM — deshalb ist die Standardgrenze 95 % und
die Wiederholung erst nach einer halben Stunde. Warnungen
laufen über `resource_warning` → `MainWindow._on_resource_warning` (Chatzeile,
`tray.showMessage`, Ansage). Grenzen und Abstand stehen in den Einstellungen
und greifen nach dem Speichern ohne Neustart (`_start_guardian_watch`).

## 7. Tipps zum Weiterprogrammieren
- Neue Agent-Werkzeuge: in `jarvis/tools/` anlegen und in `jarvis/tools/registry.py` registrieren.
- UI-Animationen: `jarvis/gui/orb_widget.py` (State-Maschine in `STATE_STYLES`).
- Einstellungen: `jarvis/config/settings.py` (Dataclass `Settings`) + `settings_dialog.py`.
- Tests: `tests/` (z. B. `pytest tests`).

## 8. Oberfläche: Plasmakern statt Kopfzeile

Die Oberfläche besteht nur noch aus einem Zentralwidget, `JarvisStage`
(`jarvis/gui/plasma/stage.py`). Alte Kopfzeile, Seitenspalten und das GIF sind
entfernt; `main_window._build_ui` legt nur noch Verweise auf die Bühne an,
damit die restliche Logik unverändert bleibt.

| Baustein | Datei | Aufgabe |
|---|---|---|
| Kern | `plasma/core.py` | atmende Amber-Kugel, 0,5 Hz idle / 3 Hz sprechend |
| Äste | `plasma/mindmap.py` | wachsen per OutCubic aus dem Kern, auto-einklappen nach 10 s |
| Schnellmenü | `plasma/radial.py` | die vorhandenen Knöpfe (Mikro, Stimme, Daten, Ruhe, ⚙, Stopp, Verlauf löschen) |
| Denkprozess | `plasma/thoughts.py` | verblassende Zeilenliste am linken Rand (max. 300 × 240 px) |
| Icons | `gui/icons.py` | alle Symbole aus der Windows-Icon-Schrift, eingefärbt im Theme |
| Bühne | `plasma/stage.py` | Hintergrund, Statuszeile, Eingabeleiste, Chat-Schublade |
| Farben | `plasma/palette.py` | die einzige Stelle für Amber-Töne und Maße |

**Tempo:** Alle Verläufe sind einmal in QPixmaps vorgerendert und werden pro
Frame nur skaliert gezeichnet. Der Timer läuft nur bei sichtbarem Fenster und
schaltet bei teuren Frames automatisch von 30 auf 20 fps herunter
(`_interval` in `core.py`). Die Rückkehr auf 30 fps passiert mit Hysterese
(unter 11 ms Frame-Kosten) direkt im nächsten Tick – vorher blieb die Animation
nach einer kurzen teuren Phase bis zum nächsten Statuswechsel ruckelig. Der Kern
selbst ist vollständig transparent, das Widget ist deshalb 1,9-mal so groß wie
die sichtbare Kugel.

**Wann geht ein Ast auf?** `JarvisStage.reveal_for_text()` prüft Stichworte
("CPU", "Akku" → System; "Datei", "Analyse" → Dateien; "Gedächtnis",
"erinnere" → Gedächtnis; "Recherche", "Wetter" → Recherche; "Musik", "spielt"
→ Medien). `reveal_tool()` bildet zusätzlich jedes ausgeführte Werkzeug auf
einen Ast ab und schreibt Ergebnis + Detail an die Endknoten. Ein Ast
verschwindet nach 10 s ohne neue Daten von selbst; ein Klick auf den Kern
öffnet das Schnellmenü, ein Klick daneben schließt es.

**Chat:** Der Verlauf liegt in einer Schublade, die standardmäßig zu ist
(Pfeil rechts in der Eingabeleiste).

**Denkprozess:** Steht als verblassende Liste oben links auf der Bühne
(`ThoughtTrace`). Sie füllt sich, sobald `agent.thought_ready` Text liefert,
und blendet sich 7 s nach der Antwort von selbst aus. Das Feld bleibt klein
(Schrittweite: neueste Zeile unten, hell; ältere nach oben hin schwächer);
der vollständige Text steht zusätzlich im Panel der Chat-Schublade
(Einstellung `show_reasoning`).

**Systemwerte:** `tools/hardware.py` liest, was psutil unter Windows nicht
liefert (Prozessorname, Grafikkarte mit Auslastung/VRAM/Temperatur,
Laufwerke). `system_tools.system_info()` gibt deshalb **immer den kompletten
Stand** zurück – CPU, GPU, RAM, Datenträger, Akku, Laufzeit. Wer nach der CPU
fragt, bekommt die GPU mit; genau dafür steht Regel 20 im System-Prompt.

**Icons:** Jede Aktion hat ein Symbol aus `gui/icons.py` (Fluent Icons, Fallback
MDL2). `icons.icon(name)` liefert Normal- und Gedrückt-Zustand, `icons.apply()`
setzt beides auf einen Knopf.

**Lange Dateien:** Läuft das Modell mitten im Tool-JSON an die Antwortgrenze,
parst `extract_tool_call` nichts – `tool_parser.looks_like_tool_call()` erkennt
die Form trotzdem. Der Agent zeigt dann **keinen** JSON-Text an, sondern schickt
einmal den Hinweis, die Datei in Teilen zu schreiben (`write_file` +
`append_file`). Test: `tests/test_truncation_retry.py`.

**Dateizugriff:** `file_tools.allowed_roots()` erlaubt den Arbeitsordner und die
eigenen Ordner Dokumente, Desktop, Downloads, Bilder, Musik, Videos. Alles andere
bleibt gesperrt; die Fehlermeldung sagt das ausdrücklich ("keine fehlende
Systemberechtigung"), damit das Modell nicht von Rechten redet.

`list_files` und `search_files` durchsuchen den Ordner **rekursiv** (`os.walk`) und
liefern Name, Größe und Datum. `search_files` kann nach Name, Glob (`*.pdf`) oder
Inhalt (`content=true`) suchen. Damit eine Suche im ganzen Benutzerordner nicht
minutenlang läuft, gilt: 8 s Zeitlimit, höchstens 250 Treffer (Suche: 60),
übersprungene System-/Cache-Ordner (`.git`, `node_modules`, `venv`, `AppData` …)
und niemals Zugangsdaten (`*.env`, `id_rsa`, `credentials*`, `*.key` …). Pfad-Aliase wie
„Dokumente“ werden auf den echten Ordnernamen abgebildet. Tests:
`tests/test_file_tools.py`.

**Tests:** `tests/test_plasma_ui.py` prüft Aufbau, Intent-Erkennung, Werkzeug-Äste,
automatisches Einklappen, Menü, Schublade und Ruhemodus – ohne echtes Fenster
(`QT_QPA_PLATFORM=offscreen`). `tests/test_system_icons.py` prüft den
Systemüberblick (inkl. GPU-Zeile) und dass jedes Icon wirklich Pixel malt.

Viel Erfolg! Fragen zum Code gerne an den Autor.
