# Jarvis unter Linux 🐧

Jarvis ist ein **lokaler KI-Sprachassistent** (Python + PySide6). Dieses
Dokument beschreibt den Linux-Betrieb – geprüft auf **Nobara Linux 44
(KDE Plasma, Wayland)**; die Anleitung deckt genauso **CachyOS/Arch (KDE)**
sowie X11-Sitzungen und Debian/Ubuntu ab.

Die Windows-Anleitung bleibt in [README.md](README.md). Alles, was das
Betriebssystem betrifft, steckt an **einer** Stelle:
`jarvis/utils/platform_compat.py`.

---

## 1. Schnellstart

```bash
cd jarvis-app
chmod +x setup_linux.sh run_jarvis.sh
./setup_linux.sh        # Systempakete (fragt nach), Python-Umgebung, Startmenü
./run_jarvis.sh         # Jarvis starten
```

`setup_linux.sh` erkennt die Distribution selbst:

| Distribution | Paketmanager | typische Pakete |
|---|---|---|
| Nobara / Fedora | `dnf` | `portaudio-devel`, `pipewire-utils`, `tesseract`, `tesseract-langpack-deu`, `espeak-ng`, `wl-clipboard`, `xdotool`, `brightnessctl` |
| CachyOS / Arch | `pacman` | `portaudio`, `pipewire`, `tesseract`, `tesseract-data-deu`, `espeak-ng`, `wl-clipboard`, `xdotool`, `brightnessctl` |
| Debian / Ubuntu | `apt` | `portaudio19-dev`, `pipewire`, `tesseract-ocr`, `tesseract-ocr-deu`, `espeak-ng`, `wl-clipboard`, `xdotool` |

Ohne Rückfrage bzw. ohne Systempakete:

```bash
./setup_linux.sh --yes         # alles installieren
./setup_linux.sh --no-system   # nur venv-linux/ + Python-Pakete
```

Direkt aus dem Quellcode starten geht auch:

```bash
python3 -m venv venv-linux && venv-linux/bin/pip install -r requirements.txt
venv-linux/bin/python main.py
```

**Python-Version:** 3.11–3.13 sind erprobt; **3.14** (Nobara 44) läuft
ebenfalls – `requirements.txt` nimmt dort automatisch eine neuere
`onnxruntime`-Version, weil es für die gepinnte 1.20.1 keine 3.14-Wheels gibt.
`setup_linux.sh` bevorzugt `python3.13`/`python3.12`, wenn sie installiert sind.

**Sprachmodell:** Jarvis denkt nicht selbst. Entweder

* **LM Studio** (Linux-AppImage von <https://lmstudio.ai>) mit „Local Server“
  auf Port `1234` – Jarvis findet `http://localhost:1234/v1` automatisch, oder
* **llama.cpp lokal**: `sudo dnf install llama-cpp` bzw.
  `sudo pacman -S llama.cpp`, GGUF-Datei nach `JarvisData/models/llm/` legen
  und in den Einstellungen „Betriebsart: Lokal“ wählen (`llama-server` wird
  automatisch aus dem PATH gefunden), oder
* **Cloud/API** mit eigenem Key (Einstellungen → Sprachmodell).

---

## 1b. Als eine einzige Programmdatei (statt Skript)

Unter Windows ist das `Jarvis.exe`. Das Linux-Äquivalent ist eine
**ELF-Binary** – Jarvis baut sie mit PyInstaller zu *einer* Datei:

```bash
cd jarvis-app
# numpy/scipy aus pip nehmen (das System-numpy ist gegen FlexiBLAS gebaut und
# laesst sich nicht in eine Einzeldatei einfrieren -> "Failed to load the BLAS
# fallback library"):
venv-linux/bin/pip install pyinstaller numpy scipy scikit-learn
venv-linux/bin/pyinstaller --clean --noconfirm \
    --distpath dist-linux --workpath build/pyinstaller-linux Jarvis-linux.spec
```

Ergebnis: **`dist-linux/Jarvis`** (~400 MB, alles drin: Qt/PySide6, Piper,
Whisper-CPU, openWakeWord, ffmpeg). Starten:

```bash
./dist-linux/Jarvis            # normale Oberfläche
./dist-linux/Jarvis --headless # nur Web-Bridge
```

Hinweise:

- Der erste Start entpackt das Paket nach `/tmp` (ein paar Sekunden), danach
  startet es sofort. Für ein Startmenü-Icon z. B.
  `~/.local/share/applications/jarvis.desktop` mit `Exec=/pfad/dist-linux/Jarvis`.
- **CUDA** (Whisper auf der GPU) ist absichtlich nicht eingepackt (~1,3 GB
  cuBLAS/cuDNN). Mit `BUNDLE_CUDA=1` vor dem Befehl wird es mitgebaut, sonst
  transkribiert Whisper auf der CPU.
- Systembibliotheken kommen weiter von der Distribution: `espeak-ng`
  (Stimmen), `portaudio` (Mikrofon), optional `tesseract`, `wl-clipboard`,
  `ffmpeg`. Das Binary ersetzt nur Python + Pakete, nicht die Systemtreiber.
- Verteilung an andere Rechner: die Datei läuft nur auf derselben
  Architektur (x86-64) und mit ausreichend neuer glibc. Für „läuft überall“
  ist eine **AppImage** oder ein **Flatpak** die übliche Linux-Form – sag
  Bescheid, dann baue ich das dazu.

## 1c. Die Tauri-Desktop-Hülle (Rust) – das richtige Fenster

Unter Windows besteht Jarvis aus **zwei** Teilen: `Jarvis.exe` (Tauri-Hülle,
Rust, ohne Konsole) und `jarvis-backend.exe` (Python-Kern, umbenannt). Genau
diese Aufteilung gibt es jetzt auch unter Linux:

| Windows | Linux |
|---|---|
| `Jarvis.exe` (Tauri, 12 MB) | `dist-linux/Jarvis-Desktop` (ELF, ~12 MB) |
| `jarvis-backend.exe` | `dist-linux/Jarvis` oder `jarvis-backend` |
| `venv\Scripts\python.exe` (Dev) | `venv-linux/bin/python3` (Dev) |

Das Tauri-Fenster zeigt zuerst den Startbildschirm („Der lokale Kern wird
gestartet“), startet das Backend headless und wechselt dann selbst in dessen
Web-Oberfläche (`http://127.0.0.1:8537/?ui=plasma`). Beim Schließen des
Fensters wird das Backend beendet.

### Bauen

```bash
cd jarvis-app
./build_linux_desktop.sh          # baut dist-linux/Jarvis-Desktop
```

Das Skript ruft nur `cargo build --release` für `desktop/src-tauri` auf und
kopiert das Ergebnis nach `dist-linux/`. Ein `cargo tauri build`/AppImage ist
nicht nötig – in `tauri.conf.json` ist `bundle.active` bewusst `false`.

Systempakete für den Build (sonst fehlen `webkit2gtk-4.1`/`libsoup-3.0`):

```bash
# Fedora / Nobara
sudo dnf install gcc gcc-c++ make webkit2gtk4.1-devel \
    javascriptcoregtk4.1-devel libsoup3-devel gtk3-devel \
    librsvg2-devel openssl-devel
# Arch / CachyOS
sudo pacman -S --needed base-devel webkit2gtk-4.1 gtk3 libsoup3 librsvg openssl
```

### Starten

```bash
./dist-linux/Jarvis-Desktop          # Tauri-Fenster (Normalfall)
```

Das Backend wird in dieser Reihenfolge gesucht (erste Trefferstelle gewinnt):

1. `JARVIS_BACKEND_EXE` (Pfad zu einer fertigen Binary)
2. im Ordner der Hülle: `jarvis-backend`, dann `Jarvis`
3. `JARVIS_PYTHON`, dann `venv-linux/bin/python3`, `venv/bin/python3`,
   `.venv/bin/python3` (bzw. `python`), zuletzt `python3`/`python` aus dem `PATH`

Die Projektwurzel findet die Hülle über `JARVIS_ROOT`, den Pfad der Binary
und das Arbeitsverzeichnis. Für die alte Qt-Oberfläche statt der WebView:
`JARVIS_DESKTOP_UI=native ./dist-linux/Jarvis-Desktop` (startet
`dist-linux/Jarvis` bzw. das venv-Python mit Fenster).

### Wenn das Fenster leer bleibt

Auf NVIDIA + Wayland kann WebKitGTK (die Engine im Fenster) am
DMABUF-Renderer scheitern: Die Hülle läuft, das Fenster bleibt aber dunkel.
Zwei Auswege, die ohne Neuinstallation helfen:

```bash
GDK_BACKEND=x11 ./dist-linux/Jarvis-Desktop                 # XWayland
WEBKIT_DISABLE_DMABUF_RENDERER=1 ./dist-linux/Jarvis-Desktop # Software-Renderer
```

---

## 2. Was unter Linux wie umgesetzt ist

| Aufgabe | Windows | Linux |
|---|---|---|
| Datei/Ordner/URL öffnen | `os.startfile` | `xdg-open` |
| Programm starten | Startmenü, Registry „App Paths“, `Get-StartApps` | `.desktop`-Dateien (inkl. **Flatpak**), `gtk-launch`/`gio launch`, `PATH` |
| Systemeinstellungen | `ms-settings:` | `systemsettings` (KDE), `gnome-control-center`, … |
| Fenster schließen/maximieren/Vollbild/immer oben | `win32gui` | **KWin-Skript über D-Bus** (Wayland-tauglich), sonst `xdotool`/`wmctrl` |
| Fensterliste / aktives Fenster | `win32gui`, `pygetwindow` | `kdotool` → `xdotool` → `wmctrl` |
| Lautstärke (System/App), Stumm, Mikrofon | `pycaw` | `pactl` (PipeWire/PulseAudio), Fallback `wpctl` |
| Medien-Tasten (Play/Pause, weiter, spulen) | `pyautogui` | **MPRIS** über `gdbus`/`busctl` (Spotify, VLC, Browser) |
| Bildschirmhelligkeit | WMI, Twinkle Tray | Monitore: `ddcutil` (DDC/CI, Wert wird nachgelesen); interne Panels: `brightnessctl`/sysfs |
| Screenshot | `mss` | **`spectacle`** (KDE/Wayland), `grim`, `gnome-screenshot`, `scrot`, dann `mss` |
| OCR | Tesseract (UB-Mannheim) | Tesseract (`/usr/bin/tesseract`, `tesseract-langpack-deu`) |
| Sprachausgabe | Piper/Kokoro/Edge → SAPI | Piper/Kokoro/Edge → **`espeak-ng`** (pyttsx3) als Rückfall |
| Kurze Bestätigungstöne | `winsound` | `paplay`/`pw-play`/`ffplay`/`aplay` |
| Zwischenablage | `pyperclip` | `wl-copy`/`wl-paste`, `xclip`, Qt |
| WLAN/Bluetooth | WinRT-Radios | `nmcli radio wifi`, `bluetoothctl`, `rfkill` |
| Energie/Sperren | `shutdown.exe`, `LockWorkStation` | `systemctl poweroff|reboot|suspend`, `loginctl lock-session`, `shutdown -h +N` |
| Papierkorb | `SHEmptyRecycleBin` | `gio trash` |
| Design/Hintergrundbild | Registry, `SystemParametersInfo` | `plasma-apply-colorscheme`, `plasma-apply-wallpaperimage`, `gsettings` |
| Autostart | `Run`-Registry-Schlüssel | `~/.config/autostart/jarvis.desktop` |

**Windows-only Pakete** (`pycaw`, `winsdk`, `pywin32`, `comtypes`,
`uiautomation`, `dxcam`, `PyGetWindow`) sind in `requirements.txt` mit
`; sys_platform == "win32"` markiert und werden unter Linux nicht installiert.
Fehlt ein Werkzeug, sagt Jarvis das mit dem passenden Installationsbefehl
für **deine** Distribution – statt still zu scheitern.

---

## 3. Grenzen unter Wayland (bewusst, nicht vorgetäuscht)

| Funktion | Wayland (KDE) | X11 |
|---|---|---|
| Fenster schließen/maximieren/Vollbild/oben halten | ✅ über KWin-Skript | ✅ |
| Fensterliste, aktives Fenster | ⚠️ braucht `kdotool` (AUR/Community) oder `xdotool` – **ohne beides nicht verfügbar** | ✅ `xdotool` |
| Tastatur/Maus simulieren (`type_text`, `press_key`, `click`, `move_mouse`, `scroll`) | ❌ Wayland erlaubt keine Eingabe-Injektion ohne `ydotool` (Root-Dienst) | ✅ `pyautogui` |
| Screenshots/OCR | ✅ `spectacle` | ✅ |
| Lautstärke, Medien, Helligkeit | ✅ (D-Bus/pactl, kein X11 nötig) | ✅ |

Wenn eine Funktion nicht geht, nennt die Antwort den Grund und das fehlende
Paket. Für die Sitzung auf X11 wechseln (Anmeldung → „Plasma (X11)“) macht
Fenster- und Eingabe-Tools vollständig nutzbar.

---

## 4. Daten, Logs, Autostart

* Daten: `JarvisData/` **neben** `main.py` (mit `JARVIS_ROOT=/pfad` änderbar)
  – Config, Logs, Gedächtnis (SQLite), Screenshots, Modelle.
* Log: `JarvisData/logs/jarvis.log`
* Autostart: Einstellungen → „Mit System starten“ legt
  `~/.config/autostart/jarvis.desktop` an (Start via `run_jarvis.sh`).
* Startmenü-Eintrag: `setup_linux.sh` schreibt
  `~/.local/share/applications/jarvis.desktop`.
* Deinstallation: Ordner löschen, `~/.config/autostart/jarvis.desktop`,
  `~/.local/share/applications/jarvis.desktop` und `JarvisData/` entfernen.
  Es werden keine Dienste installiert.

---

## 5. Fehlerbehebung

| Symptom | Ursache / Lösung |
|---|---|
| `ModuleNotFoundError: PySide6` | `venv-linux/bin/pip install -r requirements.txt` (oder `sudo dnf install python3-pyside6`) |
| Startet, aber kein Fenster (Wayland) | `QT_QPA_PLATFORM=wayland ./run_jarvis.sh`; bei Grafikfehlern `QT_QPA_PLATFORM=xcb` |
| „LM Studio wurde nicht gefunden“ | LM Studio starten, Modell laden, Server (Port 1234) starten, ↻ klicken |
| Kein Ton bei der Sprachausgabe | `piper-tts`/`kokoro-onnx` prüfen; Rückfall ist `espeak-ng` (`sudo dnf install espeak-ng`) |
| Keine Stimmen in den Einstellungen | deutsche Piper-Stimme wird beim ersten Vorlesen geladen (Internet nötig, `allow_downloads`) |
| Mikrofon nimmt nicht auf | `sounddevice` braucht PortAudio (`portaudio-devel`/`portaudio`/`portaudio19-dev`); Gerät in den Einstellungen wählen |
| OCR meldet „nicht installiert“ | `sudo dnf install tesseract tesseract-langpack-deu` bzw. `sudo pacman -S tesseract tesseract-data-deu` |
| Screenshot schlägt fehl | KDE: `spectacle` installieren; GNOME/wlroots: `grim` |
| „Fenster nicht gefunden“ | Eingabe-Tools: `sudo dnf install xdotool wmctrl`; Wayland-Sitzung nutzt KWin-Skripte nur für Aktionen auf dem aktiven Fenster |
| Lautstärke nicht lesbar | `pipewire-utils` (Fedora) / `pipewire` (Arch) installieren – `pactl` muss im PATH sein |
| Helligkeit nicht änderbar | Desktop-Monitore: `ddcutil` installieren und DDC/CI im Monitor-Menü einschalten; interne Panels: `brightnessctl`, Benutzer in Gruppe `video` |
| Zwischenablage leer | `wl-clipboard` (Wayland) bzw. `xclip`/`xsel` (X11) installieren |
| Absturz beim Start, `config.json defekt` | `JarvisData/data/config.json.corrupt` prüfen, Datei neu erzeugen lassen |
| „Hey Jarvis“ reagiert nicht | `openwakeword` fehlt: `venv-linux/bin/pip install --no-deps openwakeword` (Jarvis nutzt das ONNX-Backend, `tflite-runtime` ist nicht nötig). Mikrofon-Knopf funktioniert auch ohne Wake Word. |
| Kokoro-Stimme nicht wählbar | `kokoro-onnx` gibt es nur bis Python 3.13; unter 3.14 bleiben Piper/Edge (beide neuronal und offline bzw. online). |

---

## 6. Selbst nachsehen, was das System kann

Alle Plattform-Funktionen lassen sich ohne GUI prüfen:

```bash
venv-linux/bin/python - <<'PY'
from jarvis.utils import platform_compat as pc
print("System:", pc.distro_name(), "| Wayland:", pc.IS_WAYLAND)
for fn, label in [
    (pc.get_system_volume, "Lautstärke"),
    (pc.list_windows, "Fenster"),
    (pc.get_brightness, "Helligkeit"),
    (lambda: pc.mpris_players(), "MPRIS-Player"),
    (pc.get_active_window_name if hasattr(pc, "get_active_window_name") else pc.active_window_title, "Aktives Fenster"),
]:
    try:
        print(f"{label}: {fn()}")
    except Exception as exc:
        print(f"{label}: Fehler {exc}")
PY
```

`jarvis/utils/platform_compat.py` ist die einzige Stelle, an der neue
Betriebssystem-Unterschiede ergänzt werden sollten – die Tool-Module rufen
nur noch diese Funktionen auf.
