"""Sicherheitsregeln fuer das Tool-System."""
from __future__ import annotations

import os
from typing import Iterable

CRITICAL_PROCESSES = {
    # Windows
    "winlogon.exe",
    "csrss.exe",
    "smss.exe",
    "services.exe",
    "lsass.exe",
    "wininit.exe",
    "system",
    "registry",
    "svchost.exe",
    "dwm.exe",
    "fontdrvhost.exe",
    "winlogon",
    # Linux (Nobara/Fedora, CachyOS/Arch): Init, Session, Display-Server
    "systemd",
    "init",
    "kthreadd",
    "systemd-journald",
    "systemd-logind",
    "systemd-udevd",
    "dbus-daemon",
    "dbus-broker",
    "kwin_wayland",
    "kwin_x11",
    "plasmashell",
    "gnome-shell",
    "Xorg",
    "Xwayland",
    "pipewire",
    "pipewire-pulse",
    "wireplumber",
    "polkitd",
    "gdm",
    "gdm-wayland-session",
    "sddm",
    "sshd",
}

DANGEROUS_SCRIPT_SUFFIXES = {
    ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".msi", ".reg",
    ".py", ".pyw", ".lnk", ".scr", ".hta", ".jar",
}

PROTECTED_PATH_PARTS = {
    "windows\\system32",
    "windows\\syswow64",
    "program files\\windows defender",
}

# Passwoerter / Anmeldedaten: Diese Pfade und Dateien darf Jarvis NIE lesen
# oder oeffnen. Blockiert Browser-Logindaten, Passwort-Manager, Windows
# Credential Manager/Vault, SSH- und Schluesseldateien sowie Dateinamen, die
# auf Geheimnisse hindeuten.
CREDENTIAL_PATH_PARTS = {
    "google\\chrome\\user data",
    "microsoft\\edge\\user data",
    "bravesoftware\\brave-browser\\user data",
    "opera software\\opera\\user data",
    "vivaldi\\user data",
    "chromium\\user data",
    "mozilla\\firefox\\profiles",
    "microsoft\\credentials",
    "microsoft\\vault",
    "\\vault\\",
    "1password",
    "bitwarden",
    "keepass",
    ".ssh",
    "dpapi",
    # Linux: Browser-Profile, Schluesselbunde und Passwort-Speicher
    # (Pfade werden vor dem Vergleich kleingeschrieben).
    ".config/google-chrome",
    ".config/chromium",
    ".config/microsoft-edge",
    ".config/bravesoftware",
    ".config/vivaldi",
    ".mozilla/firefox",
    ".local/share/keyrings",
    ".password-store",
    ".gnupg",
    ".pki",
}

# Nur echte Passwort-Speicher. Frueher standen hier generische Woerter wie
# "secret", "token" und "credential" - dadurch war z.B. die von Google
# heruntergeladene client_secret_*.json unsichtbar: die Dateisuche meldete
# "nicht gefunden", obwohl die Datei im Downloads-Ordner lag, und ein Login
# war unmoeglich. Passwort-Datenbanken bleiben gesperrt.
CREDENTIAL_NAME_PARTS = {
    "login data",
    "web data",
    "cookies",
    "key4.db",
    "logins.json",
    "cert9.db",
    "cert8.db",
    "cookies.sqlite",
    "passwords.txt",
    "passwoerter",
    "passworter",
}

CREDENTIAL_EXTENSIONS = {
    ".kdbx", ".kdb", ".ppk", ".rdp", ".gpg", ".pem", ".key", ".env",
}


def is_critical_process(process_name: str) -> bool:
    name = os.path.basename((process_name or "").strip().lower())
    stem = os.path.splitext(name)[0]
    # Beidseitig kleinschreiben: in CRITICAL_PROCESSES stehen Linux-Namen
    # wie "Xorg"/"Xwayland" mit Grossbuchstaben, die sonst nie greifen.
    critical = {entry.lower() for entry in CRITICAL_PROCESSES}
    return name in critical or stem in critical


def _normalized_real(path: str) -> str:
    expanded = os.path.expandvars(os.path.expanduser(str(path or "")))
    try:
        return os.path.realpath(os.path.normpath(expanded)).lower()
    except (OSError, ValueError):
        return os.path.normpath(expanded).lower()


def is_dangerous_path(path: str) -> bool:
    normalized = _normalized_real(path)
    return any(part in normalized for part in PROTECTED_PATH_PARTS)


def is_credential_path(path: str) -> bool:
    """True, wenn der Pfad eine Passwort-/Anmeldedatei oder einen
    Passwort-Speicher betrifft. Jarvis darf darauf keinen Zugriff haben."""
    normalized = _normalized_real(path)
    if any(part in normalized for part in CREDENTIAL_PATH_PARTS):
        return True
    name = os.path.basename(normalized)
    if any(part in name for part in CREDENTIAL_NAME_PARTS):
        return True
    return os.path.splitext(name)[1] in CREDENTIAL_EXTENSIONS


def is_script_file(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in DANGEROUS_SCRIPT_SUFFIXES


def clean_text(value: object, max_len: int = 4000) -> str:
    text = str(value if value is not None else "")
    cleaned = "".join(ch for ch in text if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    return cleaned.strip()[:max_len]


def first_of(values: Iterable[str], *names: str):
    for value in values:
        for name in names:
            if name in (value or "").lower():
                return value
    return None
