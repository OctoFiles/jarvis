# Jarvis – Lokaler KI-Assistent für Windows 🎙️🧠🛠️🔊

[![GitHub Release](https://img.shields.io/github/v/release/OctoFiles/jarvis?label=Release)](https://github.com/OctoFiles/jarvis/releases)

> **Schnell installieren:** Fertige App herunterladen, LM Studio starten, loslegen –
> die einfache Anleitung für Windows und Linux steht in **[INSTALL.md](INSTALL.md)**.
>
> **Linux (Nobara/Fedora, CachyOS/Arch):** Jarvis läuft auch unter Linux -
> `./setup_linux.sh` und `./run_jarvis.sh`, Details und die
> Plattform-Unterschiede (PipeWire, MPRIS, KWin, Tesseract, Wayland-Grenzen)
> stehen in **[README_LINUX.md](README_LINUX.md)**.

Jarvis ist eine **kostenlose, lokale** Desktop-App (Windows und Linux), die deinen PC per
Sprache und Text steuert. Im Auslieferungszustand ist **kein API-Key enthalten**;
Jarvis läuft standardmäßig lokal. Für den optionalen Cloud-/API-Modus trägt
jeder Nutzer seinen eigenen Key in den Einstellungen ein:

| Aufgabe | Technologie (lokal & kostenlos) |
|---|---|
| Sprachmodell (KI) | **LM Studio** über OpenAI-kompatible API (`http://localhost:1234/v1`); optional Cloud-API mit eigenem Key |
| GUI | Python + **PySide6** (dunkles, modernes Design) |
| Sprache → Text (STT) | **faster-whisper** |
| Text → Sprache (TTS) | **Edge TTS** (Conrad/Florian, sehr natürlich), **Piper** (neuronale Stimmen, offline), **Kokoro** (deutsche Stimme „Martin", offline) – Fallback: Windows-SAPI via **pyttsx3** |
| Maus/Tastatur | **PyAutoGUI** |
| Bildschirm-OCR | **Tesseract OCR** (UB-Mannheim-Build) |
| Programme starten/beenden | `os.startfile`, Registry „App Paths“, Startmenü-Shortcuts, **psutil** |

> **Neuronale Stimme statt Roboterstimme:** Standardmäßig spricht Jarvis mit
> **Piper** (Stimme *de_DE Thorsten medium*, ~60 MB, wird beim ersten Vorlesen
> automatisch nach `JarvisData\models\piper` heruntergeladen). Die Stimme klingt
> natürlich und läuft komplett offline. Alternativ kann in den Einstellungen die
> klassische **Windows-SAPI-Stimme** (z. B. „Hedda“/„Katja“) gewählt werden.
> Lautstärke, Geschwindigkeit und SAPI-Stimme sind in den Einstellungen änderbar;
> fehlt das Paket `piper-tts`, greift Jarvis automatisch auf SAPI zurück.

---

## Funktionsumfang

- 💬 **Text-Chat** und 🎙️ **Sprachsteuerung** (Mikrofon-Button oder dauerhaftes Zuhören)
- 🔵 **Plasmakern**: amberfarbene Kugel, die live auf den Zustand reagiert
  (ruhig atmend = bereit, ringförmig aufgewühlt = hört zu, hell = denkt nach,
  pulsierend = spricht)
- 🗣️ **Wake Word „Hey Jarvis“**: Im Dauerbetrieb reagiert Jarvis auf das Wake Word,
  antwortet mit dem Film-Sound **„Ja Sir.“** (`sounds/ja_sir.mp3`) und führt danach
  den Befehl aus – entweder direkt im selben Satz („Hey Jarvis, öffne Chrome“)
  oder im nächsten Atemzug.
- 🛠️ **Kontrolliertes Tool-System** – das LLM darf *nur* diese Tools anfordern:
  - `open_app` – Programm starten (erkennt laufende Apps: „ist bereits geöffnet“,
    versteht auch Verschreibungen wie „Watsapp“ → WhatsApp)
  - `close_app` – Programm beenden *(mit Bestätigung)*
  - `play_music` – Song **sofort automatisch** abspielen (Spotify, sonst
    YouTube-Autoplay; siehe Details unten)
  - `open_url` – Webseite öffnen
  - `open_path` – Datei/Ordner öffnen (z. B. Downloads)
  - `type_text` – Text ins aktive Fenster tippen
  - `press_key` – Taste/Kombination drücken (`enter`, `ctrl+s`, …)
  - `click`, `move_mouse`, `scroll` – Maus steuern
  - `media_control` – Wiedergabe/Pause, nächster/vorheriger Titel, lauter/leiser/stumm (systemweit)
  - `window_control` – Vollbild an/aus (F11), maximieren, minimieren, Fensterwechsel,
    Desktop anzeigen *(Schließen nur mit Bestätigung)*
  - `screenshot` – Bildschirmfoto speichern
  - `read_screen` – Bildschirminhalt per OCR auslesen
  - `read_clipboard` – Zwischenablage lesen
  - `get_active_window` – aktives Fenster ermitteln
- ✅ **Validierung** aller Tool-Aufrufe (unbekannte Tools/Argumente werden abgelehnt)
- ⚠️ **Bestätigungsdialoge** vor riskanten Aktionen (z. B. Programme beenden, Skripte öffnen)
- 🔒 **Sicherheit:** Keine Lösch-, Deinstallations- oder Systemänderungs-Tools.
  Kritische Prozesse (LSASS & Co.) sind geschützt. Keine Funktion sammelt Passwörter.
- 🔊 Antworten werden lokal vorgelesen (Start/Stop, Lautstärke, Tempo, Stimme)
- 🎧 **Dazwischenreden (Barge-In):** Jarvis hört auch während der Ausgabe weiter.
  Sagst du etwas, stoppt er sofort und reagiert darauf – ohne erneutes
  „Hey Jarvis“. In den Einstellungen abschaltbar.
- 🌈 **Stimmen-Rand auf dem Desktop:** Ein Lichtrand am oberen Rand des
  Hauptbildschirms pulsiert mit Jarvis’ Stimme – so siehst du auch bei
  verstecktem Jarvis-Fenster, wann er spricht.

---

## Installation

### 1. Python installieren

1. Python 3.11+ von <https://www.python.org/downloads/windows/> laden.
2. Im Installer **„Add python.exe to PATH“** anhaken! ✔️
3. Prüfen (Eingabeaufforderung / PowerShell):

```bat
python --version
```

### 2. Projekt & Abhängigkeiten

Schnellster Weg – **Doppelklick auf `setup_und_start.bat`**. Das Skript legt
die Umgebung an, installiert alle Pakete und startet Jarvis danach.

Handbuch (was das Skript tut):

```bat
cd Pfad\zum\jarvis-app-Ordner
python -m venv venv
venv\Scripts\python.exe -m pip install --upgrade pip
venv\Scripts\python.exe -m pip install -r requirements.txt
```

Anschließend startet `run_jarvis.bat` (Doppelklick) – es nutzt automatisch
den Projekt-venv, falls vorhanden, sonst das System-Python. Beide Skripte
starten **fensterlos**. Für Fehlermeldungen im Terminal:

```bat
run_jarvis.bat debug
```

### 3. LM Studio installieren

1. LM Studio von <https://lmstudio.net/> herunterladen und installieren.
2. LM Studio starten → links das **Mikrofon-/Server-Symbol** → **Developer** →
   Reiter **Local Server**.

### 4. Geeignetes lokales Modell laden

Im Suchfeld von LM Studio eines dieser Modelle suchen und herunterladen
(GGUF, Chat-Instruct-Varianten):

| Modell | RAM/VRAM | Anmerkung |
|---|---|---|
| `Qwen2.5-7B-Instruct` | ~6 GB | **Empfohlen**, gutes Tool-Verständnis |
| `Llama-3.1-8B-Instruct` | ~6 GB | Sehr gut, mehrsprachig |
| `Qwen2.5-3B-Instruct` | ~3 GB | Für schwächere PCs |

### 5. LM-Studio-Server starten

In LM Studio: **Developer → Local Server → Start Server**
(Standard: `http://localhost:1234/v1`). Modell vorher rechts **laden**.

### 6. Jarvis starten

```bat
run_jarvis.bat
```

oder mit sichtbarem Terminal (bei Fehlern hilfreich):

```bat
run_jarvis.bat debug
```

Beim Start prüft Jarvis die Verbindung. Bei Erfolg erscheint oben rechts ein
grüner Punkt mit dem Modellnamen. Andernfalls:

> **LM Studio wurde nicht gefunden. Starte LM Studio und lade ein Modell.**

→ Dann LM Studio + Server starten und auf ↻ klicken.

### 7. Mikrofon konfigurieren

- Mikrofon in **Windows-Einstellungen → System → Ton → Eingabe** aktivieren.
- In Jarvis unter **⚙ Einstellungen → Mikrofon** ggf. ein Gerät wählen.
  Beim ersten Einsatz lädt faster-whisper das Whisper-Modell automatisch
  herunter (einmalig, je nach Größe einige hundert MB).

### 8. OCR installieren/einrichten

Tesseract (kostenlos) installieren:

```bat
winget install UB-Mannheim.TesseractOCR
```

oder Installer von <https://github.com/UB-Mannheim/tesseract/wiki>.
Wichtig: Beim Setup **„Additional language data“ → German (deu)** anhaken.
Jarvis findet Tesseract automatisch unter `C:\Program Files\Tesseract-OCR`.

Test danach in Jarvis: *„Was steht gerade auf meinem Bildschirm?“*

### 9. TTS einrichten

Standard: **Piper** (neuronale Stimme) – kein Setup nötig. Beim ersten Vorlesen
lädt Jarvis die gewählte Stimme automatisch herunter (einmalig, danach offline).
Zur Auswahl stehen mehrere deutsche Stimmen (**Eva Kittel** weiblich, **Thorsten**
männlich in zwei Qualitäten, Ramona, Karlsson) unter
**⚙ Einstellungen → Piper-Stimme**.

Noch natürlicher: **Kokoro** (deutsche Community-Stimme *Martin*, offline über
`kokoro-onnx`). Einmalig unter **⚙ Einstellungen → Stimm-Engine → Kokoro** wählen –
beim ersten Vorlesen werden ~326 MB Modell nach `JarvisData/models/kokoro`
geladen (danach komplett offline). Schlägt Kokoro fehl (z. B. Modell fehlt und
Downloads sind gesperrt), fällt Jarvis automatisch auf Piper zurück.

> Hinweis: Das offizielle Kokoro-82M hat keine deutsche Stimme. Genutzt wird
> deshalb das Apache-2.0-Modell *kikiri-german-martin* als ONNX-Export.

**Tiefere & wärmere Stimme:** Unter **⚙ Einstellungen → Tonhöhe** lässt sich
jede Stimme in Halbtönen absenken (-2 bis -3 klingt deutlich dunkler), mit
**Wärme** (0–100) wird sie zusätzlich weicher und voller: mehr Grundton,
weniger harte Höhen, leichte Kompression. Edge TTS braucht kein separates
ffmpeg mehr – das Binary kommt über `imageio-ffmpeg` mit.

Klassische Windows-SAPI-Stimme bevorzugt? **⚙ Einstellungen → Stimm-Engine →
Windows SAPI.** Deutsche SAPI-Stimme nachrüsten:
**Einstellungen → Zeit und Sprache → Sprache und Region → Sprache hinzufügen →
Deutsch → Sprachpaket (Text-zu-Sprache)**. Danach in Jarvis
**⚙ Einstellungen → Stimme** wählen (z. B. *Microsoft Hedda*).

---

## Bedienung

| Aktion | So geht's |
|---|---|
| Frage stellen | Eintippen + Enter bzw. „Senden ➤“ |
| Einmal sprechen | 🎤 klicken → sprechen → stoppt automatisch nach dem Sprechen |
| Dauerhafte Sprachsteuerung | „🎙 Sprachsteuerung starten“ (Standard: startet automatisch) |
| Mit Wake Word ansprechen | **„Hey Jarvis …“** sagen → „Ja Sir.“ → Befehl. Ohne „Hey Jarvis“ reagiert Jarvis im Dauerbetrieb nicht |
| Vorlesen an/aus | „🔊 Vorlesen“ |
| Vorlesen sofort stoppen | „⏹ Stop“ |
| Mini-Widget öffnen | Klick auf das Jarvis-Symbol im Infobereich der Taskleiste (Einstellung `widget_mode`) |
| Fenster transparent machen | Rechtsklick aufs Tray-Symbol → **Transparenz** → 40–90 % (100 % = aus) |
| Status ablesen | Der Punkt im Infobereich zeigt den Zustand: gedimmt = bereit, hell und mit Mikrofonpegel pulsierend = hört zu, warmes Pulsieren = denkt nach, kräftig = spricht |

**Bei „Hey Jarvis“:** Der Punkt springt auf „hört zu“ und wächst mit deiner
Stimme. Ist das Hauptfenster im Tray, ploppt zusätzlich das Mini-Widget unten
rechts über der Taskleiste auf („Ja? Ich höre zu …“) und blendet sich 9 s nach
der letzten Statusänderung wieder aus.

**Mini-Widget:** Ein kleiner Streifen über der Taskleiste mit Status,
Sprechen-Knopf und einer Zeile für Schnellbefehle. `Esc` oder das `×`
schließt es; das Hauptfenster bleibt dabei im Hintergrund. Mit
`widget_mode = false` öffnet der Klick wieder das Hauptfenster und das `X`
beendet Jarvis.

**Hintergrund-Wächter:** Prüft alle `resource_watch_interval` Sekunden RAM und
Temperaturen. Über `ram_warn_percent` bzw. `gpu_warn_temp` sagt Jarvis einmal
kurz Bescheid (Chat, Tray-Hinweis und Ansage) – nicht bei jeder Messung,
sondern erst wieder nach dem Cooldown bzw. wenn der Wert deutlich fällt.

**Beispielbefehle**

- „Öffne Chrome.“
- „Öffne Discord.“
- „Öffne Rechner.“ (auch Store-/System-Apps)
- „Spiele das neueste Video von <Kanalname> ab.“ → nimmt wirklich den neuesten Upload
- „Öffne WhatsApp.“ (versteht auch „Watsapp“/„Wasap“)
- „Spiele Shape of You auf Spotify.“
- „Schließe Notepad.“
- „Öffne meinen Downloads-Ordner.“
- „Schreibe Hallo in das aktuelle Fenster.“
- „Drücke Strg+S.“ / „Scrolle nach unten.“
- „Mach einen Screenshot.“
- „Was steht gerade auf meinem Bildschirm?“ → Jarvis liest per OCR mit
- „Lies mir den Text auf dem Bildschirm vor.“

---

## Performance: Token-Streaming & dynamische Tools

Antworten werden jetzt **tokenweise gestreamt**: Die ersten Wörter stehen
bereits nach ~1–2 s in der Oberfläche (bzw. beim Laptop-Client), statt auf die
komplette Generierung zu warten. Fertige Sätze werden schon während der
Generierung an die Sprachausgabe übergeben.

Alle rechenintensiven Aufgaben (LLM-Request, Whisper, Tools, TTS-Synthese)
laufen weiterhin ausschließlich in Hintergrund-Threads; die PySide6-GUI wird
nie blockiert.

Statt aller 68 Tool-Beschreibungen wandern nur noch die **zur Anfrage
passenden Tools + ein fester Kern** in den System-Prompt (`tool_filter_enabled`).
Greifen zu wenige Stichworte, wird automatisch die Vollauswahl genutzt –
das Modell kann also nie ein benötigtes Tool „verlieren“.

Relevante Einstellungen in `config.json`:

| Schlüssel | Standard | Wirkung |
|---|---|---|
| `stream_enabled` | `true` | Token-Streaming der LLM-Antwort |
| `tts_stream` | `true` | Sätze schon während der Generierung vorlesen |
| `tool_filter_enabled` | `true` | nur relevante Tools in den Prompt |
| `silence_after_speech` | `2.6` | Sprechpause in Sekunden, bis die Eingabe abgeschickt wird; in den Einstellungen als "Sprechpause" (0,8-6 s) einstellbar |
| `barge_in_enabled` | `true` | Während Jarvis spricht weiter zuhören: normale Zwischenrede stoppt die Ausgabe sofort (ohne "Hey Jarvis"); in den Einstellungen abschaltbar |
| `widget_mode` | `true` | Klick aufs Tray-Symbol öffnet das Mini-Widget, `X` schließt nur ins Tray; `false` = Fenster öffnen bzw. wirklich beenden |
| `window_opacity` | `100` | Deckkraft des Hauptfensters in Prozent (25–100), gesetzt über Tray → Transparenz |
| `resource_watch_enabled` | `true` | Hintergrund-Wächter für RAM-Auslastung und Temperaturen |
| `ram_warn_percent` / `gpu_warn_temp` | `95` / `83` | Grenzwerte, ab denen einmal gewarnt wird (Wiederholung frühestens nach 30 min) |
| `resource_watch_interval` | `60` | Abstand der Messungen in Sekunden |

---

## Laptop als Satellit (Client-Server)

Der Laptop kann als leichtgewichtige Remote-Ein-/Ausgabestation dienen:
Er nimmt Sprache auf und spielt die Antwort ab – **Whisper, LLM, Tools und
TTS-Synthese laufen weiterhin auf dem Haupt-PC**.

1. Haupt-PC: `satellite_enabled: true` in `config.json` setzen (oder
   `run_jarvis.bat --satellite`) und Port **8542/TCP** in der Firewall öffnen.
2. Laptop: `pip install websockets sounddevice numpy`, dann
   `python satellite_client.py --host <IP-des-Haupt-PCs> --token <token>`.

Details, Protokoll und Fehlerbehebung: **`jarvis/net/README_satellite.md`**.

---

## Als Windows-App bauen (PyInstaller)

```bat
venv\Scripts\activate
pyinstaller Jarvis.spec
```

Ergebnis: **`dist\Jarvis\Jarvis.exe`** – startet **ohne Terminal-Fenster**.
Den ganzen Ordner `dist\Jarvis` weitergeben/kopieren (nicht nur die EXE).
Für Desktop/Autostart eine Verknüpfung zur EXE anlegen oder in Jarvis unter
**⚙ Einstellungen → Autostart** aktivieren.

### Fertige Windows-App (Release-ZIP)

Jeder Push auf `main` erzeugt automatisch ein Release:
<https://github.com/OctoFiles/jarvis/releases>

Das ZIP `Jarvis-vX.Y.Z-windows-x64.zip` enthält:

- `Jarvis.exe` – das **Tauri-Fenster** (startet ohne Konsole)
- `jarvis-backend.exe` + `_internal\` – das Python-Backend im Hintergrund

Entpacken, `Jarvis.exe` starten – das Fenster startet das Backend selbst und
verbindet sich, sobald es bereit ist. Python muss nicht installiert werden.
Die Daten (Config, Logs, Modelle) landen danach in `JarvisData\` neben der EXE.

Ganz ohne Vorkenntnisse: **„Für Einsteiger: Schritt für Schritt“** ganz unten.

---

## Konfiguration

Alle Einstellungen liegen lokal unter:

```
JarvisData\data\config.json
```

Der Ordner liegt standardmäßig neben `main.py` bzw. neben der EXE und lässt
sich mit `JARVIS_ROOT` überschreiben.

(u. a. LM-Studio-URL, Port, Modellname, Temperatur, Max-Tokens, Whisper-Modell,
TTS-Engine/Lautstärke/-Tempo/-Stimme, Piper-Stimme, OCR-Sprache, Mikrofon,
Autostart, Bestätigungen, Wake Word + Bestätigungs-Sound).
Logs: `JarvisData\logs\jarvis.log`,
Screenshots: `JarvisData\Medal\Thumbnails` (mit `JARVIS_MEDAL_ROOT` änderbar),
Piper-Stimme: `JarvisData\models\piper`.
Es wird **keine Cloud-Datenbank** verwendet; nichts verlässt deinen Rechner.

### Cloud-API-Key

Im Repository ist **kein API-Key** gespeichert. Wer den optionalen Cloud-Modus
nutzt, öffnet **⚙ Einstellungen → Cloud-API-Key** und trägt seinen eigenen Key
ein. Er wird nur lokal in `JarvisData\data\config.json` gespeichert;
`JarvisData/` ist per `.gitignore` vom Repository ausgeschlossen.

### Handy-Weboberfläche (HTTPS)

Mit `web_enabled: true` startet die mobile Oberfläche automatisch mit Jarvis:

```
https://<PC-IP>:8537
```

Beispiel: `https://192.168.1.20:8537` im WLAN oder die Tailscale-IP des PCs.
Daneben läuft ein HTTP-Fallback auf Port `8538`.

Das Zertifikat ist selbstsigniert. Beim ersten Aufruf im Browser die Warnung
bestätigen; das Zertifikat gibt es unter `https://<PC-IP>:8537/api/cert`.
Mikrofonaufnahme im Handy-Browser funktioniert nur über HTTPS. Ohne
`web_password` ist die Seite offen und sollte nur im privaten Netz erreichbar
sein.

### Eigener „Ja Sir“-Sound

Der Wake-Word-Klang liegt unter `sounds/ja_sir.mp3`. Eigene Datei verwenden:
**⚙ Einstellungen → Antwort-Sound (Wake Word)** → eigene MP3/WAV wählen.

### Musik / Spotify

`play_music` spielt den Song **sofort automatisch** ab (alle Stufen kostenlos,
ohne API-Key):

1. **Spotify direkt:** falls der anonyme Web-Player-Token aktuell funktioniert,
   wird der Track aufgelöst, die Spotify-App nötigenfalls vorher gestartet und
   `spotify:track:…` geöffnet – die App spielt sofort.
2. **YouTube-Autoplay (Standard-Weg):** erstes Suchergebnis wird direkt als
   Watch-URL geöffnet und startet sofort im Browser. Bei **„das neueste
   Video von …“** ermittelt Jarvis über den Kanal-Feed tatsächlich den
   neuesten Upload statt eines alten Top-Treffers. *(Spotify blockt den
   anonymen Token derzeit meist – dann greift automatisch dieser Weg.)*
3. **Manueller Fallback:** YouTube-Music- bzw. Spotify-Suche wird geöffnet –
   hier ist ein Klick auf Play nötig.

## Architektur

```
jarvis-app/
├── main.py                  # Startpunkt (python main.py)
├── run_jarvis.bat           # Doppelklick-Start
├── requirements.txt
├── Jarvis.spec              # PyInstaller-Build
└── jarvis/
    ├── main.py              # QApplication, Theme, Fehler-Hook
    ├── config/settings.py   # lokale JSON-Konfiguration
    ├── utils/               # Logging, Autostart
    ├── ai/
    │   ├── lm_studio_client.py  # OpenAI-kompatible REST-API
    │   ├── system_prompt.py     # Jarvis-Persönlichkeit + Tool-Regeln
    │   ├── tool_parser.py       # robuster JSON-Tool-Parser
    │   └── agent.py             # Tool-Schleife im Hintergrund-Thread
    ├── tools/
    │   ├── registry.py      # Whitelist + Validierung + Ausführung
    │   ├── safety.py        # Schutz kritischer Prozesse/Pfade
    │   ├── app_control.py   # open/close/open_url/open_path
    │   ├── input_control.py # Tastatur/Maus (PyAutoGUI)
    │   └── screen_tools.py  # Screenshot/OCR/Zwischenablage
    ├── voice/
    │   ├── recorder.py      # sounddevice-Aufnahme (RMS/Silence-Erkennung)
    │   ├── stt.py           # faster-whisper
    │   └── controller.py    # QThread: hört/transkribiert, blockiert nie die GUI
    ├── ocr/reader.py        # Tesseract-Wrapper
    ├── tts/
    │   ├── piper_tts.py     # Neuronale Stimme (Piper, Auto-Download)
    │   ├── kokoro_tts.py    # Deutsche Kokoro-Stimme (offline, onnxruntime)
    │   └── engine.py        # Piper/Kokoro/SAPI + winsound im Worker-Thread
    └── gui/
        ├── theme.py         # Design-Tokens + komplettes Stylesheet
        ├── jarvis_style.py  # HudFrame, Ecken-Klammern, GIF-Hintergrund
        ├── main_window.py   # Fenster, Kopfzeile, Eingabeleiste
        ├── chat_widget.py   # Sprechblasen + Systemzeilen
        ├── data_panels.py   # Live-Panels (SYSTEM / STATUS)
        ├── settings_dialog.py
        └── assets/          # HUD-GIF, Icons für QSS-Subcontrols
```

Zeitaufwendige Aufgaben (LLM-Anfragen, Audio, Whisper, TTS) laufen ausschließlich
in Hintergrund-Threads – **die GUI friert nie ein**.

## Oberfläche

Die Darstellung folgt einer eigenen, zentral gepflegten Design-Sprache. Alle
Farben, Radien und Abstände stehen als Tokens in `jarvis/gui/theme.py`; wer
die Optik ändern will, ändert dort und nicht in den einzelnen Widgets.

| Baustein | Datei | Aufgabe |
|---|---|---|
| Kern | `gui/plasma/core.py` | atmende Amber-Kugel (0,5 Hz idle, 3 Hz sprechend) |
| Mindmap-Äste | `gui/plasma/mindmap.py` | wachsen auf Intent aus dem Kern, nach 10 s zurück |
| Schnellmenü | `gui/plasma/radial.py` | Aktionen kreisförmig um den Kern |
| Bühne | `gui/plasma/stage.py` | Statuszeile, Eingabeleiste, Chat-Schublade |
| Farben | `gui/plasma/palette.py` | Amber-Töne und Maße an einer Stelle |
| Globale Tokens + QSS | `gui/theme.py` | dieselben Amber-Töne für **alle** Dialoge, Knöpfe, Menüs, Regler und Eingabefelder |
| Sprechblasen | `gui/chat_widget.py` | Nutzer-/Jarvis-Blase, Systemkapseln |

Der Look folgt dem Referenzbild: tiefes Schwarz, warmes Amber/Orange, ein
zentraler Plasmakern und Äste, die wie ein Hologramm aus ihm herauswachsen.
Auch die Einstellungen, Bestätigungsdialoge, das Tray-Menü und die
Chat-Blase folgen dieser Palette — wer eine Farbe ändert, ändert sie in
`gui/theme.py` und `gui/plasma/palette.py`, nicht in einzelnen Widgets.

**Bedienhinweise**

- **Klick auf den Kern** öffnet das Schnellmenü (Mikrofon, Vorlesen, Daten,
  Ruhemodus, Einstellungen, Stopp, Verlauf löschen). Klick daneben schließt es.
- **Äste** erscheinen nur bei Bedarf: Systemfragen („Wie ist der CPU-Status?“)
  öffnen den Systemast, Datei-/Analyseaufträge den Dateiast, und nach jedem
  Werkzeugaufruf zeigt der passende Ast Werkzeug, Ergebnis und Detail.
  Ohne neue Daten ziehen sie sich nach 10 Sekunden zurück.
- **Chat**: Der Verlauf ist standardmäßig verborgen und klappt über den Pfeil
  rechts in der Eingabeleiste als Schublade auf.
- **Ruhemodus** (○ im Schnellmenü) blendet alles außer dem Kern aus; ein Klick
  irgendwo beendet ihn.
- Verbindung und Modell stehen klein oben rechts; der Verbindungstext wird
  gekürzt und liegt vollständig als Tooltip vor.

### Optisch prüfen

Layout- und Theme-Änderungen lassen sich ohne LM Studio, Mikrofon oder Netz
prüfen – der Test startet die Oberfläche offscreen und legt Screenshots ab:

```bat
python -m tests.test_theme_render
```

Ergebnis: `tests/_shots/*.png` (Hauptansicht, Ruhemodus, Denkprozess,
Ansicht ohne Panels, Einstellungen in drei Scrollpositionen).

Zum Anschauen ohne Screenshot-Datei:

```bat
python -m tests.preview_ui
```

Der Vorschaumodus zeigt die Oberfläche mit Testdaten, ohne Modell-Dienst
und ohne aufs Mikrofon zuzugreifen.

## Dynamic Bar

Am oberen Bildschirmrand liegt eine animierte, klick-durchlässige
Statuskapsel („Dynamic Island“-Prinzip). Sie ist kein eigenes Fenster im
Vordergrund, sondern ein schmales Overlay und verdeckt keine Bedienelemente.

| Zustand | Auslöser (echte Quelle) |
|---|---|
| **IDLE** | keine Aktivität – kleine Kapsel mit atmendem Punkt |
| **LISTENING** | `VoiceController.state_changed == "listening"`, Welle aus echtem Mikrofonpegel |
| **PROCESSING** | `Agent.thinking_changed` / Transkription; zeigt den erkannten gesprochenen Text |
| **SPEAKING** | `TTSEngine.speaking_changed`, Welle aus `TTSEngine.level_updated` |
| **VOLUME** | `set_system_volume`, `mute_system`, `media_control` (lauter/leiser/stumm) sowie jede Änderung der Systemlautstärke (auch per Medien-Tasten) – Wert frisch vom Windows-Master-Endpoint gelesen |
| **APP_LAUNCH** | `open_app` (Symbol aus der EXE, sonst Passend-Icon) + echte Ergebnismeldung |
| **MUSIC** | lokale Wiedergabe über `QMediaPlayer` (Titel/Interpret/Fortschritt nur, wenn der Player sie liefert) |
| **SUCCESS / ERROR** | Ergebnis von `Agent.tool_finished` bzw. `Agent.error_occurred` |
| **NOTIFICATION** | `notify`-Werkzeug und Guardian-Warnungen |

**Einschalten:** ⚙ Einstellungen → „Dynamic Bar am oberen Bildschirmrand“.
„Dynamic Bar nach Untätigkeit ausblenden“ blendet die Kapsel nach der letzten
Aktion automatisch aus; die Wartezeit ist zwischen 3 und 120 Sekunden
einstellbar (Standard: 10 s, Ausblenden ist standardmäßig aktiv). Der erkannte
gesprochene Text erscheint während der Verarbeitung direkt in der Kapsel.

**Grenzen (bewusst, nicht vorgetäuscht):** Spotify/YouTube liefern Jarvis
keine Metadaten; für diese Quellen erscheint deshalb kein MUSIC-Zustand,
sondern die ehrliche Werkzeugmeldung. Die Lautstärke-Anzeige wird nur für
die Systemlautstärke verwendet (App-Lautstärke zeigt die Werkzeugmeldung).

**Test:**

```bat
python -m tests.test_dynamic_bar
```

## Sicherheit

- Das LLM kann **keinen beliebigen Code** ausführen – nur die whitelisted Tools.
- Dateien entstehen nur im Arbeitsordner und in den eigenen Ordnern
  **Dokumente, Desktop, Downloads, Bilder, Musik, Videos**. Windows, AppData,
  Program Files und andere Benutzer bleiben gesperrt – auch lesend.
- Riskante Aktionen (`close_app`, Skript-/Systempfade öffnen) fragen vorher nach.
- Keine Tools zum Löschen, Deinstallieren, Passwörter auslesen oder Ändern von
  Systemeinstellungen. Kritische Windows-Prozesse können nicht beendet werden.
- Alles läuft lokal; es gibt keine Telemetrie. Ein API-Key ist im
  Auslieferungszustand nicht enthalten.

## Fehlerbehebung

| Problem | Lösung |
|---|---|
| „LM Studio wurde nicht gefunden …“ | LM Studio starten, Modell laden, Server starten (Port 1234), dann ↻ |
| Antwort sehr langsam | Kleineres Modell (Qwen2.5-3B) oder `max_tokens` senken |
| Mikrofon-Button rot/Fehler | Mikrofon in Windows aktivieren; anderes Gerät in Einstellungen wählen |
| Erste Spracheingabe dauert lange | Whisper-Modell wird einmalig heruntergeladen; danach ist es geladen |
| Erkennung ungenau | **⚙ Einstellungen → Whisper-Modell → medium** (Standard, deutlich genauer); Mikrofon näher ran; Rauschen reduzieren. Jarvis filtert Wiederholungen/Halluzinationen und hebt leise Mikrofone automatisch an |
| OCR-Fehler | Tesseract installieren (Abschnitt 8) und Jarvis neu starten |
| Keine Sprachausgabe | Piper wird automatisch geladen (Internet beim 1. Mal nötig); Fallback: `pip install pyttsx3` + deutsches Sprachpaket |
| Programm nicht gefunden | Vollen Namen/Pfad sagen, z. B. „Öffne C:\\Programme\\…\\app.exe“ |
| Modell antwortet ohne Aktion | Temperatur leicht senken; größeres Modell nutzen (Tool-Calls brauchen ein starkes 7B-Modell) |

---

## Für Einsteiger: Schritt für Schritt

Diese Anleitung setzt **kein Vorwissen** voraus – kein Python, kein GitHub-Konto,
keine Kommandozeile. Du brauchst Windows 10 oder 11 (64 Bit), ca. 5 GB freien
Platz und beim ersten Start Internet.

### Schritt 1 – Die ZIP-Datei herunterladen

1. <https://github.com/OctoFiles/jarvis/releases> öffnen.
2. Beim obersten Release unter **Assets** auf
   **`Jarvis-v…-windows-x64.zip`** klicken (die Datei mit `windows-x64` im Namen).
3. **Nicht** „Source code (zip)“ nehmen – das ist nur der Quellcode ohne fertige App.

Die Datei ist ca. 1,7 GB groß (Spracherkennung, Stimmen und CUDA-Bibliotheken
stecken mit drin).

### Schritt 2 – Entpacken

1. Rechtsklick auf die ZIP → **Alle extrahieren …**
2. Ziel z. B. `C:\Jarvis` (kurzer Pfad ohne Sonderzeichen; nicht direkt im
   Download-Ordner und nicht in OneDrive starten).
3. Danach müssen **zusammen** im Ordner liegen:
   `Jarvis.exe`, `jarvis-backend.exe`, `_internal\`.
   Nichts davon einzeln verschieben – die drei gehören zusammen.

### Schritt 3 – Windows-Warnung bestätigen (einmalig)

Doppelklick auf `Jarvis.exe`. Meldet SmartScreen „Windows hat den Start dieser
App verhindert“, weil die EXE nicht signiert ist:
**Weitere Informationen → Trotzdem ausführen**.
Die Datei stammt aus dem offiziellen GitHub-Release, der Quellcode liegt offen
im Repository.

### Schritt 4 – Starten

Das Jarvis-Fenster zeigt den orangen Kern und „Backend wird vorbereitet …“.
Nach **10–60 Sekunden** (der erste Start dauert länger) erscheint die
Oberfläche. Neben der EXE entsteht der Ordner `JarvisData\` – dort liegen
Einstellungen, Logs und geladene Modelle. Fenster schließen beendet auch das
Backend.

### Schritt 5 – Ein Sprachmodell anschließen

Ohne Modell antwortet Jarvis nicht.

**Variante A – kostenlos und lokal (empfohlen): LM Studio**

1. <https://lmstudio.ai> installieren und starten.
2. Modell laden: `Qwen2.5-7B-Instruct` (GGUF), ca. 6 GB.
3. Links **Developer → Local Server → Start Server** (Port `1234`), Modell laden.
4. Jarvis findet `http://localhost:1234/v1` automatisch.

**Variante B – Cloud mit eigenem API-Key**

1. Im Jarvis-Fenster auf den Kern klicken → **⚙ Einstellungen**.
2. Abschnitt **SPRACHMODELL**: Betriebsart „Cloud / API“, API-URL
   (z. B. `https://openrouter.ai/api/v1`), Modellname und API-Key eintragen.
3. **Speichern**.

Oben rechts zeigt ein grüner Punkt mit Modellnamen, dass die Verbindung steht.

### Schritt 6 – Mikrofon

Beim ersten Sprechen fragt Windows nach dem Mikrofonzugriff → **Zulassen**.
Unter **⚙ Einstellungen → SPRACHEINGABE** zeigt **Mikrofon testen**, welches
Gerät Signal liefert; dort lässt sich das Mikrofon auch fest auswählen.

### Schritt 7 – Loslegen

- **„Hey Jarvis, öffne Chrome“** sagen oder unten Text eintippen und Enter.
- Die erste Spracheingabe dauert länger: Whisper lädt einmalig ca. 500 MB nach.
- Die erste Ansage lädt zusätzlich die Piper-Stimme (ca. 60 MB); danach offline.

### Optional: Bildschirm vorlesen (OCR)

```bat
winget install UB-Mannheim.TesseractOCR
```

Beim Setup „Additional language data“ → **German (deu)** anhaken, Jarvis neu
starten, dann z. B. „Was steht auf meinem Bildschirm?“.

### Optional: Handy-Steuerung

1. **⚙ Einstellungen → WEITERE EINSTELLUNGEN → „Web Enabled“** anhaken,
   **Speichern**, Jarvis neu starten (Fenster schließen, `Jarvis.exe` erneut starten).
2. Fragt die Windows-Firewall: **Zugriff zulassen** (private Netze genügen).
3. Im gleichen WLAN im Handy-Browser: `http://<PC-IP>:8537`
   (PC-IP über `ipconfig` herausfinden, z. B. `192.168.1.20`).
4. Von unterwegs: [Tailscale](https://tailscale.com) auf PC und Handy
   installieren, dann `http://<Tailscale-IP>:8537`.
5. **Dringend:** in denselben Einstellungen unter **„Web Password“** ein
   Passwort setzen – sonst kann jeder im Netz den PC steuern. Für Mikrofon im
   Handy-Browser zusätzlich **„Web Https“** aktivieren.

### Aktualisieren

Neue ZIP herunterladen, in einen **neuen** Ordner entpacken, den Ordner
`JarvisData` aus der alten Installation dorthin kopieren, `Jarvis.exe` starten.
Der alte Programmordner kann danach gelöscht werden.

### Deinstallieren

Fenster schließen (beendet auch das Backend), dann den kompletten Programmordner
inklusive `JarvisData\` löschen. Es bleiben keine Dienste zurück – außer du hast
in den Einstellungen „Mit Windows starten“ aktiviert.

### Wenn etwas nicht klappt

| Symptom | Ursache / Lösung |
|---|---|
| Fenster bleibt bei „Backend wird vorbereitet …“ | `Jarvis.exe`, `jarvis-backend.exe` und `_internal` müssen im selben Ordner liegen. Log: `JarvisData\logs\jarvis.log` |
| „LM Studio wurde nicht gefunden“ | LM Studio starten, Modell laden, Server auf Port 1234 starten |
| Verbindung grün, aber keine brauchbaren Antworten | Modell zu klein – `Qwen2.5-7B-Instruct` statt 3B verwenden |
| SmartScreen blockt dauerhaft | Rechtsklick auf die ZIP → Eigenschaften → „Zulassen“ → erneut entpacken |
| Handy-Seite lädt nicht | „Web Enabled“ gespeichert **und** Jarvis neu gestartet? Firewall-Regel für Port 8537 prüfen |
