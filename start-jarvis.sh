#!/usr/bin/env bash
# Startet Jarvis: Tauri-Huelle + Python-Backend aus dem venv.
# NVIDIA unter Wayland: ohne den DMABUF-Workaround bleibt das Fenster unsichtbar.
set -u
ROOT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$ROOT"

BIN="$ROOT/dist-linux/Jarvis-Desktop"
if [ ! -x "$BIN" ]; then
    echo "Fehler: $BIN fehlt." >&2
    echo "Erst bauen: ./build_linux_desktop.sh" >&2
    exit 1
fi

export WEBKIT_DISABLE_DMABUF_RENDERER=1
exec "$BIN" "$@"
