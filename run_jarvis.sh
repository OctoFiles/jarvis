#!/usr/bin/env bash
# Jarvis unter Linux starten (Nobara/Fedora, CachyOS/Arch, Wayland oder X11).
#
#   ./run_jarvis.sh            normal starten
#   ./run_jarvis.sh --satellite  als Satellit (Laptop als Mikro/Lautsprecher)
#   JARVIS_ROOT=/pfad ./run_jarvis.sh   anderer Datenordner
#
# Nutzt automatisch die Projekt-Umgebung (venv-linux/ oder .venv/), sonst python3.
set -euo pipefail

cd "$(dirname "$(readlink -f "$0")")"

PYTHON=""
for candidate in "venv-linux/bin/python" ".venv/bin/python"; do
    if [ -x "$candidate" ]; then
        PYTHON="$candidate"
        break
    fi
done
if [ -z "$PYTHON" ]; then
    PYTHON="$(command -v python3 || true)"
fi
if [ -z "$PYTHON" ]; then
    echo "Fehler: python3 wurde nicht gefunden."
    echo "Nobara/Fedora:  sudo dnf install python3"
    echo "CachyOS/Arch:   sudo pacman -S python"
    exit 1
fi

# Ohne PySide6 (z.B. System-Python statt venv) startet das Fenster nicht.
if ! "$PYTHON" -c 'import PySide6' >/dev/null 2>&1; then
    echo "Fehler: PySide6 fehlt in $PYTHON."
    echo "Einmalig einrichten: ./setup_linux.sh  (legt venv-linux/ an)"
    exit 1
fi

# Wayland: Qt soll die native Wayland-Plattform nutzen. Auf X11 bleibt es bei xcb.
if [ "${XDG_SESSION_TYPE:-}" = "wayland" ] && [ -z "${QT_QPA_PLATFORM:-}" ]; then
    export QT_QPA_PLATFORM="wayland;xcb"
fi

# XDG-Autostart/.desktop-Start hat kein Terminal: Fehler landen im Log
# (JarvisData/logs/jarvis.log) statt in einer unsichtbaren Konsole.
if [ ! -t 1 ]; then
    exec "$PYTHON" main.py "$@" >/dev/null 2>&1
fi

exec "$PYTHON" main.py "$@"
