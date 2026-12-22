#!/usr/bin/env bash
# Baut die Tauri-Huelle (Rust) fuer Linux - das Gegenstueck zu Jarvis.exe.
#
# Systempakete:
#   Fedora/Nobara: sudo dnf install gcc gcc-c++ make webkit2gtk4.1-devel \
#                      javascriptcoregtk4.1-devel libsoup3-devel gtk3-devel \
#                      librsvg2-devel openssl-devel
#   Arch/CachyOS:  sudo pacman -S --needed base-devel webkit2gtk-4.1 gtk3 \
#                      libsoup3 librsvg openssl
# Rust selbst: rustup (https://rustup.rs) oder dnf/pacman (rust cargo).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

if [ ! -f desktop/src-tauri/Cargo.toml ]; then
  echo "Fehler: desktop/src-tauri/Cargo.toml fehlt - falscher Ordner?" >&2
  exit 1
fi
if ! command -v cargo >/dev/null 2>&1; then
  echo "Rust/cargo fehlt. Entweder 'curl -sSf https://sh.rustup.rs | sh'" >&2
  echo "oder das Distributionspaket 'cargo' installieren." >&2
  exit 1
fi

cargo build --release --manifest-path desktop/src-tauri/Cargo.toml

mkdir -p dist-linux
install -m 755 desktop/src-tauri/target/release/jarvis-desktop dist-linux/Jarvis-Desktop

echo
echo "Fertig: dist-linux/Jarvis-Desktop"
echo "Starten: ./start-jarvis.sh  (setzt den NVIDIA/Wayland-Workaround)"
echo "Sie startet das Backend selbst (dist-linux/Jarvis, jarvis-backend,"
echo "venv-linux/bin/python3 oder System-Python) und zeigt dessen Web-Oberflaeche."
