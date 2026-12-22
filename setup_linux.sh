#!/usr/bin/env bash
# Jarvis unter Linux einrichten: Systempakete, Python-Umgebung, Startmenue-Eintrag.
#
# Unterstuetzt Nobara/Fedora (dnf), CachyOS/Arch (pacman), Debian/Ubuntu (apt).
# Aufruf:
#   ./setup_linux.sh              fragt vor dem Installieren der Systempakete
#   ./setup_linux.sh --yes        installiert die Systempakete ohne Rueckfrage
#   ./setup_linux.sh --no-system  nur die Python-Umgebung (Pakete schon da)
set -euo pipefail

cd "$(dirname "$(readlink -f "$0")")"

INSTALL_SYSTEM=1
ASSUME_YES=0
for arg in "$@"; do
    case "$arg" in
        --yes|-y) ASSUME_YES=1 ;;
        --no-system) INSTALL_SYSTEM=0 ;;
        -h|--help)
            sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
    esac
done

# ---------------------------------------------------------------------------
# Distribution erkennen
# ---------------------------------------------------------------------------
PRETTY="Linux"
ID=""
ID_LIKE=""
if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    PRETTY="${PRETTY_NAME:-Linux}"
    ID="${ID:-}"
    ID_LIKE="${ID_LIKE:-}"
fi

FAMILY=""
case "$ID $ID_LIKE" in
    *arch*|*cachyos*) FAMILY="arch" ;;
    *fedora*|*nobara*|*rhel*) FAMILY="fedora" ;;
    *debian*|*ubuntu*) FAMILY="debian" ;;
esac

if [ -z "$FAMILY" ]; then
    if command -v pacman >/dev/null 2>&1; then FAMILY="arch"
    elif command -v dnf >/dev/null 2>&1; then FAMILY="fedora"
    elif command -v apt-get >/dev/null 2>&1; then FAMILY="debian"
    fi
fi

echo "Jarvis-Setup"
echo "  System:  $PRETTY"
echo "  Familie: ${FAMILY:-unbekannt}"
echo

# ---------------------------------------------------------------------------
# Systempakete
# ---------------------------------------------------------------------------
case "$FAMILY" in
    fedora)
        PKGS=(
            python3 python3-pip python3-devel gcc gcc-c++
            portaudio-devel
            pipewire-utils pipewire-pulseaudio wireplumber
            pulseaudio-utils
            xdg-utils
            tesseract tesseract-langpack-deu
            espeak-ng
            wl-clipboard xdotool wmctrl
            brightnessctl libnotify ffmpeg unzip
        )
        INSTALL_CMD=(sudo dnf install -y "${PKGS[@]}")
        ;;
    arch)
        PKGS=(
            python python-pip base-devel
            portaudio
            pipewire wireplumber pipewire-pulse
            libpulse
            xdg-utils
            tesseract tesseract-data-deu
            espeak-ng
            wl-clipboard xdotool wmctrl
            brightnessctl libnotify ffmpeg unzip
        )
        INSTALL_CMD=(sudo pacman -S --needed --noconfirm "${PKGS[@]}")
        ;;
    debian)
        PKGS=(
            python3 python3-venv python3-dev build-essential
            portaudio19-dev
            pipewire pulseaudio-utils
            xdg-utils
            tesseract-ocr tesseract-ocr-deu
            espeak-ng
            wl-clipboard xclip xdotool wmctrl
            brightnessctl libnotify-bin ffmpeg unzip
        )
        INSTALL_CMD=(sudo apt-get install -y "${PKGS[@]}")
        ;;
    *)
        echo "Unbekannte Distribution - bitte die Systempakete aus README_LINUX.md"
        echo "von Hand installieren (portaudio, tesseract, espeak-ng, xdg-utils,"
        echo "wl-clipboard, xdotool, brightnessctl, ffmpeg)."
        INSTALL_SYSTEM=0
        ;;
esac

if [ "$INSTALL_SYSTEM" = "1" ]; then
    echo "Systempakete (Audio, OCR, Zwischenablage, Fenster, Stimmen):"
    printf '  %s\n' "${PKGS[@]}"
    echo
    if [ -t 0 ] && [ "$ASSUME_YES" = "0" ]; then
        read -r -p "Jetzt mit sudo installieren? [j/N] " answer
        case "$answer" in
            j|J|y|Y) DO_INSTALL=1 ;;
            *) DO_INSTALL=0 ;;
        esac
    else
        DO_INSTALL="$ASSUME_YES"
    fi
    if [ "$DO_INSTALL" = "1" ]; then
        if ! command -v sudo >/dev/null 2>&1; then
            echo "sudo fehlt - bitte als root ausfuehren: ${INSTALL_CMD[*]}"
        else
            if [ "$FAMILY" = "debian" ]; then
                sudo apt-get update
            fi
            "${INSTALL_CMD[@]}" || {
                echo "Warnung: Die Systempakete konnten nicht vollstaendig"
                echo "installiert werden. Jarvis laeuft auch ohne sie - nur"
                echo "OCR/TTS/Zwischenablage brauchen sie."
            }
        fi
    else
        echo "Uebersprungen. Spaeter: ${INSTALL_CMD[*]}"
    fi
    echo
fi

# ---------------------------------------------------------------------------
# Python-Umgebung
# ---------------------------------------------------------------------------
# Bevorzugt eine erprobte Python-Version, falls mehrere installiert sind.
# Python 3.14 ist neu (Nobara 44/Fedora 44): onnxruntime-Wheels fuer die
# Sprachausgabe erscheinen dort spaeter - 3.12/3.13 laufen unveraendert.
PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
            PYTHON_BIN="$(command -v "$candidate")"
            break
        fi
    fi
done
if [ -z "$PYTHON_BIN" ]; then
    echo "Fehler: Python 3.11+ fehlt."
    echo "Nobara/Fedora:  sudo dnf install python3"
    echo "CachyOS/Arch:   sudo pacman -S python"
    exit 1
fi

PY_VER="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
echo "Python: $PY_VER ($PYTHON_BIN)"
major=$("$PYTHON_BIN" -c 'import sys; print(sys.version_info.major)')
minor=$("$PYTHON_BIN" -c 'import sys; print(sys.version_info.minor)')
if [ "$major" -eq 3 ] && [ "$minor" -ge 14 ]; then
    echo "Hinweis: Python 3.14 ist noch neu - fuer die Sprachausgabe (Piper/Kokoro,"
    echo "Wake Word) gibt es dort erst spaetere onnxruntime-Wheels. Der Rest laeuft."
fi

if [ ! -d venv-linux ]; then
    echo "Erzeuge Python-Umgebung: venv-linux/"
    # --copies: echter Interpreter statt Symlink. Auf Laufwerken ohne Symlinks
    # (NTFS/exFAT) entstehen sonst nicht startbare Platzhalterdateien.
    if ! "$PYTHON_BIN" -m venv --copies venv-linux; then
        echo "Fehler: venv konnte nicht erstellt werden."
        echo "Nobara/Fedora:  sudo dnf install python3-virtualenv"
        echo "CachyOS/Arch:   sudo pacman -S python-virtualenv"
        echo "Debian/Ubuntu:  sudo apt install python3-venv"
        exit 1
    fi
fi

# Startet der venv-Interpreter nicht (z.B. Symlink-Platzhalter), wird er aus
# dem System-Python ersetzt. Sonst startet das Backend nie.
if ! venv-linux/bin/python -c 'import sys' >/dev/null 2>&1; then
    echo "Repariere venv-linux: Interpreter war nicht startbar."
    for name in python python3 python3."$minor"; do
        cp -f "$PYTHON_BIN" "venv-linux/bin/$name"
        chmod +x "venv-linux/bin/$name"
    done
fi

PY="venv-linux/bin/python"
"$PY" -m pip install --upgrade pip
echo
echo "Installiere Python-Pakete (das dauert beim ersten Mal einige Minuten) ..."
"$PY" -m pip install -r requirements.txt

# openWakeWord ("Hey Jarvis") haengt an tflite-runtime, fuer das es unter Linux
# ab Python 3.12 keine Wheels gibt. Jarvis nutzt das ONNX-Backend, deshalb
# ohne Abhaengigkeiten installieren (onnxruntime/numpy sind schon da).
if ! "$PY" -c 'import openwakeword.model' >/dev/null 2>&1; then
    echo "Installiere openWakeWord (ONNX-Backend) ..."
    # openwakeword braucht scipy/scikit-learn fuer seine Audio-Merkmale.
    "$PY" -m pip install -q scipy scikit-learn \
        || echo "Hinweis: scipy/scikit-learn fehlen - Wake Word bleibt aus."
    "$PY" -m pip install --no-deps openwakeword \
        || echo "Hinweis: openWakeWord nicht installierbar - das Wake Word" \
                "\"Hey Jarvis\" bleibt aus, Spracheingabe per Mikrofon-Knopf geht."
fi
echo

# ---------------------------------------------------------------------------
# Startmenue-Eintrag
# ---------------------------------------------------------------------------
APPS_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS_DIR"
# Pfad kann Leerzeichen enthalten (z.B. "opencode projekts"): Exec MUSS
# gequotet werden, sonst zerlegt der Desktop-Parser den Pfad in Argumente.
APP_DIR="$(pwd)"
if [ -x "$APP_DIR/dist-linux/Jarvis-Desktop" ] && [ -f "$APP_DIR/start-jarvis.sh" ]; then
    LAUNCHER="$APP_DIR/start-jarvis.sh"
else
    LAUNCHER="$APP_DIR/run_jarvis.sh"
fi
ICON="$APP_DIR/jarvis.png"
[ -f "$ICON" ] || ICON="utilities-terminal"
cat > "$APPS_DIR/jarvis.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Jarvis
Comment=Lokaler KI-Assistent (Jarvis)
Exec="$LAUNCHER"
Path=$APP_DIR
Icon=$ICON
Terminal=false
Categories=Utility;AudioVideo;Office;
Keywords=jarvis;assistant;ki;ai;sprachassistent;
EOF
chmod +x "$APPS_DIR/jarvis.desktop" run_jarvis.sh start-jarvis.sh setup_linux.sh
command -v update-desktop-database >/dev/null 2>&1 && \
    update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true
echo "Startmenue-Eintrag: $APPS_DIR/jarvis.desktop"

# ---------------------------------------------------------------------------
# Abschluss
# ---------------------------------------------------------------------------
echo
echo "Fertig. Starten mit:"
echo "  ./run_jarvis.sh"
echo
echo "Was noch fehlt, meldet Jarvis selbst (z.B. Tesseract, Stimmen, Modell)."
echo "Ein Sprachmodell: LM Studio (Linux-AppImage) auf Port 1234 - oder in den"
echo "Einstellungen 'Cloud/API' mit eigenem Key. Details: README_LINUX.md"
