"""Plattform-Schicht: alles, was Jarvis unter Windows und Linux unterscheidet.

Zielsysteme: **Windows**, **Nobara/Fedora (KDE Plasma)** und
**CachyOS/Arch (KDE Plasma)** - jeweils mit Wayland *oder* X11.

Alle Funktionen sind so gebaut, dass ein fehlendes Werkzeug nur eine
ehrliche Fehlermeldung erzeugt und niemals eine Ausnahme nach aussen
dringt. Die konkreten Backends (in dieser Reihenfolge):

| Aufgabe              | Windows              | Linux                                   |
|----------------------|----------------------|-----------------------------------------|
| Datei/URL oeffnen    | ``os.startfile``     | ``xdg-open``                            |
| Audio abspielen      | ``winsound``         | ``paplay``/``pw-play``/``ffplay``/``aplay`` |
| Autostart            | ``Run``-Registry     | ``~/.config/autostart/jarvis.desktop``  |
| App-Start            | Startmenue/Registry  | ``.desktop``-Dateien + ``gtk-launch``   |
| Fenster              | ``win32gui``         | KWin-Skript (Wayland) / xdotool / wmctrl|
| Lautstaerke          | ``pycaw``            | ``pactl`` (PipeWire) / ``wpctl``        |
| Medien-Tasten        | ``pyautogui``        | MPRIS ueber ``gdbus``                   |
| Helligkeit           | WMI / Twinkle Tray   | ``ddcutil`` (Monitore) / ``brightnessctl`` / sysfs |
| Screenshot           | ``mss``              | ``spectacle`` (KDE) / ``grim`` / ``mss``|
| Zwischenablage       | ``pyperclip``        | ``wl-copy``/``xclip``/Qt                |
| Energie/Sperren      | ``shutdown``/WinAPI  | ``loginctl``/``systemctl``              |
| Papierkorb           | ``SHEmptyRecycleBin``| ``gio trash --empty``                   |

Die Module der Tool-Ebene rufen nur noch diese Funktionen auf, damit es
keine zweite Wahrheit ueber das Betriebssystem gibt.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from jarvis.utils.logger import log

# ---------------------------------------------------------------------------
# Grunddaten
# ---------------------------------------------------------------------------
IS_WINDOWS = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")
IS_MAC = sys.platform == "darwin"
IS_KDE = IS_LINUX and "kde" in (os.environ.get("XDG_CURRENT_DESKTOP", "") or "").lower()
IS_WAYLAND = IS_LINUX and (
    bool(os.environ.get("WAYLAND_DISPLAY"))
    or (os.environ.get("XDG_SESSION_TYPE", "") or "").lower() == "wayland"
)

# Windows: kein Konsolenfenster fuer Hilfsprozesse aufblitzen lassen.
# Linux kennt das Flag nicht; subprocess erlaubt creationflags=0.
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

DEVNULL = subprocess.DEVNULL


def have(tool: str) -> bool:
    """True, wenn ein Programm im PATH liegt."""
    try:
        return shutil.which(tool) is not None
    except Exception:
        return False


def platform_name() -> str:
    if IS_WINDOWS:
        return "Windows"
    if IS_LINUX:
        return "Linux"
    return sys.platform


def distro_name() -> str:
    """Lesbarer Distributionsname (z.B. 'Nobara Linux 44 (KDE Plasma Desktop Edition)')."""
    if not IS_LINUX:
        return platform_name()
    try:
        with open("/etc/os-release", "r", encoding="utf-8") as fh:
            data = {}
            for line in fh:
                if "=" in line:
                    key, value = line.rstrip("\n").split("=", 1)
                    data[key] = value.strip().strip('"')
        return data.get("PRETTY_NAME") or data.get("NAME") or "Linux"
    except OSError:
        return "Linux"


def distro_family() -> str:
    """'arch' (CachyOS/Arch), 'fedora' (Nobara/Fedora), 'debian' oder ''."""
    if not IS_LINUX:
        return ""
    try:
        with open("/etc/os-release", "r", encoding="utf-8") as fh:
            text = fh.read().lower()
    except OSError:
        return ""
    if "arch" in text or "cachyos" in text:
        return "arch"
    if "fedora" in text or "nobara" in text or "rhel" in text:
        return "fedora"
    if "debian" in text or "ubuntu" in text:
        return "debian"
    return ""


def install_hint(packages: Dict[str, str], reason: str = "") -> str:
    """Baut einen passenden Installationshinweis fuer die erkannte Distribution.

    ``packages`` bildet Familie -> Paketnamen ab, z.B.
    ``{"fedora": "brightnessctl", "arch": "brightnessctl"}``.
    """
    family = distro_family()
    package = packages.get(family) or next(iter(packages.values()), "")
    if family == "arch":
        cmd = f"sudo pacman -S {package}"
    elif family == "fedora":
        cmd = f"sudo dnf install {package}"
    elif family == "debian":
        cmd = f"sudo apt install {package}"
    else:
        cmd = f"installiere {package}"
    prefix = f"{reason} " if reason else ""
    return f"{prefix}Bitte installieren: {cmd}"


# ---------------------------------------------------------------------------
# Prozess-Helfer
# ---------------------------------------------------------------------------
def gui_env(env: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Umgebung fuer grafische Kindprozesse (Dateien, Ordner, Apps, URLs).

    Der headless Backend-Prozess setzt ``QT_QPA_PLATFORM=offscreen`` fuer seine
    eigene Qt-Instanz. Wird diese Variable an ``xdg-open``/``kde-open``
    vererbt, startet KDE die Ziel-App (Kate, Dolphin, ...) als Systemdienst
    ebenfalls offscreen - das Fenster existiert, ist aber nie sichtbar.
    Deshalb wird nur der Offscreen-Marker entfernt; echte Wayland-/X11-Werte
    und alle Sitzungsvariablen bleiben unveraendert.
    """
    result = dict(os.environ if env is None else env)
    platform = str(result.get("QT_QPA_PLATFORM", "") or "").strip().lower()
    if platform.startswith("offscreen"):
        result.pop("QT_QPA_PLATFORM", None)
    return result


def run(cmd: List[str] | str, timeout: float = 10.0, **kwargs) -> subprocess.CompletedProcess:
    """Kurzer, nie werfender Unterprozess (stdout/stderr werden eingesammelt)."""
    options = dict(capture_output=True, text=True, errors="replace",
                   timeout=timeout, check=False)
    options.update(kwargs)
    if IS_WINDOWS:
        options.setdefault("creationflags", NO_WINDOW)
    return subprocess.run(cmd, **options)


def run_text(cmd: List[str] | str, timeout: float = 10.0) -> str:
    """stdout eines Befehls oder '' bei jeglichem Fehler."""
    try:
        result = run(cmd, timeout=timeout)
        if result.returncode != 0:
            return ""
        return (result.stdout or "").strip()
    except Exception as exc:
        log.debug("Befehl fehlgeschlagen (%s): %s", cmd, exc)
        return ""


def popen(cmd: List[str] | str, cwd: Optional[str] = None, close_fds: bool = True,
          env_extra: Optional[Dict[str, str]] = None) -> subprocess.Popen:
    """Startet ein Programm im Hintergrund, ohne die GUI zu blockieren."""
    options: dict = dict(cwd=cwd, close_fds=close_fds,
                         stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL,
                         env={**gui_env(), **(env_extra or {})})
    if IS_WINDOWS:
        options["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | NO_WINDOW
    else:
        options["start_new_session"] = True
    return subprocess.Popen(cmd, **options)  # noqa: S603


# ---------------------------------------------------------------------------
# Oeffnen von Dateien, Ordnern und Adressen
# ---------------------------------------------------------------------------
def open_path(path: str) -> None:
    """Oeffnet eine Datei oder einen Ordner mit der Standard-Anwendung.

    Wirft ``OSError``, wenn das nicht moeglich ist (Aufrufer zeigen daraus
    eine Meldung) - genau wie ``os.startfile`` unter Windows.
    """
    target = os.path.abspath(os.path.expanduser(str(path)))
    if IS_WINDOWS:
        os.startfile(target)  # noqa: S606
        return
    opener = shutil.which("xdg-open")
    if not opener:
        raise OSError(install_hint(
            {"fedora": "xdg-utils", "arch": "xdg-utils", "debian": "xdg-utils"},
            "Zum Oeffnen von Dateien fehlt xdg-open.",
        ))
    try:
        subprocess.Popen(  # noqa: S603
            [opener, target],
            stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL,
            start_new_session=True, close_fds=True,
            env=gui_env(),
        )
    except OSError as exc:
        raise OSError(f"xdg-open konnte '{target}' nicht oeffnen: {exc}") from exc


def open_uri(uri: str) -> None:
    """Oeffnet eine Adresse (http(s), Datei-URL oder eigenes Schema wie spotify:)."""
    text = str(uri or "").strip()
    if not text:
        raise OSError("Keine Adresse angegeben.")
    if IS_WINDOWS:
        os.startfile(text)  # noqa: S606
        return
    if IS_MAC:
        subprocess.Popen(["open", text], close_fds=True, env=gui_env())  # noqa: S603,S607
        return
    # Linux: xdg-open mit sauberer GUI-Umgebung fuer alle Adressen/Schemata.
    # So kann auch ein Qt-basierter Browser nicht offscreen starten, wenn das
    # headless Backend gerade QT_QPA_PLATFORM=offscreen gesetzt hat.
    opener = shutil.which("xdg-open")
    is_web = text.lower().startswith(("http://", "https://"))
    if opener:
        try:
            subprocess.Popen(  # noqa: S603
                [opener, text],
                stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL,
                start_new_session=True, close_fds=True,
                env=gui_env(),
            )
            return
        except OSError as exc:
            if not is_web:
                raise OSError(f"xdg-open konnte '{text}' nicht oeffnen: {exc}") from exc
    if is_web:
        if not webbrowser.open(text):
            raise OSError("Es wurde kein Standard-Browser gefunden.")
        return
    raise OSError("xdg-open fehlt (Paket xdg-utils).")


# ---------------------------------------------------------------------------
# Audio: kurze Effekte und WAV-Dateien abspielen
# ---------------------------------------------------------------------------
_AUDIO_LOCK = threading.Lock()
_AUDIO_PROCESS: Optional[subprocess.Popen] = None
_AUDIO_TEMP: Optional[str] = None

_LINUX_PLAYERS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("paplay", ()),
    ("pw-play", ()),
    ("ffplay", ("-nodisp", "-autoexit", "-loglevel", "quiet")),
    ("aplay", ("-q",)),
    ("mpv", ("--really-quiet", "--no-video", "--no-terminal")),
    ("cvlc", ("--play-and-exit", "--quiet", "--intf", "dummy")),
)


def audio_player_command(path: str) -> Optional[List[str]]:
    """Erster verfuegbarer Linux-Audioplayer fuer eine Datei (None = keiner)."""
    for tool, extra in _LINUX_PLAYERS:
        exe = shutil.which(tool)
        if exe:
            return [exe, *extra, path]
    return None


def stop_audio() -> None:
    """Bricht die aktuelle Wiedergabe ab."""
    if IS_WINDOWS:
        try:
            import winsound

            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
        return
    global _AUDIO_PROCESS
    with _AUDIO_LOCK:
        process = _AUDIO_PROCESS
        _AUDIO_PROCESS = None
    if process is None:
        return
    try:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                process.kill()
    except Exception:
        pass


def play_audio_file_async(path: str) -> bool:
    """Spielt eine Audiodatei im Hintergrund (Win: winsound, Linux: Player-CLI)."""
    if not path or not os.path.isfile(path):
        return False
    if IS_WINDOWS:
        try:
            import winsound

            winsound.PlaySound(
                path,
                winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
            return True
        except Exception as exc:
            log.warning("winsound konnte %s nicht abspielen: %s", path, exc)
            return False
    stop_audio()
    command = audio_player_command(os.path.abspath(path))
    if not command:
        log.warning(
            "Kein Audioplayer gefunden (%s)",
            install_hint({"fedora": "pipewire-utils", "arch": "pipewire",
                          "debian": "pulseaudio-utils"}),
        )
        return False
    try:
        process = subprocess.Popen(  # noqa: S603
            command, stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL,
            start_new_session=True, close_fds=True,
        )
    except OSError as exc:
        log.warning("Audioplayer konnte nicht starten: %s", exc)
        return False
    global _AUDIO_PROCESS
    with _AUDIO_LOCK:
        _AUDIO_PROCESS = process
    return True


def play_wav_bytes(data: bytes) -> bool:
    """Spielt einen WAV-Puffer asynchron ab (fuer die kurzen Bestaetigungstoene)."""
    if not data:
        return False
    if IS_WINDOWS:
        try:
            import winsound

            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass
        try:
            winsound.PlaySound(data, winsound.SND_MEMORY | winsound.SND_ASYNC)
            return True
        except Exception:
            return False
    global _AUDIO_TEMP
    try:
        fd, path = tempfile.mkstemp(prefix="jarvis_cue_", suffix=".wav")
    except OSError:
        return False
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except OSError:
        return False
    ok = play_audio_file_async(path)
    # Alte Datei erst loeschen, wenn die neue Wiedergabe laeuft: der Player
    # liest die Datei erst nach dem Start.
    old = _AUDIO_TEMP
    _AUDIO_TEMP = path
    if old and old != path:
        _remove_later(old)
    return ok


def _remove_later(path: str, delay: float = 5.0) -> None:
    def _job() -> None:
        time.sleep(delay)
        try:
            os.remove(path)
        except OSError:
            pass

    threading.Thread(target=_job, daemon=True, name="JarvisTempAudio").start()


# ---------------------------------------------------------------------------
# Autostart
# ---------------------------------------------------------------------------
AUTOSTART_NAME = "JarvisAssistant"


def jarvis_root() -> str:
    from jarvis.utils.helpers import project_root

    return project_root()


def autostart_command() -> str:
    """Befehl, mit dem Jarvis beim Anmelden gestartet werden soll."""
    root = jarvis_root()
    # Gebaute Tauri-Oberflaeche bevorzugen, wenn vorhanden.
    for candidate in (
        os.path.join(root, "desktop", "src-tauri", "target", "release",
                     "jarvis-desktop.exe" if IS_WINDOWS else "jarvis-desktop"),
        os.path.join(root, "dist", "Jarvis", "Jarvis" + (".exe" if IS_WINDOWS else "")),
    ):
        if os.path.isfile(candidate):
            return f'"{candidate}"'
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    main_py = os.path.join(root, "main.py")
    if IS_WINDOWS:
        exe = sys.executable
        if os.path.basename(exe).lower() == "python.exe":
            pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
            if os.path.exists(pythonw):
                exe = pythonw
        return f'"{exe}" "{main_py}"'
    return f'"{sys.executable}" "{main_py}"'


def autostart_file() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "autostart", "jarvis.desktop")


def _desktop_quote(command: str) -> str:
    """Escaped einen Exec-Wert fuer .desktop-Dateien (Regeln der Spezifikation)."""
    return command.replace("\\", "\\\\").replace('"', '\\"')


def set_autostart(enabled: bool) -> bool:
    """Legt Jarvis in den Autostart (Registry unter Windows, .desktop unter Linux)."""
    if IS_WINDOWS:
        return _set_autostart_windows(enabled)
    return _set_autostart_linux(enabled)


def _set_autostart_linux(enabled: bool) -> bool:
    path = autostart_file()
    try:
        if not enabled:
            if os.path.isfile(path):
                os.remove(path)
            return True
        os.makedirs(os.path.dirname(path), exist_ok=True)
        icon = os.path.join(jarvis_root(), "jarvis.png")
        icon_line = f"Icon={icon}\n" if os.path.isfile(icon) else "Icon=utilities-terminal\n"
        content = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=Jarvis\n"
            "Comment=Lokaler KI-Assistent (Jarvis)\n"
            f"Exec={_desktop_quote(autostart_command())}\n"
            f"Path={jarvis_root()}\n"
            f"{icon_line}"
            "Terminal=false\n"
            "StartupNotify=false\n"
            "X-GNOME-Autostart-enabled=true\n"
            "X-KDE-autostart-after=panel\n"
        )
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.chmod(path, 0o644)
        return True
    except OSError as exc:
        log.warning("Autostart konnte nicht gesetzt werden: %s", exc)
        return False


def _set_autostart_windows(enabled: bool) -> bool:
    try:
        import winreg
    except ImportError:
        return False
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0,
                            winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ,
                                  autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Programme finden und starten (Linux: .desktop-Dateien)
# ---------------------------------------------------------------------------
@dataclass
class DesktopEntry:
    """Ein installiertes Programm aus einer .desktop-Datei."""

    name: str
    desktop_id: str      # z.B. "org.mozilla.firefox.desktop"
    path: str            # Pfad der .desktop-Datei
    exec_line: str       # roher Exec=-Wert
    terminal: bool = False
    nodisplay: bool = False


_DESKTOP_CACHE: Optional[List[DesktopEntry]] = None


def _desktop_dirs() -> List[str]:
    home = os.path.expanduser("~")
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    dirs = [os.path.join(data_home, "applications")]
    for base in data_dirs:
        if base.strip():
            dirs.append(os.path.join(base.strip(), "applications"))
    # Flatpak-Exporte (CachyOS/Nobara installieren viele Apps als Flatpak).
    dirs.extend([
        os.path.join(data_home, "flatpak", "exports", "share", "applications"),
        "/var/lib/flatpak/exports/share/applications",
    ])
    unique: List[str] = []
    for folder in dirs:
        if folder not in unique and os.path.isdir(folder):
            unique.append(folder)
    return unique


def _parse_desktop_file(path: str) -> Optional[DesktopEntry]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    if "[Desktop Entry]" not in text:
        return None
    section = ""
    values: Dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line
            continue
        if section and section != "[Desktop Entry]":
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            values.setdefault(key.strip(), value.strip())
    if values.get("Type", "Application") != "Application":
        return None
    name = values.get("Name") or ""
    exec_line = values.get("Exec") or ""
    if not name or not exec_line:
        return None
    localized = _localized_name(values)
    return DesktopEntry(
        name=localized or name,
        desktop_id=os.path.basename(path),
        path=path,
        exec_line=exec_line,
        terminal=values.get("Terminal", "false").lower() == "true",
        nodisplay=values.get("NoDisplay", "false").lower() == "true",
    )


def _localized_name(values: Dict[str, str]) -> str:
    for key in ("Name[de]", "Name[de_DE]", "Name[en]"):
        if values.get(key):
            return values[key]
    return ""


def desktop_entries(reload: bool = False) -> List[DesktopEntry]:
    """Alle installierten .desktop-Programme (gecacht)."""
    global _DESKTOP_CACHE
    if _DESKTOP_CACHE is not None and not reload:
        return _DESKTOP_CACHE
    entries: List[DesktopEntry] = []
    seen: set = set()
    for folder in _desktop_dirs():
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for filename in names:
            if not filename.endswith(".desktop"):
                continue
            entry = _parse_desktop_file(os.path.join(folder, filename))
            if entry is None or entry.nodisplay:
                continue
            key = entry.desktop_id
            if key in seen:
                continue
            seen.add(key)
            entries.append(entry)
    _DESKTOP_CACHE = entries
    return entries


def _strip_field_codes(exec_line: str) -> List[str]:
    """Wandelt einen Exec=-Wert in eine Argumentliste um.

    Platzhalter (%f, %U, %i ...) werden entfernt; Anführungszeichen und
    Backslash-Escapes der Desktop-Spezifikation werden aufgeloest.
    """
    cleaned = re.sub(r"@@[a-zA-Z]?", "", exec_line)
    cleaned = re.sub(r"%[a-zA-Z]", "", cleaned)
    try:
        parts = shlex.split(cleaned)
    except ValueError:
        parts = cleaned.split()
    result: List[str] = []
    env_mode = False
    for part in parts:
        part = part.replace("\\\\", "\\")
        if part in ("env", "/usr/bin/env"):
            env_mode = True
            continue
        if env_mode and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", part):
            continue  # Umgebungsvariable, kein Programmargument
        if part in ("%", "@@") or not part.strip():
            continue
        env_mode = False
        result.append(part)
    return [p for p in result if p]


def _desktop_exec_env(exec_line: str) -> Dict[str, str]:
    """Liest env VAR=WERT-Zuweisungen aus einem Exec=-Wert."""
    env: Dict[str, str] = {}
    try:
        parts = shlex.split(re.sub(r"%[a-zA-Z]", "", exec_line))
    except ValueError:
        parts = str(exec_line or "").split()
    env_mode = False
    for part in parts:
        if part in ("env", "/usr/bin/env"):
            env_mode = True
            continue
        if env_mode and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", part):
            key, value = part.split("=", 1)
            env[key] = value
            continue
        if env_mode:
            break
    return env


def launch_desktop_entry(entry: DesktopEntry) -> bool:
    """Startet ein Programm aus einer .desktop-Datei."""
    if IS_WINDOWS:  # pragma: no cover - Windows nutzt die Registry
        return False
    # 1) gtk-launch: respektiert DBusActivation und StartNotify korrekt.
    if have("gtk-launch"):
        try:
            result = run(["gtk-launch", entry.desktop_id], timeout=10, env=gui_env())
            if result.returncode == 0:
                return True
        except Exception as exc:
            log.debug("gtk-launch fehlgeschlagen (%s): %s", entry.desktop_id, exc)
    # 2) gio launch (GNOME/KDE vorhanden, versteht DBusActivatable)
    if have("gio"):
        try:
            result = run(["gio", "launch", entry.path], timeout=10, env=gui_env())
            if result.returncode == 0:
                return True
        except Exception as exc:
            log.debug("gio launch fehlgeschlagen (%s): %s", entry.path, exc)
    # 3) Exec direkt ausfuehren (mit ersetzten Platzhaltern).
    command = _strip_field_codes(entry.exec_line)
    if not command:
        return False
    if entry.terminal:
        terminal = _terminal_command(command)
        if terminal:
            command = terminal
    try:
        popen(command, env_extra=_desktop_exec_env(entry.exec_line))
        return True
    except OSError as exc:
        log.warning("Programm %s konnte nicht starten: %s", entry.name, exc)
        return False


def _terminal_command(command: List[str]) -> Optional[List[str]]:
    """Verpackt einen Befehl in ein Terminal (nur fuer Terminal=true-Apps)."""
    joined = shlex.join(command)
    for tool, args in (
        ("konsole", ["-e", "bash", "-lc", joined]),
        ("gnome-terminal", ["--", "bash", "-lc", joined]),
        ("xterm", ["-e", "bash", "-lc", joined]),
    ):
        exe = shutil.which(tool)
        if exe:
            return [exe, *args]
    return None


def find_desktop_entries(query: str) -> List[DesktopEntry]:
    """Alle Programme, deren Name den Suchbegriff enthaelt (case-insensitive)."""
    needle = str(query or "").strip().lower()
    if not needle:
        return []
    hits = []
    for entry in desktop_entries():
        haystack = f"{entry.name} {entry.desktop_id}".lower()
        if needle in haystack:
            hits.append(entry)
    return hits


def launch_by_name(name: str) -> Tuple[bool, str]:
    """Startet ein Programm ueber seinen Namen (Fuzzy/Exact ueber .desktop)."""
    import difflib

    query = str(name or "").strip()
    if not query:
        return False, "Kein Programmname angegeben."
    lowered = query.lower()
    entries = desktop_entries()
    # 1) exakter Name oder exakte .desktop-ID
    for entry in entries:
        if lowered in (entry.name.lower(), entry.desktop_id.lower()):
            if launch_desktop_entry(entry):
                return True, f"{entry.name} wurde geoeffnet."
            return False, f"{entry.name} konnte nicht gestartet werden."
    # 2) Teilstring
    partial = find_desktop_entries(lowered)
    if partial:
        if launch_desktop_entry(partial[0]):
            return True, f"{partial[0].name} wurde geoeffnet."
    # 3) Ahnlichkeit (Tippfehler wie 'Watsapp' -> 'WhatsApp')
    names = [entry.name for entry in entries]
    close = difflib.get_close_matches(query, names, n=1, cutoff=0.72)
    if close:
        for entry in entries:
            if entry.name == close[0]:
                if launch_desktop_entry(entry):
                    return True, f"{entry.name} wurde geoeffnet."
                break
    return False, (
        f"Programm '{query}' wurde nicht gefunden. Ist es installiert? "
        "Nenne den vollen Namen oder den Pfad."
    )


def system_settings_command() -> Optional[List[str]]:
    """Befehl zum Oeffnen der Systemeinstellungen der Desktop-Umgebung."""
    for tool, args in (
        ("systemsettings", []),
        ("systemsettings5", []),
        ("gnome-control-center", []),
        ("xfce4-settings-manager", []),
        ("cinnamon-settings", []),
    ):
        exe = shutil.which(tool)
        if exe:
            return [exe, *args]
    return None


def find_executable(name: str) -> Optional[str]:
    """Programm im PATH suchen (mit und ohne .exe)."""
    lowered = str(name or "").strip().lower()
    if not lowered:
        return None
    found = shutil.which(lowered) or shutil.which(f"{lowered}.exe")
    return found or None


def start_detached(command: List[str]) -> None:
    """Startet einen Befehl abgekoppelt (fuer Werkzeuge/Programme mit Argumenten)."""
    popen(command)


# ---------------------------------------------------------------------------
# Fenster-Verwaltung
# ---------------------------------------------------------------------------
# Unter KDE/Wayland gibt es keine X11-Fensterliste. Fenster-Aktionen laufen
# deshalb ueber ein KWin-Skript (kein Zusatzpaket noetig); auf X11 zusaetzlich
# ueber xdotool/wmctrl.
_KDOTOOL = "kdotool"

_KWIN_IFACE = "com.jarvis.KWinProbe"

# Kurzlebiger D-Bus-Dienst, ueber den KWin das Ergebnis eines Skripts meldet.
# KWin fuehrt Skripte in seinem eigenen Prozess aus; ohne Rueckmeldung weiss
# Jarvis nicht, ob ein Fenster wirklich gefunden und aktiviert wurde.
_KWIN_HELPER_CODE = r'''
import os
import sys

import dbus
import dbus.service
import dbus.mainloop.glib
from gi.repository import GLib

bus_name, out_dir = sys.argv[1], sys.argv[2]

dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SessionBus()
name = dbus.service.BusName(bus_name, bus)
loop = GLib.MainLoop()


class _JarvisProbe(dbus.service.Object):
    @dbus.service.method("com.jarvis.KWinProbe", in_signature="s", out_signature="")
    def Report(self, data):
        tmp = os.path.join(out_dir, "report.tmp")
        dst = os.path.join(out_dir, "report")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(str(data))
        os.replace(tmp, dst)
        GLib.idle_add(loop.quit)
        return ""


_JarvisProbe(bus, "/probe")
with open(os.path.join(out_dir, "ready"), "w", encoding="utf-8") as fh:
    fh.write("1")
GLib.timeout_add(4000, loop.quit)
loop.run()
'''

_KWIN_PREAMBLE = """
var _jarvisReport = function(message) {
    callDBus(__SERVICE__, "/probe", __IFACE__, "Report", String(message));
};
function _jarvisWindows() {
    if (typeof workspace.windowList === "function") { return workspace.windowList(); }
    if (typeof workspace.clientList === "function") { return workspace.clientList(); }
    return [];
}
function _jarvisCaption(window) {
    try { return String(window.caption || ""); } catch (err) { return ""; }
}
function _jarvisClean(value) {
    try { return String(value || "").replace(/[\\t\\r\\n]+/g, " "); } catch (err) { return ""; }
}
function _jarvisNorm(value) {
    try {
        return String(value || "").toLowerCase().replace(/[\\s\\-_.:\\/\\\\]+/g, " ").trim();
    } catch (err) { return ""; }
}
function _jarvisScore(window, needle) {
    if (!needle) { return 0; }
    var fields = [_jarvisNorm(window.caption), _jarvisNorm(window.resourceClass), _jarvisNorm(window.resourceName)];
    var best = 0;
    for (var i = 0; i < fields.length; i++) {
        var field = fields[i];
        if (!field) { continue; }
        if (field === needle) { return 100; }
        if (field.indexOf(needle) !== -1) {
            best = Math.max(best, 60 + (needle.length / Math.max(field.length, 1)));
        } else if (field.length >= 3 && needle.indexOf(field) !== -1) {
            best = Math.max(best, 40 + (field.length / Math.max(needle.length, 1)));
        }
    }
    return best;
}
function _jarvisFindWindow(fragment) {
    var needle = _jarvisNorm(fragment);
    if (!needle) { return null; }
    var windows = _jarvisWindows();
    var best = null;
    var bestScore = 0;
    var bestStack = -1;
    for (var i = 0; i < windows.length; i++) {
        var win = windows[i];
        try { if (win.normalWindow === false) { continue; } } catch (err) {}
        var score = _jarvisScore(win, needle);
        if (score <= 0) { continue; }
        var stack = 0;
        try { stack = Number(win.stackingOrder || 0); } catch (err2) {}
        if (score > bestScore || (score === bestScore && stack >= bestStack)) {
            best = win;
            bestScore = score;
            bestStack = stack;
        }
    }
    if (!best) { return null; }
    return { win: best, score: bestScore, needle: needle };
}
"""

# Fuer run_kwin_script (Alt-Aufrufer): match_js prueft `caption`/`window`.
_KWIN_SCRIPT = """
var _jarvisMatched = [];
var _jarvisList = _jarvisWindows();
for (var _ji = 0; _ji < _jarvisList.length; _ji++) {
    var window = _jarvisList[_ji];
    try { if (window.normalWindow === false) { continue; } } catch (err) {}
    var caption = _jarvisCaption(window).toLowerCase();
    if (!caption) { continue; }
    if (__MATCH__) { _jarvisMatched.push(window); }
}
if (!_jarvisMatched.length) { _jarvisReport("NOT_FOUND"); return; }
var target = _jarvisMatched[0];
__BODY__
_jarvisReport("OK");
"""


def _kwin_dbus_available() -> bool:
    return IS_LINUX and IS_KDE and (have("gdbus") or have("qdbus6") or have("qdbus"))


def _dbus_call(service: str, path: str, iface_method: str, *args: str,
               timeout: float = 8.0) -> Optional[str]:
    """Ruft eine D-Bus-Methode per gdbus/qdbus auf; None bei Fehlern."""
    if have("gdbus"):
        command = ["gdbus", "call", "--session", "--dest", service,
                   "--object-path", path, "--method", iface_method, *args]
        output = run_text(command, timeout=timeout)
        return output or None
    for tool in ("qdbus6", "qdbus"):
        if have(tool):
            output = run_text([tool, service, path, iface_method, *args], timeout=timeout)
            return output or None
    return None


def _kwin_build_script(service: str, body_js: str) -> str:
    preamble = (_KWIN_PREAMBLE
                .replace("__SERVICE__", _js_quote(service))
                .replace("__IFACE__", _js_quote(_KWIN_IFACE)))
    return (preamble
            + "\n(function() {\n    try {\n"
            + body_js
            + "\n    } catch (err) {\n"
            + "        _jarvisReport(\"ERROR:\" + String(err));\n"
            + "    }\n})();\n")


_KWIN_LOCK = threading.Lock()


def _kwin_eval(body_js: str, timeout: float = 1.8) -> Optional[str]:
    """Fuehrt JS in KWin aus und liefert die Report-Nachricht zurueck.

    KWin-Skripte laufen in KWin selbst; das Ergebnis kommt ueber einen
    kurzlebigen D-Bus-Dienst zurueck. So wissen wir sicher, ob ein Fenster
    gefunden/aktiviert wurde, statt Erfolg nur zu behaupten.
    ``None`` = KWin nicht erreichbar oder kein Report (Aktion ungeprueft).

    Die Aufrufe laufen nacheinander (ein Lock) und das Skript wird am Ende
    geprueft entladen. Frueher konnten sich parallele Aufrufe ueberholen und
    ein Skript in KWin zurueckbleiben - das konnte den Fokus dauerhaft
    blockieren, bis zur Neuanmeldung.
    """
    with _KWIN_LOCK:
        return _kwin_eval_locked(body_js, timeout=timeout)


def _kwin_eval_locked(body_js: str, timeout: float = 1.8) -> Optional[str]:
    if not _kwin_dbus_available():
        return None
    temp_dir = tempfile.mkdtemp(prefix="jarvis_kwin_")
    script_path = os.path.join(temp_dir, "script.js")
    report_path = os.path.join(temp_dir, "report")
    ready_path = os.path.join(temp_dir, "ready")
    token = f"{os.getpid()}_{time.time_ns()}"
    service = f"com.jarvis.KWinProbe.p{token}"
    plugin_name = f"jarvis_kwin_{token}"
    helper = None
    try:
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write(_kwin_build_script(service, body_js))
        helper = subprocess.Popen(  # noqa: S603
            [sys.executable, "-u", "-c", _KWIN_HELPER_CODE, service, temp_dir],
            stdout=DEVNULL, stderr=DEVNULL, stdin=DEVNULL, close_fds=True,
            env=os.environ.copy(),
        )
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if os.path.exists(ready_path):
                break
            if helper.poll() is not None:
                log.debug("KWin-Hilfsdienst nicht verfuegbar (dbus/gi fehlt?)")
                return None
            time.sleep(0.02)
        if not os.path.exists(ready_path):
            log.debug("KWin-Hilfsdienst nicht rechtzeitig bereit")
            return None
        loaded = _dbus_call("org.kde.KWin", "/Scripting",
                            "org.kde.kwin.Scripting.loadScript",
                            script_path, plugin_name, timeout=4.0)
        if loaded is None or loaded == "()":
            return None
        _dbus_call("org.kde.KWin", "/Scripting",
                   "org.kde.kwin.Scripting.start", timeout=4.0)
        deadline = time.monotonic() + max(0.2, float(timeout))
        while time.monotonic() < deadline:
            if os.path.exists(report_path):
                try:
                    with open(report_path, "r", encoding="utf-8", errors="replace") as fh:
                        return fh.read().strip()
                except OSError:
                    return None
            if helper.poll() is not None:
                if os.path.exists(report_path):
                    continue
                return None
            time.sleep(0.02)
        log.debug("KWin-Skript lieferte kein Ergebnis: %s", plugin_name)
        return None
    except OSError as exc:
        log.debug("KWin-Skript fehlgeschlagen: %s", exc)
        return None
    finally:
        if helper is not None:
            try:
                helper.terminate()
                helper.wait(timeout=0.5)
            except Exception:
                try:
                    helper.kill()
                except Exception:
                    pass
        try:
            # Entladen und pruefen: bleibt ein Skript geladen, wiederholen.
            for _attempt in range(4):
                _dbus_call("org.kde.KWin", "/Scripting",
                           "org.kde.kwin.Scripting.unloadScript", plugin_name,
                           timeout=2.0)
                check = _dbus_call("org.kde.KWin", "/Scripting",
                                   "org.kde.kwin.Scripting.isScriptLoaded",
                                   plugin_name, timeout=2.0)
                if check is None or "true" not in check.lower():
                    break
                time.sleep(0.05)
            else:
                log.warning("KWin-Skript %s liess sich nicht entladen", plugin_name)
        except Exception:
            pass
        shutil.rmtree(temp_dir, ignore_errors=True)


def run_kwin_script(match_js: str, body_js: str) -> bool:
    """Fuehrt ein KWin-Skript aus (Wayland-taugliche Fenstersteuerung).

    ``match_js`` ist ein JavaScript-Ausdruck, der ein Fenster-Objekt ``window``
    prueft (z.B. ``caption.indexOf("spotify") !== -1``), ``body_js`` der
    auszufuehrende Code fuer das erste passende Fenster.
    """
    if not _kwin_dbus_available():
        return False
    script = (_KWIN_SCRIPT.replace("__MATCH__", str(match_js))
              .replace("__BODY__", str(body_js)))
    report = _kwin_eval(script)
    return bool(report and report.startswith("OK"))


def _js_quote(text: str) -> str:
    return json.dumps(str(text or ""))


def _js_fragment_expression(fragment: str) -> str:
    return f"caption.indexOf({_js_quote(str(fragment or '').lower())}) !== -1"


def _xdotool() -> Optional[str]:
    return shutil.which("xdotool")


def _wmctrl() -> Optional[str]:
    return shutil.which("wmctrl")


def _window_norm(value: object) -> str:
    return re.sub(r"[\s\-_.:/\\]+", " ", str(value or "").lower()).strip()


def _window_match_score(window: Dict[str, object], fragment: str) -> float:
    """Bewertet, wie gut ein KWin-Fenster zu ``fragment`` passt."""
    needle = _window_norm(fragment)
    if not needle:
        return 0.0
    best = 0.0
    for key in ("caption", "resource_class", "resource_name"):
        field = _window_norm(window.get(key) or "")
        if not field:
            continue
        if field == needle:
            return 100.0
        if needle in field:
            best = max(best, 60.0 + len(needle) / max(len(field), 1))
        elif len(field) >= 3 and field in needle:
            best = max(best, 40.0 + len(field) / max(len(needle), 1))
    return best


def _first_int(value: object) -> int:
    try:
        return int(str(value).strip() or 0)
    except (TypeError, ValueError):
        return 0


def _kwin_probe_windows(timeout: float = 1.8) -> Optional[Dict[str, object]]:
    """Fragt KWin nach allen normalen Fenstern und dem aktiven Fenster."""
    body = """
var active = workspace.activeWindow;
var lines = [];
if (active) {
    lines.push(["ACTIVE",
        _jarvisClean(active.caption),
        _jarvisClean(active.resourceClass),
        _jarvisClean(active.resourceName),
        String(active.pid || 0),
        _jarvisClean(active.internalId)].join("\\t"));
}
var windows = _jarvisWindows();
for (var i = 0; i < windows.length; i++) {
    var w = windows[i];
    try { if (w.normalWindow === false) { continue; } } catch (err) {}
    lines.push(["WIN",
        _jarvisClean(w.caption),
        _jarvisClean(w.resourceClass),
        _jarvisClean(w.resourceName),
        String(w.pid || 0),
        _jarvisClean(w.internalId),
        w.active ? "1" : "0",
        w.minimized ? "1" : "0",
        _jarvisClean(w.output ? w.output.name : "")].join("\\t"));
}
_jarvisReport(lines.join("\\n"));
"""
    report = _kwin_eval(body, timeout=timeout)
    if report is None or report.startswith("ERROR:"):
        return None
    active_info: Optional[Dict[str, object]] = None
    windows: List[Dict[str, object]] = []
    for line in report.splitlines():
        parts = line.split("\t")
        if not parts:
            continue
        if parts[0] == "ACTIVE" and len(parts) >= 6:
            active_info = {
                "caption": parts[1], "resource_class": parts[2],
                "resource_name": parts[3], "pid": _first_int(parts[4]),
                "internal_id": parts[5],
            }
        elif parts[0] == "WIN" and len(parts) >= 9:
            windows.append({
                "caption": parts[1], "resource_class": parts[2],
                "resource_name": parts[3], "pid": _first_int(parts[4]),
                "internal_id": parts[5], "active": parts[6] == "1",
                "minimized": parts[7] == "1", "output": parts[8],
            })
    return {"active": active_info, "windows": windows}


def window_geometry(title: str) -> Optional[Dict[str, int]]:
    """Bildschirmposition und Groesse eines Fensters (KDE/KWin)."""
    fragment = str(title or "").strip()
    if not fragment or not _kwin_dbus_available():
        return None
    body = (
        "var found = _jarvisFindWindow(" + _js_quote(fragment) + ");\n"
        "if (!found) { _jarvisReport(\"\"); return; }\n"
        "var g = found.win.frameGeometry;\n"
        "_jarvisReport([Math.round(g.x), Math.round(g.y), "
        "Math.round(g.width), Math.round(g.height)].join(','));\n"
    )
    report = _kwin_eval(body, timeout=2.0)
    if not report or report.startswith("ERROR:"):
        return None
    parts = report.split(",")
    if len(parts) != 4:
        return None
    try:
        x, y, width, height = (int(float(v)) for v in parts)
    except ValueError:
        return None
    if width <= 0 or height <= 0:
        return None
    return {"x": x, "y": y, "width": width, "height": height}


def mpris_player_info(fragment: str = "") -> Optional[Dict[str, str]]:
    """Status, Titel und Interpret eines MPRIS-Players (Name enthaelt fragment)."""
    needle = str(fragment or "").strip().lower()
    for player in _mpris_players():
        if needle and needle not in player.lower():
            continue
        status = _mpris_playback_status(player)
        metadata = _dbus_call(
            player, _MPRIS_PATH, "org.freedesktop.DBus.Properties.Get",
            _MPRIS_IFACE, "Metadata", timeout=2.5,
        ) or ""
        title_match = re.search(r"'xesam:title':\s*<\s*'([^']*)'", metadata)
        artist_match = re.search(r"'xesam:artist':\s*<\s*\[\s*'([^']*)'", metadata)
        return {
            "player": player,
            "status": status,
            "title": title_match.group(1) if title_match else "",
            "artist": artist_match.group(1) if artist_match else "",
        }
    return None


def _kwin_find_and_do(fragment: str, action_js: str) -> Optional[str]:
    """Fuehrt ``action_js`` mit ``target`` (erstes passendes KWin-Fenster) aus."""
    body = (
        "var found = _jarvisFindWindow(" + _js_quote(fragment) + ");\n"
        "if (!found) { _jarvisReport(\"NOT_FOUND\"); return; }\n"
        "var target = found.win;\n"
        + action_js + "\n"
        "_jarvisReport(\"OK\\t\" + _jarvisClean(target.caption) + \"\\t\" + "
        "_jarvisClean(target.resourceClass));\n"
    )
    return _kwin_eval(body)


def _kwin_window_exists(fragment: str) -> Optional[bool]:
    """True/False, ob ein passendes KWin-Fenster noch existiert; None = unklar."""
    report = _kwin_eval(
        "var found = _jarvisFindWindow(" + _js_quote(fragment) + ");\n"
        "if (!found) { _jarvisReport(\"NOT_FOUND\"); } else { _jarvisReport(\"FOUND\"); }\n",
        timeout=2.0,
    )
    if report == "NOT_FOUND":
        return False
    if report and report.startswith("FOUND"):
        return True
    return None


def _kwin_window_flags(fragment: str) -> Optional[Dict[str, bool]]:
    """Liest fullScreen/minimized/maximized eines KWin-Fensters."""
    report = _kwin_eval(
        "var found = _jarvisFindWindow(" + _js_quote(fragment) + ");\n"
        "if (!found) { _jarvisReport(\"NOT_FOUND\"); return; }\n"
        "var w = found.win;\n"
        "_jarvisReport([\"OK\", w.fullScreen ? \"1\" : \"0\", "
        "w.minimized ? \"1\" : \"0\", "
        "(String(w.maximizeMode) === \"3\") ? \"1\" : \"0\"].join(\"\\t\"));\n",
        timeout=2.0,
    )
    if not report or not report.startswith("OK"):
        return None
    parts = report.split("\t")
    if len(parts) < 4:
        return None
    return {
        "fullscreen": parts[1] == "1",
        "minimized": parts[2] == "1",
        "maximized": parts[3] == "1",
    }


def _verify_window_flags(fragment: str, expect: Dict[str, bool]) -> bool:
    """Wartet kurz und prueft, ob KWin den erwarteten Zustand wirklich hat."""
    for _ in range(4):
        time.sleep(0.12)
        flags = _kwin_window_flags(fragment)
        if flags is not None and all(flags.get(k) == v for k, v in expect.items()):
            return True
    return False


def list_windows() -> List[str]:
    """Titel aller sichtbaren Fenster (Linux: KWin/xdotool/kdotool/wmctrl)."""
    if IS_WINDOWS:
        try:
            import pygetwindow as gw

            return [str(w.title).strip() for w in gw.getAllWindows() if w.title]
        except Exception:
            return []
    if _kwin_dbus_available():
        probe = _kwin_probe_windows()
        if probe is not None:
            return [str(w.get("caption") or "").strip()
                    for w in probe.get("windows", [])
                    if str(w.get("caption") or "").strip()]
    titles: List[str] = []
    xdotool = _xdotool()
    if xdotool:
        output = run_text([xdotool, "search", "--onlyvisible", "--name", "",
                           "getwindowname", "%@"], timeout=6)
        if output:
            titles = [line.strip() for line in output.splitlines() if line.strip()]
    if not titles:
        wmctrl = _wmctrl()
        if wmctrl:
            output = run_text([wmctrl, "-l"], timeout=6)
            for line in output.splitlines():
                parts = line.split(None, 3)
                if len(parts) == 4 and parts[3].strip():
                    titles.append(parts[3].strip())
    return titles


def window_list_available() -> bool:
    """Koennen Fenstertitel gelesen werden (fuer die Existenzpruefung)?"""
    if IS_WINDOWS:
        return True
    if _kwin_dbus_available():
        return True
    return bool(_xdotool() or _wmctrl() or have(_KDOTOOL))


def windows_available() -> Tuple[bool, str]:
    """Kann Jarvis auf diesem System Fenster steuern?"""
    if IS_WINDOWS:
        return True, ""
    if _kwin_dbus_available():
        return True, ""
    if _xdotool() or _wmctrl() or have(_KDOTOOL):
        return True, ""
    return False, install_hint(
        {"fedora": "xdotool", "arch": "xdotool", "debian": "xdotool"},
        "Fenstersteuerung braucht ein Hilfsprogramm (oder KDE Plasma mit KWin).",
    )


def _window_exists(fragment: str) -> Optional[bool]:
    """Existiert ein Fenster mit diesem Titelfragment?

    Unter KDE fragt das KWin selbst (wmctrl sieht unter Wayland nur
    XWayland-Fenster und wuerde native Wayland-Fenster faelschlich als
    fehlend melden). ``None`` = nicht pruefbar.
    """
    if _kwin_dbus_available():
        probe = _kwin_probe_windows()
        if probe is None:
            return None
        return any(_window_match_score(w, fragment) > 0
                   for w in probe.get("windows", []))
    if not window_list_available():
        return None
    if IS_WAYLAND and not have(_KDOTOOL) and not _xdotool():
        return None
    titles = list_windows()
    if not titles:
        return None if IS_WAYLAND else False
    needle = str(fragment or "").lower()
    return any(needle in title.lower() for title in titles)


def _kwin_unverified(fragment: str, success: str) -> str:
    """Meldung fuer eine KWin-Aktion, deren Wirkung nicht pruefbar war."""
    return (f"{success} Ob das Fenster wirklich existiert, laesst sich in dieser "
            f"Wayland-Sitzung ohne kdotool/xdotool nicht pruefen ({fragment}).")


def active_window_title() -> str:
    """Titel des aktiven Fensters ('' wenn nicht ermittelbar)."""
    if IS_WINDOWS:
        try:
            import pygetwindow as gw

            window = gw.getActiveWindow()
            return str(window.title) if window and window.title else ""
        except Exception:
            return ""
    if _kwin_dbus_available():
        probe = _kwin_probe_windows()
        if probe is not None:
            active = probe.get("active") or {}
            return str(active.get("caption") or "")
    xdotool = _xdotool()
    if xdotool:
        return run_text([xdotool, "getactivewindow", "getwindowname"], timeout=5)
    if have(_KDOTOOL):
        return run_text([_KDOTOOL, "getactivewindow", "getwindowname"], timeout=5)
    return ""


def active_window_pid() -> int:
    """PID des aktiven Fensters (0 wenn nicht ermittelbar)."""
    if IS_WINDOWS:
        try:
            import win32gui
            import win32process

            hwnd = win32gui.GetForegroundWindow()
            _tid, pid = win32process.GetWindowThreadProcessId(hwnd)
            return int(pid or 0)
        except Exception:
            return 0
    if _kwin_dbus_available():
        probe = _kwin_probe_windows()
        if probe is not None:
            active = probe.get("active") or {}
            return _first_int(active.get("pid"))
    xdotool = _xdotool()
    if xdotool:
        output = run_text([xdotool, "getactivewindow", "getwindowpid"], timeout=5)
        try:
            return int(output.strip() or 0)
        except ValueError:
            return 0
    return 0


def _same_kwin_window(target: Dict[str, object],
                      active: Optional[Dict[str, object]]) -> bool:
    if not active:
        return False
    tid = str(target.get("internal_id") or "").strip().strip("{}")
    aid = str(active.get("internal_id") or "").strip().strip("{}")
    if tid and aid:
        return tid == aid
    return (str(target.get("caption") or "") == str(active.get("caption") or "")
            and str(target.get("resource_class") or "").strip().lower()
            == str(active.get("resource_class") or "").strip().lower())


def focus_window(title: str) -> Tuple[bool, str]:
    """Holt ein Fenster anhand eines Titelteils nach vorn."""
    fragment = str(title or "").strip()
    if not fragment:
        return False, "Kein Fenstertitel angegeben."
    if IS_WINDOWS:
        try:
            import pygetwindow as gw

            lowered = fragment.lower()
            for window in gw.getAllWindows():
                if window.title and lowered in window.title.lower():
                    window.activate()
                    return True, f"'{window.title}' wurde in den Vordergrund geholt."
        except Exception as exc:
            return False, f"Fenster konnte nicht aktiviert werden: {exc}"
        return False, f"Kein sichtbares Fenster mit '{fragment}' gefunden."

    if _kwin_dbus_available():
        body = (
            "var found = _jarvisFindWindow(" + _js_quote(fragment) + ");\n"
            "if (!found) { _jarvisReport(\"NOT_FOUND\"); return; }\n"
            "var target = found.win;\n"
            "try { target.minimized = false; } catch (e1) {}\n"
            "try { if (workspace.showingDesktop) { workspace.showingDesktop = false; } } catch (e0) {}\n"
            "try {\n"
            "    if (target.desktops && target.desktops.length && workspace.currentDesktop &&\n"
            "        String(target.desktops[0].id) !== String(workspace.currentDesktop.id)) {\n"
            "        workspace.currentDesktop = target.desktops[0];\n"
            "    }\n"
            "} catch (e2) {}\n"
            "try { if (typeof target.activate === 'function') { target.activate(); } } catch (e3) {}\n"
            "workspace.activeWindow = target;\n"
            "_jarvisReport([\"OK\", String(found.score), _jarvisClean(target.caption),\n"
            "    _jarvisClean(target.resourceClass), _jarvisClean(target.internalId)].join(\"\\t\"));\n"
        )
        report = _kwin_eval(body)
        if report is not None:
            if report == "NOT_FOUND":
                return False, f"Kein Fenster mit '{fragment}' gefunden."
            if report.startswith("ERROR:"):
                return False, ("Fenster konnte nicht aktiviert werden: "
                               + report[6:].strip())
            if report.startswith("OK"):
                parts = report.split("\t")
                target = {
                    "caption": parts[2] if len(parts) > 2 else "",
                    "resource_class": parts[3] if len(parts) > 3 else "",
                    "internal_id": parts[4] if len(parts) > 4 else "",
                }
                active_info: Optional[Dict[str, object]] = None
                for attempt in range(2):
                    probe = _kwin_probe_windows(timeout=1.2)
                    if probe is not None:
                        active_info = probe.get("active")
                        if _same_kwin_window(target, active_info):
                            label = target.get("caption") or fragment
                            return True, f"'{label}' wurde in den Vordergrund geholt."
                    if attempt == 0:
                        time.sleep(0.2)
                if active_info is None:
                    return False, ("Fenster wurde angesprochen, aber die Aktivierung "
                                   "konnte nicht geprueft werden.")
                active_label = str(active_info.get("caption")
                                   or active_info.get("resource_class") or "?")
                return False, (f"Fenster '{fragment}' wurde gefunden, aber nicht in den "
                               f"Vordergrund geholt (aktiv: '{active_label}').")
            return False, f"Fenster konnte nicht aktiviert werden: {report}"
        if IS_WAYLAND:
            return False, ("Fenster konnte nicht in den Vordergrund geholt werden "
                           "(KWin antwortet nicht).")

    exists = _window_exists(fragment)
    if exists is False:
        return False, f"Kein Fenster mit '{fragment}' gefunden."
    xdotool = _xdotool()
    if xdotool:
        window_id = run_text([xdotool, "search", "--name", fragment], timeout=5)
        first = (window_id.splitlines() or [""])[0].strip()
        if first:
            run_text([xdotool, "windowactivate", "--sync", first], timeout=5)
            return True, f"'{fragment}' wurde in den Vordergrund geholt."
    wmctrl = _wmctrl()
    if wmctrl:
        result = run([wmctrl, "-a", fragment], timeout=6)
        if result.returncode == 0:
            return True, f"'{fragment}' wurde in den Vordergrund geholt."
    ok, hint = windows_available()
    return False, f"Kein Fenster mit '{fragment}' gefunden. {hint}".strip()


def active_window_info() -> Optional[Dict[str, object]]:
    """Aktuelles aktives Fenster fuer eine spaetere Fokus-Wiederherstellung."""
    probe = _kwin_probe_windows()
    if not probe:
        return None
    active = probe.get("active") or {}
    caption = str(active.get("caption") or "").strip()
    # Das eigene Widget nie als "vorheriges Fenster" merken.
    if not active or caption.lower() == "jarvis status":
        return None
    return dict(active)


def restore_window(info: Optional[Dict[str, object]]) -> Tuple[bool, str]:
    """Holt ein gemerktes Fenster zurueck (z. B. nach dem Widget-Anzeigen).

    KWin fokussiert ein neu angezeigtes Wayland-Fenster, auch wenn GTK
    ``accept_focus(false)`` gesetzt hat. Deshalb wird der vorherige Fokus
    gezielt per KWin-Skript wiederhergestellt.
    """
    if not info:
        return False, "Kein gemerktes Fenster."
    caption = str(info.get("caption") or "").strip()
    internal_id = str(info.get("internal_id") or "").strip()
    if _kwin_dbus_available():
        body = (
            "var target = null;\n"
            "var wantId = " + _js_quote(internal_id) + ";\n"
            "var wantCap = " + _js_quote(caption) + ";\n"
            "var list = _jarvisWindows();\n"
            "for (var i = 0; i < list.length; i++) {\n"
            "    var w = list[i];\n"
            "    if (wantId && _jarvisClean(w.internalId) === wantId) { target = w; break; }\n"
            "}\n"
            "if (!target && wantCap) {\n"
            "    var needle = _jarvisNorm(wantCap);\n"
            "    for (var j = 0; j < list.length; j++) {\n"
            "        var w2 = list[j];\n"
            "        if (_jarvisNorm(_jarvisCaption(w2)) === needle) { target = w2; break; }\n"
            "    }\n"
            "}\n"
            "if (!target) { _jarvisReport(\"NOT_FOUND\"); return; }\n"
            "try { target.minimized = false; } catch (e1) {}\n"
            "try { if (workspace.showingDesktop) { workspace.showingDesktop = false; } } catch (e0) {}\n"
            "try { if (typeof target.activate === 'function') { target.activate(); } } catch (e3) {}\n"
            "workspace.activeWindow = target;\n"
            "_jarvisReport(\"OK\\t\" + _jarvisClean(target.caption));\n"
        )
        report = _kwin_eval(body)
        if report is not None and report.startswith("OK"):
            target = {
                "caption": caption,
                "resource_class": str(info.get("resource_class") or ""),
                "internal_id": internal_id,
            }
            for _ in range(2):
                probe = _kwin_probe_windows(timeout=1.2)
                if probe is not None and _same_kwin_window(
                        target, probe.get("active")):
                    return True, f"'{caption or 'Fenster'}' hat den Fokus zurueck."
                time.sleep(0.1)
        if report is not None and report != "NOT_FOUND":
            return False, ("Fokus konnte nicht wiederhergestellt werden: "
                           + report)
    if caption:
        return focus_window(caption)
    return False, "Fenster nicht mehr gefunden."


def close_window(title: str) -> Tuple[bool, str]:
    """Schliesst ein Fenster (WM_CLOSE, Apps fragen selbst nach dem Speichern)."""
    fragment = str(title or "").strip()
    if not fragment:
        return False, "Kein Fenstertitel angegeben."
    if IS_WINDOWS:
        try:
            import win32con
            import win32gui

            matches = []
            def _enum(hwnd, _arg):
                if win32gui.IsWindowVisible(hwnd):
                    caption = win32gui.GetWindowText(hwnd) or ""
                    if caption and fragment.lower() in caption.lower():
                        matches.append((hwnd, caption))
            win32gui.EnumWindows(_enum, None)
            if matches:
                hwnd, caption = matches[0]
                win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                return True, f"'{caption}' wird geschlossen."
            return False, f"Kein sichtbares Fenster mit '{fragment}' gefunden."
        except Exception as exc:
            return False, f"Fenster konnte nicht geschlossen werden: {exc}"

    if _kwin_dbus_available():
        report = _kwin_find_and_do(fragment, "target.closeWindow();")
        if report is not None:
            if report == "NOT_FOUND":
                return False, f"Kein Fenster mit '{fragment}' gefunden."
            if report.startswith("ERROR:"):
                return False, ("Fenster konnte nicht geschlossen werden: "
                               + report[6:].strip())
            if report.startswith("OK"):
                parts = report.split("\t")
                label = parts[1] if len(parts) > 1 and parts[1] else fragment
                # Pruefen, ob das Fenster wirklich verschwindet (Dolphin/Browser
                # blieben sonst offen, obwohl "OK" gemeldet wurde).
                gone = False
                for _ in range(6):
                    time.sleep(0.15)
                    state = _kwin_window_exists(label)
                    if state is False:
                        gone = True
                        break
                    if state is None:
                        break
                if gone:
                    return True, f"'{label}' wurde geschlossen."
                return False, (f"Schliessen an '{label}' gesendet, aber das Fenster "
                               "ist weiterhin offen (nicht bestaetigt).")
            return False, f"Fenster konnte nicht geschlossen werden: {report}"
        if IS_WAYLAND:
            return False, ("Fenster konnte nicht geschlossen werden "
                           "(KWin antwortet nicht).")
    exists = _window_exists(fragment)
    if exists is False:
        return False, f"Kein Fenster mit '{fragment}' gefunden."
    xdotool = _xdotool()
    if xdotool:
        window_id = run_text([xdotool, "search", "--name", fragment], timeout=5)
        first = (window_id.splitlines() or [""])[0].strip()
        if first:
            run_text([xdotool, "windowclose", first], timeout=5)
            return True, f"'{fragment}' wird geschlossen."
    wmctrl = _wmctrl()
    if wmctrl:
        result = run([wmctrl, "-c", fragment], timeout=6)
        if result.returncode == 0:
            return True, f"'{fragment}' wird geschlossen."
    return False, f"Kein Fenster mit '{fragment}' gefunden."


def set_window_state(title: str, state: str) -> Tuple[bool, str]:
    """Setzt einen Fensterzustand: maximized, minimized, normal, fullscreen, ontop, notontop."""
    fragment = str(title or "").strip()
    labels = {
        # KWin 6.7: Q_INVOKABLE setMaximize(bool vertikal, bool horizontal).
        # Ein setMaximized() gibt es dort nicht (TypeError).
        "maximized": ("wurde maximiert",
                      "    target.fullScreen = false;\n    target.minimized = false;\n    target.setMaximize(true, true);"),
        "minimized": ("wurde minimiert", "    target.minimized = true;"),
        "normal": ("wurde wiederhergestellt",
                   "    target.minimized = false;\n    target.setMaximize(false, false);\n    target.fullScreen = false;"),
        "fullscreen": ("Vollbild umgeschaltet", "    target.fullScreen = !target.fullScreen;"),
        "fullscreen_on": ("ist jetzt im Vollbild", "    target.fullScreen = true;"),
        "fullscreen_off": ("ist nicht mehr im Vollbild", "    target.fullScreen = false;"),
        "ontop": ("ist jetzt immer im Vordergrund", "    target.keepAbove = true;"),
        "notontop": ("ist nicht mehr immer im Vordergrund", "    target.keepAbove = false;"),
    }
    if state not in labels:
        return False, f"Unbekannter Fensterzustand '{state}'."
    label, body = labels[state]
    if not fragment:
        return False, "Kein Fenstertitel angegeben."
    if IS_WINDOWS:
        return False, "Fensterzustand wird unter Windows ueber win32gui gesetzt."
    if _kwin_dbus_available():
        report = _kwin_find_and_do(fragment, body)
        if report is not None:
            if report == "NOT_FOUND":
                return False, f"Kein Fenster mit '{fragment}' gefunden."
            if report.startswith("ERROR:"):
                return False, ("Fenster konnte nicht geaendert werden: "
                               + report[6:].strip())
            if report.startswith("OK"):
                parts = report.split("\t")
                cap = parts[1] if len(parts) > 1 and parts[1] else fragment
                expect = {
                    "maximized": {"maximized": True, "fullscreen": False,
                                  "minimized": False},
                    "minimized": {"minimized": True},
                    "normal": {"minimized": False, "maximized": False,
                               "fullscreen": False},
                    "fullscreen_on": {"fullscreen": True},
                    "fullscreen_off": {"fullscreen": False},
                }.get(state)
                if expect and not _verify_window_flags(cap, expect):
                    return False, (f"Fensterzustand '{state}' fuer '{cap}' wurde "
                                   "gesendet, ist aber nicht bestaetigt (KWin meldet "
                                   "einen anderen Zustand).")
                return True, f"'{cap}' {label}."
            return False, f"Fenster '{fragment}' konnte nicht geaendert werden: {report}"
        if IS_WAYLAND:
            return False, ("Fenster konnte nicht geaendert werden "
                           "(KWin antwortet nicht).")
    exists = _window_exists(fragment)
    if exists is False:
        return False, f"Kein Fenster mit '{fragment}' gefunden."
    xdotool = _xdotool()
    if xdotool:
        window_id = run_text([xdotool, "search", "--name", fragment], timeout=5)
        first = (window_id.splitlines() or [""])[0].strip()
        if first:
            mapping = {
                "maximized": ["windowsize", first, "100%", "100%"],
                "minimized": ["windowminimize", first],
                "normal": ["windowmap", first],
                "fullscreen": ["key", "--window", first, "F11"],
                "ontop": ["windowraise", first],
                "notontop": ["windowraise", first],
            }
            run_text([xdotool, *mapping[state]], timeout=6)
            return True, f"'{fragment}' {label}."
    wmctrl = _wmctrl()
    if wmctrl:
        flag = {
            "maximized": "add,maximized_vert,maximized_horz",
            "minimized": "add,hidden",
            "normal": "remove,hidden,maximized_vert,maximized_horz",
            "fullscreen": "toggle,fullscreen",
            "ontop": "add,above",
            "notontop": "remove,above",
        }[state]
        result = run([wmctrl, "-r", fragment, "-b", flag], timeout=6)
        if result.returncode == 0:
            return True, f"'{fragment}' {label}."
    ok, hint = windows_available()
    return False, f"Fenster '{fragment}' konnte nicht geaendert werden. {hint}".strip()


def move_window(title: str, x: int, y: int) -> Tuple[bool, str]:
    """Verschiebt ein Fenster an eine absolute Position (KWin oder xdotool/wmctrl)."""
    fragment = str(title or "").strip()
    if not fragment:
        return False, "Kein Fenstertitel angegeben."
    try:
        xi, yi = int(round(float(x))), int(round(float(y)))
    except (TypeError, ValueError):
        return False, "Position muss eine Zahl sein."
    if IS_LINUX and _kwin_dbus_available():
        body = (
            "var found = _jarvisFindWindow(" + _js_quote(fragment) + ");\n"
            "if (!found) { _jarvisReport(\"NOT_FOUND\"); return; }\n"
            "var target = found.win;\n"
            "var g = target.frameGeometry;\n"
            f"target.frameGeometry = {{x: {xi}, y: {yi}, width: Number(g.width), height: Number(g.height)}};\n"
            "_jarvisReport(\"OK\\t\" + _jarvisClean(target.caption));\n"
        )
        report = _kwin_eval(body)
        if report is not None:
            if report == "NOT_FOUND":
                return False, f"Kein Fenster mit '{fragment}' gefunden."
            if report.startswith("ERROR:"):
                return False, "Fenster konnte nicht verschoben werden: " + report[6:].strip()
            if report.startswith("OK"):
                parts = report.split("\t")
                label = parts[1] if len(parts) > 1 and parts[1] else fragment
                return True, f"'{label}' nach {xi},{yi} verschoben (KWin)."
            return False, f"Fenster konnte nicht verschoben werden: {report}"
        if IS_WAYLAND:
            return False, "Fenster konnte nicht verschoben werden (KWin antwortet nicht)."
    xdotool = _xdotool()
    if xdotool:
        window_id = run_text([xdotool, "search", "--name", fragment], timeout=5)
        first = (window_id.splitlines() or [""])[0].strip()
        if first:
            run_text([xdotool, "windowmove", first, str(int(x)), str(int(y))], timeout=6)
            return True, f"'{fragment}' nach {x},{y} verschoben."
    wmctrl = _wmctrl()
    if wmctrl:
        result = run([wmctrl, "-r", fragment, "-e", f"0,{int(x)},{int(y)},-1,-1"],
                     timeout=6)
        if result.returncode == 0:
            return True, f"'{fragment}' nach {x},{y} verschoben."
    return False, "Fenster konnte nicht verschoben werden (xdotool/wmctrl fehlt)."


def move_resize_window(title: str, x=None, y=None, width=None, height=None) -> Tuple[bool, str]:
    """Verschiebt und/oder veraendert die Groesse eines Fensters.

    Mindestens einer der Werte x/y/width/height muss angegeben sein; die
    uebrigen uebernehmen die aktuelle Fenstergeometrie. Unter KDE Wayland
    laeuft das ueber KWin (frameGeometry), sonst ueber wmctrl.
    """
    fragment = str(title or "").strip()
    if not fragment:
        return False, "Kein Fenstertitel angegeben."
    given = {}
    for key, value in (("x", x), ("y", y), ("width", width), ("height", height)):
        if value is None or str(value).strip() == "":
            continue
        try:
            given[key] = int(round(float(value)))
        except (TypeError, ValueError):
            return False, f"'{key}' muss eine Zahl sein."
    if not given:
        return False, "Bitte mindestens x, y, width oder height angeben."
    if "width" in given and given["width"] <= 0:
        return False, "width muss groesser als 0 sein."
    if "height" in given and given["height"] <= 0:
        return False, "height muss groesser als 0 sein."
    if IS_LINUX and _kwin_dbus_available():
        lines = [
            "var found = _jarvisFindWindow(" + _js_quote(fragment) + ");",
            "if (!found) { _jarvisReport(\"NOT_FOUND\"); return; }",
            "var target = found.win;",
            "var g = target.frameGeometry;",
            "var nx = Number(g.x), ny = Number(g.y), nw = Number(g.width), nh = Number(g.height);",
        ]
        if "x" in given:
            lines.append(f"nx = {given['x']};")
        if "y" in given:
            lines.append(f"ny = {given['y']};")
        if "width" in given:
            lines.append(f"nw = {given['width']};")
        if "height" in given:
            lines.append(f"nh = {given['height']};")
        lines.extend([
            # Vollbild/Maximieren vorher loesen, sonst bleibt die Geometrie wirkungslos.
            "target.fullScreen = false;",
            "target.minimized = false;",
            "target.setMaximize(false, false);",
            "target.frameGeometry = {x: nx, y: ny, width: nw, height: nh};",
            "var g2 = target.frameGeometry;",
            "_jarvisReport([\"OK\", _jarvisClean(target.caption), Number(g2.x), Number(g2.y), Number(g2.width), Number(g2.height)].join(\"\\t\"));",
        ])
        report = _kwin_eval("\n".join(lines), timeout=2.5)
        if report is not None:
            if report == "NOT_FOUND":
                return False, f"Kein Fenster mit '{fragment}' gefunden."
            if report.startswith("ERROR:"):
                return False, "Fenster konnte nicht geaendert werden: " + report[6:].strip()
            if report.startswith("OK"):
                parts = report.split("\t")
                label = parts[1] if len(parts) > 1 and parts[1] else fragment
                # KWin setzt die neue Geometrie erst asynchron nach dem Skript.
                # Deshalb kurz warten und die tatsaechlichen Werte auslesen
                # (der direkte Readback im Script lieferte noch die alten Werte).
                actual = None
                for _ in range(3):
                    time.sleep(0.1)
                    check = _kwin_eval(
                        "var f = _jarvisFindWindow(" + _js_quote(fragment) + ");\n"
                        "if (!f) { _jarvisReport(\"NOT_FOUND\"); return; }\n"
                        "var g = f.win.frameGeometry;\n"
                        "_jarvisReport([\"OK\", Number(g.x), Number(g.y), Number(g.width), Number(g.height)].join(\"\\t\"));\n",
                        timeout=2.0,
                    )
                    if check and check.startswith("OK"):
                        cp = check.split("\t")
                        try:
                            ax = int(float(cp[1])); ay = int(float(cp[2]))
                            aw = int(float(cp[3])); ah = int(float(cp[4]))
                            actual = (ax, ay, aw, ah)
                            # Wenn KWin die Groesse noch nicht uebernommen hat,
                            # noch einmal kurz nachfassen.
                            if (("width" in given and aw != given["width"] and aw != 0)
                                    or ("height" in given and ah != given["height"] and ah != 0)
                                    or ("x" in given and ax != given["x"])
                                    or ("y" in given and ay != given["y"])):
                                continue
                            break
                        except (IndexError, TypeError, ValueError):
                            pass
                if actual is not None:
                    ax, ay, aw, ah = actual
                    note = ""
                    if (("width" in given and aw != given["width"])
                            or ("height" in given and ah != given["height"])):
                        note = " (Fenster-Mindestgroesse beruecksichtigt)"
                    return True, (f"'{label}' ist jetzt {aw}x{ah} an Position "
                                  f"{ax},{ay} (KWin){note}.")
                return True, f"'{label}' wurde verschoben/veraendert (KWin)."
            return False, f"Fenster konnte nicht geaendert werden: {report}"
        if IS_WAYLAND:
            return False, "Fenster konnte nicht geaendert werden (KWin antwortet nicht)."
    wmctrl = _wmctrl()
    if wmctrl:
        # -1 laesst die jeweilige Groesse/Position unveraendert.
        gx = given.get("x", -1)
        gy = given.get("y", -1)
        gw = given.get("width", -1)
        gh = given.get("height", -1)
        result = run([wmctrl, "-r", fragment, "-e", f"0,{gx},{gy},{gw},{gh}"], timeout=6)
        if result.returncode == 0:
            return True, f"'{fragment}' wurde verschoben/veraendert (wmctrl)."
    return False, "Fenster konnte nicht verschoben/geaendert werden (KWin/wmctrl nicht verfuegbar)."


def window_control(action: str) -> Tuple[bool, str]:
    """Fenster-Aktionen auf das AKTIVE Fenster (Vollbild, maximieren, ...)."""
    action = str(action or "").strip().lower()
    if action == "switch_window":
        if IS_LINUX and _kwin_dbus_available():
            report = _kwin_eval(
                "var list = [];\n"
                "try { if (workspace.stackingOrder) { list = workspace.stackingOrder; } } catch (e0) {}\n"
                "if (!list || !list.length) { list = _jarvisWindows(); }\n"
                "var cand = [];\n"
                "for (var i = 0; i < list.length; i++) {\n"
                "    var w = list[i];\n"
                "    try { if (w.normalWindow === false || w.minimized || w.skipTaskbar) { continue; } } catch (e1) {}\n"
                "    cand.push(w);\n"
                "}\n"
                "if (cand.length < 2) { _jarvisReport(\"NO_OTHER\"); return; }\n"
                "var active = workspace.activeWindow;\n"
                "var idx = -1;\n"
                "for (var j = 0; j < cand.length; j++) { if (cand[j] === active) { idx = j; break; } }\n"
                "var next = cand[(idx + 1) % cand.length];\n"
                "if (!next || next === active) { _jarvisReport(\"NO_OTHER\"); return; }\n"
                "workspace.activeWindow = next;\n"
                "_jarvisReport(\"OK\\t\" + _jarvisClean(next.caption));\n"
            )
            if report == "NO_OTHER":
                return False, "Kein anderes Fenster zum Wechseln gefunden."
            if report and report.startswith("OK"):
                parts = report.split("\t")
                label = parts[1] if len(parts) > 1 and parts[1] else "Fenster"
                return True, f"Fenster gewechselt zu '{label}'."
            if report and report.startswith("ERROR:"):
                return False, "Fensterwechsel fehlgeschlagen: " + report[6:].strip()
            if IS_WAYLAND:
                return False, "Fensterwechsel fehlgeschlagen (KWin antwortet nicht)."
        xdotool = _xdotool()
        if xdotool:
            run_text([xdotool, "key", "alt+Tab"], timeout=5)
            return True, "Fensterwechsel (Alt+Tab)."
        return False, (
            "Fensterwechsel per Tastatur ist unter Wayland ohne xdotool nicht moeglich. "
            + install_hint({"fedora": "xdotool", "arch": "xdotool"})
        )
    if action == "show_desktop":
        if IS_LINUX and _kwin_dbus_available():
            # KWin 6.7 hat kein workspace.showingDesktop mehr; dafuer den
            # echten KWin-Slot slotToggleShowDesktop() aufrufen.
            report = _kwin_eval(
                "try {\n"
                "    if (typeof workspace.slotToggleShowDesktop === 'function') {\n"
                "        workspace.slotToggleShowDesktop();\n"
                "        _jarvisReport(\"OK\\tTOGGLE\");\n"
                "    } else if (typeof workspace.showingDesktop !== 'undefined') {\n"
                "        workspace.showingDesktop = !workspace.showingDesktop;\n"
                "        _jarvisReport(\"OK\\t\" + (workspace.showingDesktop ? \"1\" : \"0\"));\n"
                "    } else {\n"
                "        _jarvisReport(\"NO_FUNC\");\n"
                "    }\n"
                "} catch (e) { _jarvisReport(\"ERROR:\" + e); }"
            )
            if report and report.startswith("OK"):
                parts = report.split("\t", 1)
                mode = parts[1] if len(parts) > 1 else ""
                if mode == "TOGGLE":
                    return True, "Desktop-Ansicht umgeschaltet (KWin)."
                return True, ("Desktop angezeigt." if mode == "1"
                              else "Desktop wiederhergestellt.")
            if report and report.startswith("ERROR:"):
                return False, "Desktop konnte nicht umgeschaltet werden: " + report[6:].strip()
            if IS_WAYLAND:
                return False, "Desktop konnte nicht umgeschaltet werden (KWin antwortet nicht)."
        return False, "Desktop anzeigen wird auf diesem System nicht unterstuetzt."
    if action == "close":
        if IS_LINUX and _kwin_dbus_available():
            report = _kwin_eval(
                "var target = workspace.activeWindow;\n"
                "if (!target) { _jarvisReport(\"NOT_FOUND\"); return; }\n"
                "var caption = _jarvisClean(target.caption);\n"
                "target.closeWindow();\n"
                "_jarvisReport(\"OK\\t\" + caption);"
            )
            if report and report.startswith("OK"):
                parts = report.split("\t")
                label = parts[1] if len(parts) > 1 and parts[1] else "Fenster"
                gone = False
                for _ in range(6):
                    time.sleep(0.15)
                    state = _kwin_window_exists(label)
                    if state is False:
                        gone = True
                        break
                    if state is None:
                        break
                if gone:
                    return True, f"'{label}' wurde geschlossen."
                return False, (f"Schliessen an '{label}' gesendet, aber das Fenster "
                               "ist weiterhin offen (nicht bestaetigt).")
            if report == "NOT_FOUND":
                return False, "Kein aktives Fenster gefunden."
            if IS_WAYLAND:
                return False, "Fenster konnte nicht geschlossen werden (KWin antwortet nicht)."
        title = active_window_title()
        if title:
            return close_window(title)
        return False, "Kein aktives Fenster gefunden."
    if action in ("fullscreen", "maximize", "minimize", "restore"):
        state = {"fullscreen": "fullscreen", "maximize": "maximized",
                 "minimize": "minimized", "restore": "normal"}[action]
        state_label = {"fullscreen": "Vollbild umgeschaltet", "maximize": "maximiert",
                       "minimize": "minimiert", "restore": "wiederhergestellt"}[action]
        body = {
            "fullscreen": "target.fullScreen = !target.fullScreen;",
            "maximize": "target.fullScreen = false;\n    target.minimized = false;\n    target.setMaximize(true, true);",
            "minimize": "target.minimized = true;",
            "restore": "target.minimized = false;\n    target.setMaximize(false, false);\n    target.fullScreen = false;",
        }[action]
        if IS_LINUX and _kwin_dbus_available():
            report = _kwin_eval(
                "var target = workspace.activeWindow;\n"
                "if (!target) { _jarvisReport(\"NOT_FOUND\"); return; }\n"
                + body + "\n"
                "_jarvisReport(\"OK\\t\" + _jarvisClean(target.caption));"
            )
            if report and report.startswith("OK"):
                parts = report.split("\t")
                cap = parts[1] if len(parts) > 1 and parts[1] else ""
                expect = {
                    "maximize": {"maximized": True, "fullscreen": False,
                                 "minimized": False},
                    "minimize": {"minimized": True},
                    "restore": {"minimized": False, "maximized": False,
                                "fullscreen": False},
                }.get(action)
                if expect and cap and not _verify_window_flags(cap, expect):
                    return False, (f"Fensteraktion '{action}' wurde gesendet, ist "
                                   "aber nicht bestaetigt (KWin meldet einen "
                                   "anderen Zustand).")
                return True, f"Fenster {state_label} (KWin)."
            if report == "NOT_FOUND":
                return False, "Kein aktives Fenster gefunden."
            if report and report.startswith("ERROR:"):
                return False, ("Fensteraktion fehlgeschlagen: " + report[6:].strip())
            if IS_WAYLAND:
                return False, "Fensteraktion fehlgeschlagen (KWin antwortet nicht)."
        title = active_window_title()
        if title:
            return set_window_state(title, state)
        return False, "Kein aktives Fenster gefunden."
    return False, (
        f"Unbekannte Fenster-Aktion '{action}'. Erlaubt: fullscreen, maximize, "
        "minimize, restore, switch_window, close, show_desktop."
    )


def close_all_windows() -> Tuple[bool, str]:
    """Schliesst alle normalen App-Fenster - ausser Jarvis und System-Teilen."""
    if IS_WINDOWS:
        return False, "close_all_windows ist unter Windows in system_tools umgesetzt."
    if _kwin_dbus_available():
        report = _kwin_eval(
            "var keep = ['jarvis', 'plasmashell', 'kwin', 'systemsettings',\n"
            "            'kded', 'xdg desktop portal'];\n"
            "var list = _jarvisWindows();\n"
            "var closed = 0;\n"
            "for (var i = 0; i < list.length; i++) {\n"
            "    var w = list[i];\n"
            "    try { if (!w.normalWindow) { continue; } } catch (e) { continue; }\n"
            "    var cls = _jarvisNorm(w.resourceClass);\n"
            "    var cap = _jarvisNorm(w.caption);\n"
            "    var skip = false;\n"
            "    for (var k = 0; k < keep.length; k++) {\n"
            "        if (cls.indexOf(keep[k]) !== -1 || cap.indexOf(keep[k]) !== -1) {\n"
            "            skip = true;\n"
            "        }\n"
            "    }\n"
            "    if (!skip) {\n"
            "        try { w.closeWindow(); closed++; } catch (e2) {}\n"
            "    }\n"
            "}\n"
            "_jarvisReport(\"OK\\t\" + closed);"
        )
        if report and report.startswith("OK"):
            parts = report.split("\t")
            count = _first_int(parts[1]) if len(parts) > 1 else 0
            if count:
                return True, f"{count} App-Fenster geschlossen."
            return True, "Keine schliessbaren App-Fenster gefunden."
        if IS_WAYLAND:
            return False, "Fenster konnten nicht geschlossen werden (KWin antwortet nicht)."
    wmctrl = _wmctrl()
    if wmctrl:
        output = run_text([wmctrl, "-l"], timeout=6)
        closed = 0
        for line in output.splitlines():
            parts = line.split(None, 3)
            if len(parts) != 4:
                continue
            title = parts[3]
            if "jarvis" in title.lower():
                continue
            if run([wmctrl, "-c", title], timeout=6).returncode == 0:
                closed += 1
        if closed:
            return True, f"{closed} Apps geschlossen."
        return True, "Keine schliessbaren App-Fenster gefunden."
    return False, "Fenster konnten nicht geschlossen werden (xdotool/wmctrl fehlt)."


def list_monitors() -> List[Dict[str, int]]:
    """Alle Bildschirme als {left, top, width, height, is_primary}."""
    monitors: List[Dict[str, int]] = []
    # Unter Linux zuerst xrandr fragen: dort stehen die echten Monitor-Rechtecke
    # (auch unter KDE Wayland via XWayland). Qt liefert im Headless-Betrieb mit
    # QT_QPA_PLATFORM=offscreen nur einen erfundenen 800x800-Bildschirm.
    if not IS_WINDOWS and have("xrandr"):
        output = run_text(["xrandr", "--listmonitors"], timeout=6)
        for line in output.splitlines()[1:]:
            match = re.search(
                r":\s+\+?(\*?)(\S+)\s+(\d+)/\d+x(\d+)/\d+\+(-?\d+)\+(-?\d+)",
                line)
            if match:
                star, mon_name = match.group(1), match.group(2)
                width, height, x, y = (int(match.group(i)) for i in range(3, 7))
                monitors.append({
                    "name": mon_name,
                    "left": x, "top": y, "width": width, "height": height,
                    "is_primary": star == "*" or len(monitors) == 0,
                })
        if monitors:
            monitors.sort(key=lambda m: (not m.get("is_primary"),
                                         int(m.get("left", 0)),
                                         int(m.get("top", 0))))
            return monitors
    try:
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.instance() is not None:
            app = QGuiApplication.instance()
            platform_name = ""
            try:
                platform_name = (app.platformName() or "").lower()
            except Exception:
                platform_name = ""
            # Offscreen/Minimal sind keine echten Bildschirme (nur 800x800).
            if platform_name in ("offscreen", "minimal"):
                return monitors
            primary = QGuiApplication.primaryScreen()
            for screen in QGuiApplication.screens():
                geometry = screen.geometry()
                monitors.append({
                    "name": str(screen.name() or ""),
                    "left": geometry.x(),
                    "top": geometry.y(),
                    "width": geometry.width(),
                    "height": geometry.height(),
                    "is_primary": screen is primary,
                })
    except Exception:
        monitors = []
    monitors.sort(key=lambda m: (not m.get("is_primary"),
                                 int(m.get("left", 0)),
                                 int(m.get("top", 0))))
    return monitors


# ---------------------------------------------------------------------------
# Systemlautstaerke (PipeWire/PulseAudio unter Linux, pycaw unter Windows)
# ---------------------------------------------------------------------------
def _has_audio_tool() -> bool:
    return have("pactl") or have("wpctl")


def get_system_volume() -> Tuple[bool, str]:
    """Aktuelle System-Master-Lautstaerke (0-100) und Stumm-Status."""
    if IS_WINDOWS:
        try:
            from pycaw.pycaw import AudioUtilities

            volume = AudioUtilities.GetSpeakers().EndpointVolume
            level = int(round(volume.GetMasterVolumeLevelScalar() * 100))
            muted = bool(volume.GetMute())
            status = " [stumm]" if muted else ""
            return True, f"System-Lautstaerke: {level}%{status}."
        except Exception as exc:
            return False, f"System-Lautstaerke nicht lesbar: {exc}"
    if have("pactl"):
        output = run_text(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], timeout=5)
        match = re.search(r"(\d{1,3})%", output)
        if match:
            level = max(0, min(100, int(match.group(1))))
            muted = "yes" in run_text(["pactl", "get-sink-mute", "@DEFAULT_SINK@"],
                                      timeout=5).lower()
            status = " [stumm]" if muted else ""
            return True, f"System-Lautstaerke: {level}%{status}."
    if have("wpctl"):
        output = run_text(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=5)
        match = re.search(r"([0-9.]+)", output)
        if match:
            level = int(round(float(match.group(1)) * 100))
            muted = "muted" in output.lower()
            status = " [stumm]" if muted else ""
            return True, f"System-Lautstaerke: {level}%{status}."
    return False, (
        "System-Lautstaerke nicht lesbar. "
        + install_hint({"fedora": "pipewire-utils", "arch": "pipewire",
                        "debian": "pulseaudio-utils"})
    )


def set_system_volume(volume) -> Tuple[bool, str]:
    """Setzt die System-Master-Lautstaerke (0-100)."""
    try:
        level = max(0, min(100, int(float(volume))))
    except (TypeError, ValueError):
        return False, "'volume' muss zwischen 0 und 100 liegen."
    if IS_WINDOWS:
        try:
            from pycaw.pycaw import AudioUtilities

            endpoint = AudioUtilities.GetSpeakers().EndpointVolume
            endpoint.SetMasterVolumeLevelScalar(level / 100.0, None)
            endpoint.SetMute(level == 0, None)
            actual = int(round(endpoint.GetMasterVolumeLevelScalar() * 100))
            return True, f"System-Lautstaerke auf {actual}% gesetzt."
        except Exception as exc:
            return False, f"System-Lautstaerke konnte nicht gesetzt werden: {exc}"
    if have("pactl"):
        result = run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{level}%"],
                     timeout=5)
        if result.returncode == 0:
            run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"], timeout=5)
            return True, f"System-Lautstaerke auf {level}% gesetzt."
    if have("wpctl"):
        result = run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@",
                      f"{level / 100.0:.2f}"], timeout=5)
        if result.returncode == 0:
            run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], timeout=5)
            return True, f"System-Lautstaerke auf {level}% gesetzt."
    return False, (
        "Lautstaerke konnte nicht gesetzt werden. "
        + install_hint({"fedora": "pipewire-utils", "arch": "pipewire"})
    )


def mute_system(muted: bool = True) -> Tuple[bool, str]:
    """Stellt den System-Ton stumm oder wieder an."""
    if IS_WINDOWS:
        try:
            from pycaw.pycaw import AudioUtilities

            AudioUtilities.GetSpeakers().EndpointVolume.SetMute(bool(muted), None)
            state = "stummgeschaltet" if muted else "entstummt"
            return True, f"System-Ton {state}."
        except Exception as exc:
            return False, f"System-Stumm nicht moeglich: {exc}"
    value = "1" if muted else "0"
    if have("pactl"):
        result = run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", value], timeout=5)
        if result.returncode == 0:
            state = "stummgeschaltet" if muted else "entstummt"
            return True, f"System-Ton {state}."
    if have("wpctl"):
        result = run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", value], timeout=5)
        if result.returncode == 0:
            state = "stummgeschaltet" if muted else "entstummt"
            return True, f"System-Ton {state}."
    return False, "System-Stumm nicht moeglich (pactl/wpctl fehlt)."


def set_microphone_mute(muted: bool) -> Tuple[bool, str]:
    """Mikrofon stummschalten (Linux: Default-Source)."""
    if IS_WINDOWS:
        try:
            from pycaw.pycaw import AudioUtilities

            device = AudioUtilities.GetMicrophone()
            if device is None:
                return False, "Kein Mikrofon gefunden."
            device.SetMute(bool(muted), None)
            return True, f"Mikrofon ist jetzt {'stumm' if muted else 'aktiv'}."
        except Exception as exc:
            return False, f"Mikrofon konnte nicht geschaltet werden: {exc}"
    value = "1" if muted else "0"
    if have("pactl"):
        result = run(["pactl", "set-source-mute", "@DEFAULT_SOURCE@", value], timeout=5)
        if result.returncode == 0:
            return True, f"Mikrofon ist jetzt {'stumm' if muted else 'aktiv'}."
    if have("wpctl"):
        result = run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", value], timeout=5)
        if result.returncode == 0:
            return True, f"Mikrofon ist jetzt {'stumm' if muted else 'aktiv'}."
    return False, "Mikrofon konnte nicht geschaltet werden (pactl/wpctl fehlt)."


def _sink_inputs() -> List[Tuple[int, str]]:
    """Alle laufenden Audio-Streams als (index, anwendungsname)."""
    if not have("pactl"):
        return []
    output = run_text(["pactl", "list", "sink-inputs"], timeout=8)
    streams: List[Tuple[int, str]] = []
    index = -1
    app = ""
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("Sink Input #"):
            if index >= 0:
                streams.append((index, app))
            try:
                index = int(stripped.split("#", 1)[1].strip())
            except ValueError:
                index = -1
            app = ""
        elif index >= 0 and stripped.startswith("application.name ="):
            app = stripped.split("=", 1)[1].strip().strip('"')
    if index >= 0:
        streams.append((index, app))
    return streams


def list_audio_apps() -> Tuple[bool, str]:
    """Listet Apps mit laufender Audio-Ausgabe (Linux: sink-inputs)."""
    if IS_WINDOWS:
        return False, "Audio-Sessions werden unter Windows ueber pycaw gelesen."
    streams = _sink_inputs()
    if not streams:
        return True, "Zurzeit laufen keine Apps mit Audio-Ausgabe."
    lines = []
    for index, app in streams:
        volume = run_text(["pactl", "get-sink-input-volume", str(index)], timeout=5)
        match = re.search(r"(\d{1,3})%", volume)
        level = f"{match.group(1)}%" if match else "?"
        lines.append(f"{app or 'unbekannt'} (Stream {index}): {level}")
    return True, "Apps mit Lautstaerke:\n" + "\n".join(lines)


def set_app_volume(app_name: str, volume: float) -> Tuple[bool, str]:
    """Setzt die Lautstaerke einer einzelnen App (0-100, Linux: sink-input)."""
    try:
        level = max(0, min(100, int(float(volume))))
    except (TypeError, ValueError):
        return False, "'volume' muss zwischen 0 und 100 liegen."
    if IS_WINDOWS:
        return False, "App-Lautstaerke wird unter Windows ueber pycaw gesetzt."
    needle = str(app_name or "").strip().lower().removesuffix(".exe")
    if not needle:
        return False, "Kein App-Name angegeben."
    targets = [(index, app) for index, app in _sink_inputs()
               if needle in (app or "").lower()]
    if not targets:
        ok, listing = list_audio_apps()
        return False, (
            f"'{app_name}' spielt gerade keinen Ton - die App-Lautstaerke ist nur "
            f"waehrend einer Wiedergabe einstellbar. {listing if ok else ''}"
        ).strip()
    changed = 0
    for index, _app in targets:
        if run(["pactl", "set-sink-input-volume", str(index), f"{level}%"],
               timeout=5).returncode == 0:
            changed += 1
    if changed:
        return True, f"Lautstaerke von {app_name} auf {level}% gesetzt."
    return False, f"Lautstaerke von {app_name} konnte nicht gesetzt werden."


def mute_app(app_name: str, muted: bool = True) -> Tuple[bool, str]:
    """Stellt eine einzelne App stumm oder wieder an."""
    if IS_WINDOWS:
        return False, "App-Stumm wird unter Windows ueber pycaw gesetzt."
    needle = str(app_name or "").strip().lower().removesuffix(".exe")
    targets = [(index, app) for index, app in _sink_inputs()
               if needle and needle in (app or "").lower()]
    if not targets:
        return False, f"Keine laufende Audio-Session fuer '{app_name}' gefunden."
    value = "1" if muted else "0"
    for index, _app in targets:
        run(["pactl", "set-sink-input-mute", str(index), value], timeout=5)
    return True, f"{app_name} {'stummgeschaltet' if muted else 'entstummt'}."


# ---------------------------------------------------------------------------
# Mediensteuerung (Linux: MPRIS ueber D-Bus)
# ---------------------------------------------------------------------------
_MPRIS_PATH = "/org/mpris/MediaPlayer2"
_MPRIS_IFACE = "org.mpris.MediaPlayer2.Player"


def _mpris_players() -> List[str]:
    """Alle MPRIS-Player auf dem Session-Bus."""
    names: List[str] = []
    if have("busctl"):
        output = run_text(["busctl", "--user", "list", "--no-legend", "--no-pager"],
                          timeout=6)
        for line in output.splitlines():
            parts = line.split()
            if parts and parts[0].startswith("org.mpris.MediaPlayer2"):
                names.append(parts[0])
    if names or not have("gdbus"):
        return names
    output = run_text(["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
                       "--object-path", "/org/freedesktop/DBus",
                       "--method", "org.freedesktop.DBus.ListNames"], timeout=6)
    names = re.findall(r"org\.mpris\.MediaPlayer2[\w.\-]*", output or "")
    return names


def _mpris_playback_status(player: str) -> str:
    output = _dbus_call(
        player, _MPRIS_PATH, "org.freedesktop.DBus.Properties.Get",
        _MPRIS_IFACE, "PlaybackStatus", timeout=3.0,
    ) or ""
    if "Playing" in output:
        return "Playing"
    if "Paused" in output:
        return "Paused"
    return ""


def _mpris_call(method: str, *args: str) -> bool:
    players = _mpris_players()
    if not players:
        return False
    # Der AKTIV spielende Player zuerst (nicht einfach der erste auf dem Bus:
    # Brave spielte, waehrend Spotube pausiert war -> falscher Player).
    players = sorted(players, key=lambda p: 0 if _mpris_playback_status(p) == "Playing" else 1)
    for player in players:
        output = _dbus_call(player, _MPRIS_PATH, f"{_MPRIS_IFACE}.{method}", *args)
        if output is not None:
            return True
    return False


def media_action(action: str) -> Tuple[bool, str]:
    """Mediensteuerung ueber MPRIS (Play/Pause, naechster, vorheriger, Spulen)."""
    action = str(action or "").strip().lower()
    mapping = {
        "play_pause": ("PlayPause", (), "Wiedergabe gestartet/pausiert"),
        "play": ("Play", (), "Wiedergabe gestartet"),
        "pause": ("Pause", (), "Wiedergabe pausiert"),
        "next": ("Next", (), "Naechster Titel"),
        "previous": ("Previous", (), "Vorheriger Titel"),
        "stop": ("Stop", (), "Wiedergabe gestoppt"),
    }
    if action in mapping:
        method, args, label = mapping[action]
        if _mpris_call(method, *args):
            return True, label + "."
        return False, (
            "Kein MPRIS-Player gefunden (Spotify/VLC/Browser muessen gerade "
            "laufen). Alternativ: playerctl installieren."
        )
    return False, f"Unbekannte Medien-Aktion '{action}' (Linux: MPRIS)."


def media_seek(seconds: float) -> Tuple[bool, str]:
    """Spult im laufenden Player (MPRIS Seek, Mikrosekunden)."""
    try:
        offset = int(round(float(seconds) * 1_000_000))
    except (TypeError, ValueError):
        return False, "Sekunden muss eine Zahl sein."
    if offset == 0:
        return False, "Bitte eine Sekundenzahl angeben."
    if _mpris_call("Seek", str(offset)):
        direction = "vor" if offset > 0 else "zurueck"
        return True, f"Medien {direction} gespult (~{abs(int(seconds))} s)."
    return False, "Spulen fehlgeschlagen: kein MPRIS-Player aktiv."


# ---------------------------------------------------------------------------
# Funk (WLAN/Bluetooth)
# ---------------------------------------------------------------------------
def set_radio(device: str, enabled: bool) -> Tuple[bool, str]:
    """Schaltet WLAN oder Bluetooth ein/aus."""
    kind = str(device or "").strip().lower()
    kind = {"wlan": "wifi", "w-lan": "wifi", "wifi": "wifi",
            "bluetooth": "bluetooth", "bt": "bluetooth"}.get(kind, "")
    if not kind:
        return False, "Unbekanntes Geraet. Erlaubt: 'wlan' oder 'bluetooth'."
    label = "WLAN" if kind == "wifi" else "Bluetooth"
    if IS_WINDOWS:
        return False, "Funk-Schalter werden unter Windows ueber winsdk gesetzt."
    if kind == "wifi" and have("nmcli"):
        argument = "on" if enabled else "off"
        result = run(["nmcli", "radio", "wifi", argument], timeout=15)
        if result.returncode == 0:
            return True, f"{label} ist jetzt {'eingeschaltet' if enabled else 'ausgeschaltet'}."
        detail = (result.stderr or result.stdout or "").strip()
        return False, f"{label} konnte nicht umgeschaltet werden: {detail or 'Fehler'}"
    if kind == "bluetooth" and have("bluetoothctl"):
        result = run(["bluetoothctl", "power", "on" if enabled else "off"], timeout=15)
        if result.returncode == 0 and "succeeded" in (result.stdout or "").lower():
            return True, f"{label} ist jetzt {'eingeschaltet' if enabled else 'ausgeschaltet'}."
    if have("rfkill"):
        argument = "unblock" if enabled else "block"
        result = run(["rfkill", argument, kind], timeout=10)
        if result.returncode == 0:
            return True, f"{label} ist jetzt {'eingeschaltet' if enabled else 'ausgeschaltet'}."
        detail = (result.stderr or result.stdout or "").strip()
        return False, (
            f"{label} konnte nicht umgeschaltet werden"
            f"{': ' + detail if detail else ' (fehlende Rechte)'}."
        )
    return False, install_hint({"fedora": "NetworkManager", "arch": "networkmanager",
                                "debian": "network-manager"},
                               f"Fuer {label} fehlt ein Schalter-Werkzeug.")


# ---------------------------------------------------------------------------
# Helligkeit
# ---------------------------------------------------------------------------
# Auf Desktop-PCs gibt es oft KEIN /sys/class/backlight. Dann listet
# "brightnessctl -l" nur Tastatur- und LAN-LEDs (Klasse "leds"). Diese LEDs
# duerfen NIE als Bildschirmhelligkeit gelten: Sonst meldet Jarvis Erfolg,
# waehrend der Monitor unveraendert bleibt. Echte Monitore laufen ueber
# DDC/CI (ddcutil), und jeder Wert wird nach dem Setzen nachgelesen.

_DDC_HEADER_RE = re.compile(r"^Display\s+(\d+)\s*$")
_LAST_DDC_RETRY = 0.0


def _brightnessctl_backlight() -> Optional[str]:
    """Name eines echten Backlight-Geraets (Klasse 'backlight') oder None."""
    if not have("brightnessctl"):
        return None
    for line in run_text(["brightnessctl", "-l", "-m"], timeout=5).splitlines():
        parts = line.split(",")
        if len(parts) >= 2 and parts[1].strip().lower() == "backlight":
            return parts[0].strip()
    return None


def _brightnessctl_percent(device: str) -> Optional[int]:
    parts = run_text(["brightnessctl", "-d", device, "-m"], timeout=5).split(",")
    if len(parts) >= 4 and parts[3].strip().endswith("%"):
        try:
            return max(0, min(100, int(parts[3].strip().rstrip("%"))))
        except ValueError:
            return None
    return None


def _sysfs_backlight() -> Optional[Tuple[str, int, int]]:
    """(Pfad, aktuell, maximal) des ersten Backlights unter /sys/class/backlight."""
    root = "/sys/class/backlight"
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return None
    for name in names:
        base = os.path.join(root, name)
        try:
            with open(os.path.join(base, "brightness"), "r", encoding="utf-8") as fh:
                current = int(fh.read().strip())
            with open(os.path.join(base, "max_brightness"), "r", encoding="utf-8") as fh:
                maximum = int(fh.read().strip())
        except (OSError, ValueError):
            continue
        if maximum > 0:
            return os.path.join(base, "brightness"), current, maximum
    return None


def _connected_connectors() -> List[str]:
    """Angeschlossene DRM-Anschluesse in stabiler Reihenfolge (DVI vor HDMI)."""
    try:
        names = sorted(
            name for name in os.listdir("/sys/class/drm")
            if re.match(r"^card\d+-[A-Za-z]", name)
        )
    except OSError:
        return []
    found: List[str] = []
    for name in names:
        if _read_text(os.path.join("/sys/class/drm", name, "status")) == "connected":
            found.append(re.sub(r"^card\d+-", "", name))
    return found


def _ddc_displays() -> List[Dict[str, object]]:
    """Erkannte DDC/CI-Monitore: Nummer, i2c-Bus, Anschluss und Modellname."""
    if not have("ddcutil"):
        return []
    expected = len(_connected_connectors())
    for attempt in range(2):
        displays: List[Dict[str, object]] = []
        output = run_text(["ddcutil", "detect", "--brief"], timeout=25)
        current: Optional[Dict[str, object]] = None
        for line in output.splitlines():
            header = _DDC_HEADER_RE.match(line.strip())
            if header:
                current = {"number": int(header.group(1)), "bus": None,
                           "connector": "", "model": ""}
                displays.append(current)
                continue
            if current is None:
                continue
            text = line.strip()
            if text.startswith("I2C bus:"):
                bus = re.search(r"i2c-(\d+)", text)
                if bus:
                    current["bus"] = int(bus.group(1))
            elif text.startswith("DRM connector:"):
                connector = text.split(":", 1)[1].strip()
                current["connector"] = re.sub(r"^card\d+-", "", connector)
            elif text.startswith("Monitor:"):
                # Format: "Monitor:  ACR:SB243Y G0:3434005383W01"
                fields = text.split(":")
                if len(fields) >= 3:
                    current["model"] = fields[2].strip()
        found = [item for item in displays if item.get("bus") is not None]
        # Alte Monitore (z.B. Acer K242HL) fallen manchmal aus der Erkennung.
        # Hoechstens ein Wiederholungsversuch pro Minute, damit ein Anschluss
        # ohne DDC/CI nicht jeden Aufruf verlangsamt.
        global _LAST_DDC_RETRY
        if (attempt == 0 and expected and len(found) < min(expected, 4)
                and time.time() - _LAST_DDC_RETRY > 60):
            _LAST_DDC_RETRY = time.time()
            time.sleep(0.3)
            continue
        return found
    return []


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _ddc_label(item: Dict[str, object], number: Optional[int] = None) -> str:
    model = str(item.get("model") or "").strip()
    connector = str(item.get("connector") or "").strip()
    info = ", ".join(part for part in (model, connector) if part)
    index = number if number is not None else item.get("number")
    return f"Monitor {index}" + (f" ({info})" if info else "")


def _ddc_read(bus: int) -> Optional[int]:
    """Liest VCP 10; manche Monitore antworten beim ersten Mal mit EIO."""
    for attempt in range(2):
        output = run_text(["ddcutil", "--bus", str(bus), "getvcp", "10", "--terse"],
                          timeout=25)
        match = re.search(r"VCP 10 C (\d+) (\d+)", output)
        if match:
            return max(0, min(100, int(match.group(1))))
        if attempt == 0:
            time.sleep(0.25)
    return None


def _ddc_write(bus: int, level: int) -> Tuple[bool, str]:
    """Setzt VCP 10 und prueft per Ruecklesung, ob der Monitor den Wert uebernimmt."""
    result = run(["ddcutil", "--bus", str(bus), "setvcp", "10", str(level)],
                 timeout=30)
    if result.returncode == 0:
        # ddcutil hat den Wert bereits selbst nachgelesen (Verify ist Standard).
        return True, ""
    # Manche Monitore (z.B. Acer K242HL) antworten auf das Schreiben DESSELBEN
    # Werts mit EIO. Dann entscheidet die Ruecklesung.
    actual = _ddc_read(bus)
    if actual == level:
        return True, ""
    lines = (result.stderr or result.stdout or "").strip().splitlines()
    reason = lines[-1] if lines else "Monitor antwortet nicht auf DDC/CI."
    return False, (f"Monitor meldet weiterhin {actual}%" if actual is not None
                   else reason)


def _brightness_targets() -> List[Dict[str, object]]:
    """Alle steuerbaren Ziele: interner Bildschirm und/oder DDC/CI-Monitore."""
    targets: List[Dict[str, object]] = []
    device = _brightnessctl_backlight()
    if device:
        targets.append({"kind": "backlight", "device": device, "bus": None,
                        "number": None, "label": "Interner Bildschirm"})
    elif _sysfs_backlight():
        targets.append({"kind": "sysfs", "device": None, "bus": None,
                        "number": None, "label": "Interner Bildschirm"})
    connectors = _connected_connectors()
    for item in _ddc_displays():
        connector = str(item.get("connector") or "")
        # Feste Nummer aus der Anschluss-Reihenfolge: Faellt ein Monitor aus
        # der Erkennung, bleibt die Nummer des anderen gleich.
        number = (connectors.index(connector) + 1
                  if connector in connectors else item["number"])
        targets.append({"kind": "ddc", "device": None, "bus": item["bus"],
                        "number": number, "label": _ddc_label(item, int(number)),
                        "connector": connector})
    return targets


def _plain(text: str) -> str:
    """Kleinschreibung ohne Sonderzeichen, 0 und o gelten als gleich."""
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower()).replace("0", "o")


def _select_targets(targets: List[Dict[str, object]],
                    display: Optional[str]) -> List[Dict[str, object]]:
    """Filtert Ziele nach 'alle', Nummer, Name oder 'intern'."""
    choice = str(display or "").strip()
    if not choice or _plain(choice) in {"alle", "all", "beide", "both", "beiden"}:
        return targets
    lowered = choice.lower()
    if _plain(lowered) in {"intern", "interner", "internal", "laptop"}:
        return [t for t in targets if t["kind"] in {"backlight", "sysfs"}]
    number: Optional[int] = None
    if choice.isdigit():
        number = int(choice)
    else:
        words = {"erst": 1, "erste": 1, "erster": 1, "eins": 1,
                 "zweit": 2, "zweite": 2, "zweiter": 2, "zwei": 2,
                 "dritt": 3, "dritte": 3, "dritter": 3, "drei": 3}
        for word, value in words.items():
            if re.search(rf"\b{word}\w*\b", lowered):
                number = value
                break
    if number is not None:
        return [t for t in targets
                if t.get("number") == number
                or _plain(str(t.get("label"))) == f"monitor{number}"]
    needle = _plain(choice)
    return [t for t in targets
            if needle and (needle in _plain(str(t.get("label")))
                           or needle in _plain(str(t.get("connector"))))]


def _target_percent(target: Dict[str, object]) -> Optional[int]:
    if target["kind"] == "backlight" and target.get("device"):
        return _brightnessctl_percent(str(target["device"]))
    if target["kind"] == "sysfs":
        sysfs = _sysfs_backlight()
        if sysfs:
            _path, current, maximum = sysfs
            return max(0, min(100, int(round(current / maximum * 100))))
        return None
    if target["kind"] == "ddc" and target.get("bus") is not None:
        return _ddc_read(int(target["bus"]))
    return None


def _target_set(target: Dict[str, object], level: int) -> Tuple[bool, str]:
    if target["kind"] == "backlight" and target.get("device"):
        result = run(["brightnessctl", "-d", str(target["device"]),
                      "set", f"{level}%"], timeout=8)
        if result.returncode != 0:
            return False, "brightnessctl meldet einen Fehler"
        actual = _brightnessctl_percent(str(target["device"]))
        if actual is not None and actual != level:
            return False, f"Wert blieb bei {actual}%"
        return True, ""
    if target["kind"] == "sysfs":
        sysfs = _sysfs_backlight()
        if not sysfs:
            return False, "Kein Backlight gefunden"
        path, _current, maximum = sysfs
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(str(int(round(level / 100 * maximum))))
            return True, ""
        except OSError as exc:
            return False, f"Keine Schreibrechte ({exc.__class__.__name__})"
    if target["kind"] == "ddc" and target.get("bus") is not None:
        return _ddc_write(int(target["bus"]), level)
    return False, "Unbekanntes Ziel"


def _format_results(level: int, results: List[Tuple[str, bool, str, Optional[int]]]) -> str:
    good = [f"{label} = {actual if actual is not None else level}%"
            for label, ok, _reason, actual in results if ok]
    bad = [f"{label} ({reason or 'ohne Wirkung'})" for label, ok, reason, _actual in results
           if not ok]
    if not bad:
        return f"Helligkeit auf {level}% gesetzt: " + ", ".join(good) + "."
    text = f"Helligkeit auf {level}% nicht ueberall gesetzt: " + \
           ", ".join(bad) + "."
    if good:
        text += " Geklappt: " + ", ".join(good) + "."
    return text


def set_brightness(level: int, display: Optional[str] = None) -> Tuple[bool, str]:
    """Setzt die Bildschirmhelligkeit (0-100); display filtert einen Monitor."""
    try:
        level = max(0, min(100, int(level)))
    except (TypeError, ValueError):
        return False, "Helligkeit muss eine Zahl zwischen 0 und 100 sein."
    if IS_WINDOWS:
        return False, "Helligkeit wird unter Windows ueber WMI/Twinkle Tray gesetzt."
    targets = _brightness_targets()
    if not targets:
        return False, (
            "Kein steuerbarer Bildschirm gefunden. "
            + install_hint({"fedora": "ddcutil", "arch": "ddcutil",
                            "debian": "ddcutil"})
            + " und DDC/CI im Monitor-Menue einschalten."
        )
    chosen = _select_targets(targets, display)
    if not chosen:
        names = ", ".join(str(t["label"]) for t in targets)
        return False, f"Keinen Monitor '{display}' gefunden. Verfuegbar: {names}."
    results: List[Tuple[str, bool, str, Optional[int]]] = []
    for target in chosen:
        if _target_percent(target) == level:
            results.append((str(target["label"]), True, "", level))
            continue
        ok, reason = _target_set(target, level)
        actual = _target_percent(target)
        results.append((str(target["label"]), ok, reason, actual))
    ok_all = all(item[1] for item in results)
    return ok_all, _format_results(level, results)


def change_brightness(delta: int, display: Optional[str] = None) -> Tuple[bool, str]:
    """Aendert die Helligkeit relativ; jeder Monitor startet bei seinem Wert."""
    try:
        delta = int(delta)
    except (TypeError, ValueError):
        return False, "Die Aenderung muss eine ganze Zahl sein."
    if IS_WINDOWS:
        return False, "Helligkeit wird unter Windows ueber WMI/Twinkle Tray gesetzt."
    targets = _brightness_targets()
    if not targets:
        return False, (
            "Kein steuerbarer Bildschirm gefunden. "
            + install_hint({"fedora": "ddcutil", "arch": "ddcutil",
                            "debian": "ddcutil"})
            + " und DDC/CI im Monitor-Menue einschalten."
        )
    chosen = _select_targets(targets, display)
    if not chosen:
        names = ", ".join(str(t["label"]) for t in targets)
        return False, f"Keinen Monitor '{display}' gefunden. Verfuegbar: {names}."
    words = []
    results: List[Tuple[str, bool, str, Optional[int]]] = []
    ok_all = True
    for target in chosen:
        current = _target_percent(target)
        base = current if current is not None else 50
        level = max(0, min(100, base + delta))
        if current is not None and level == current:
            results.append((str(target["label"]), True, "", current))
            words.append(f"{target['label']} war schon auf {current}%")
            continue
        ok, reason = _target_set(target, level)
        actual = _target_percent(target)
        results.append((str(target["label"]), ok, reason, actual))
        ok_all = ok_all and ok
        words.append(f"{target['label']} von {base}% auf {actual if actual is not None else level}%")
    direction = "erhoeht" if delta >= 0 else "verringert"
    summary = f"Helligkeit um {abs(delta)}% {direction}: " + ", ".join(words) + "."
    if ok_all:
        return True, summary
    bad = [f"{label} ({reason})" for label, ok, reason, _actual in results if not ok]
    return False, summary + " Nicht geklappt: " + ", ".join(bad) + "."


def get_brightness(display: Optional[str] = None) -> Optional[int]:
    """Aktuelle Helligkeit eines Ziels in Prozent (None, wenn nicht lesbar)."""
    targets = _select_targets(_brightness_targets(), display)
    for target in targets:
        value = _target_percent(target)
        if value is not None:
            return value
    return None


def describe_brightness() -> Tuple[bool, str]:
    """Ehrliche Uebersicht: Wert je Monitor (fuer get_brightness)."""
    targets = _brightness_targets()
    if not targets:
        return False, (
            "Kein steuerbarer Bildschirm gefunden. "
            + install_hint({"fedora": "ddcutil", "arch": "ddcutil",
                            "debian": "ddcutil"})
            + " und DDC/CI im Monitor-Menue einschalten."
        )
    parts = []
    readable = False
    for target in targets:
        value = _target_percent(target)
        if value is not None:
            readable = True
            parts.append(f"{target['label']}: {value}%")
        else:
            parts.append(f"{target['label']}: nicht lesbar")
    return readable, "Bildschirmhelligkeit - " + ", ".join(parts) + "."


# ---------------------------------------------------------------------------
# Screenshot
# ---------------------------------------------------------------------------
def _screenshot_command(path: str) -> Optional[List[str]]:
    """Kommandozeilen-Screenshot fuer Linux (Wayland-taugliche zuerst)."""
    candidates: List[Tuple[str, List[str]]] = [
        ("spectacle", ["-b", "-n", "-f", "-o", path]),
        ("grim", [path]),
        ("gnome-screenshot", ["-f", path]),
        ("scrot", ["-o", path]),
        ("import", ["-window", "root", path]),
    ]
    for tool, args in candidates:
        exe = shutil.which(tool)
        if exe:
            return [exe, *args]
    return None


def grab_screen_to_file(path: str) -> bool:
    """Schreibt einen Screenshot des Hauptbildschirms nach ``path`` (PNG)."""
    target = os.path.abspath(path)
    if IS_LINUX:
        # Wayland (KDE): zentraler spectacle-Weg. grim scheitert dort immer,
        # mss liest nur das (oft schwarze) XWayland-Bild.
        if IS_WAYLAND:
            try:
                from jarvis.utils.screen_capture import capture_png_bytes

                data = capture_png_bytes(max_age=0.0, timeout=8.0)
                with open(target, "wb") as fh:
                    fh.write(data)
                return os.path.isfile(target) and os.path.getsize(target) > 0
            except Exception as exc:
                log.warning("Screenshot fehlgeschlagen: %s", exc)
                return False
        # 1) mss funktioniert unter X11/XWayland und ist am schnellsten.
        if not IS_WAYLAND:
            try:
                import mss
                import mss.tools

                with mss.mss() as sct:
                    monitor = sct.monitors[1]
                    shot = sct.grab(monitor)
                    mss.tools.to_png(shot.rgb, shot.size, output=target)
                return os.path.isfile(target)
            except Exception as exc:
                log.debug("mss-Screenshot fehlgeschlagen: %s", exc)
        # 2) Desktop-Werkzeuge (KDE: spectacle, laeuft auch unter Wayland).
        command = _screenshot_command(target)
        if command:
            try:
                result = run(command, timeout=110)
                if os.path.isfile(target) and os.path.getsize(target) > 0:
                    return True
                log.debug("Screenshot-Werkzeug %s meldete %s", command[0],
                          (result.stderr or "").strip()[:200])
            except Exception as exc:
                log.debug("Screenshot-Werkzeug fehlgeschlagen: %s", exc)
        # 3) mss als letzter Versuch (Wayland mit XWayland).
        try:
            import mss
            import mss.tools

            with mss.mss() as sct:
                monitor = sct.monitors[1]
                shot = sct.grab(monitor)
                mss.tools.to_png(shot.rgb, shot.size, output=target)
            return os.path.isfile(target)
        except Exception as exc:
            log.warning("Screenshot fehlgeschlagen: %s", exc)
            return False
    try:
        import mss
        import mss.tools

        with mss.mss() as sct:
            monitor = sct.monitors[1]
            shot = sct.grab(monitor)
            mss.tools.to_png(shot.rgb, shot.size, output=target)
        return True
    except Exception as exc:
        log.warning("Screenshot fehlgeschlagen: %s", exc)
        return False


def screenshot_hint() -> str:
    if IS_WINDOWS:
        return ""
    return install_hint(
        {"fedora": "spectacle", "arch": "spectacle", "debian": "grim"},
        "Screenshots brauchen ein Werkzeug.",
    )


# ---------------------------------------------------------------------------
# Zwischenablage
# ---------------------------------------------------------------------------
def read_clipboard() -> Optional[str]:
    """Text aus der Zwischenablage (None, wenn nicht lesbar)."""
    if IS_LINUX:
        for tool, args in (
            ("wl-paste", ["--no-newline"]),
            ("xclip", ["-selection", "clipboard", "-o"]),
            ("xsel", ["--clipboard", "--output"]),
        ):
            exe = shutil.which(tool)
            if exe:
                try:
                    result = run([exe, *args], timeout=5)
                    if result.returncode == 0:
                        return result.stdout or ""
                except Exception:
                    continue
    try:
        import pyperclip

        return pyperclip.paste()
    except Exception:
        return None


def copy_to_clipboard(text: str) -> bool:
    """Schreibt Text in die Zwischenablage."""
    payload = str(text or "")
    if IS_LINUX:
        for tool, args in (
            ("wl-copy", []),
            ("xclip", ["-selection", "clipboard"]),
            ("xsel", ["--clipboard", "--input"]),
        ):
            exe = shutil.which(tool)
            if exe:
                try:
                    process = subprocess.run(  # noqa: S603
                        [exe, *args], input=payload, text=True,
                        capture_output=True, timeout=5,
                    )
                    if process.returncode == 0:
                        return True
                except Exception:
                    continue
    try:
        import pyperclip

        pyperclip.copy(payload)
        return True
    except Exception:
        pass
    # Qt-Fallback: funktioniert in der laufenden GUI auch ohne Werkzeuge.
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            app.clipboard().setText(payload)
            return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# Energie, Sperren, Papierkorb, Design
# ---------------------------------------------------------------------------
def lock_screen() -> Tuple[bool, str]:
    """Sperrt die Sitzung."""
    if IS_WINDOWS:
        try:
            import ctypes

            if not ctypes.windll.user32.LockWorkStation():
                return False, "PC konnte nicht gesperrt werden."
            return True, "PC wurde gesperrt."
        except Exception as exc:
            return False, f"Sperren fehlgeschlagen: {exc}"
    for command in (
        ["loginctl", "lock-session"],
        ["qdbus", "org.kde.screensaver", "/ScreenSaver",
         "org.freedesktop.ScreenSaver.Lock"],
        ["qdbus6", "org.kde.screensaver", "/ScreenSaver",
         "org.freedesktop.ScreenSaver.Lock"],
        ["xdg-screensaver", "lock"],
    ):
        if not have(command[0]):
            continue
        result = run(command, timeout=10)
        if result.returncode == 0:
            return True, "PC wurde gesperrt."
    return False, "PC konnte nicht gesperrt werden (loginctl fehlt)."


def power_action(action: str, delay_min: int = 0) -> Tuple[bool, str]:
    """Energie-Aktionen: sleep, hibernate, restart, shutdown, logoff."""
    mapping = {
        "sleep": ("suspend", "Energiesparmodus"),
        "standby": ("suspend", "Energiesparmodus"),
        "hibernate": ("hibernate", "Ruhezustand"),
        "restart": ("reboot", "neu gestartet"),
        "reboot": ("reboot", "neu gestartet"),
        "shutdown": ("poweroff", "heruntergefahren"),
        "logoff": ("", "abgemeldet"),
        "signout": ("", "abgemeldet"),
    }
    key = str(action or "").strip().lower()
    if key not in mapping:
        return False, ("Unbekannte Aktion. Erlaubt: sleep, hibernate, restart, "
                       "shutdown, logoff.")
    target, label = mapping[key]
    if IS_WINDOWS:
        return False, "Energie-Aktionen laufen unter Windows ueber shutdown.exe."
    try:
        delay_min = max(0, int(round(float(delay_min or 0))))
    except (TypeError, ValueError):
        delay_min = 0
    if delay_min <= 0:
        try:
            from jarvis.config.settings import Settings

            delay_min = int(getattr(Settings.load(), "shutdown_delay_min", 0) or 0)
        except Exception:
            delay_min = 0

    if key in ("logoff", "signout"):
        if delay_min:
            return False, ("Abmelden kann nicht verzoegert werden (nur "
                           "Herunterfahren/Neustart unterstuetzen einen Timer).")
        for command in (
            ["qdbus", "org.kde.Shutdown", "/Shutdown", "org.kde.Shutdown.logout"],
            ["qdbus6", "org.kde.Shutdown", "/Shutdown", "org.kde.Shutdown.logout"],
            ["loginctl", "terminate-user", os.environ.get("USER", "")],
        ):
            if not have(command[0]):
                continue
            if run(command, timeout=10).returncode == 0:
                return True, "Abmeldung wird ausgefuehrt."
        return False, "Abmelden fehlgeschlagen."
    if key in ("sleep", "standby", "hibernate") and delay_min > 0:
        return False, ("Energiesparmodus/Ruhezustand kann nicht verzoegert werden "
                       "(nur Herunterfahren/Neustart unterstuetzen einen Timer).")
    if target in ("poweroff", "reboot") and not have("shutdown") and not have("systemctl"):
        return False, "Energie-Aktion nicht moeglich (shutdown/systemctl fehlt)."
    if delay_min > 0 and have("shutdown"):
        flag = "-r" if target == "reboot" else "-h"
        result = run(["shutdown", flag, f"+{delay_min}"], timeout=15)
        if result.returncode == 0:
            return True, (f"PC wird in {delay_min} Min. {label} (Timer gestartet). "
                          "Mit 'breche das Herunterfahren ab' laesst sich das stoppen.")
        detail = (result.stderr or result.stdout or "").strip()
        return False, f"Timer konnte nicht gestartet werden: {detail or 'Fehler'}"
    if have("systemctl"):
        result = run(["systemctl", target], timeout=20)
        if result.returncode == 0:
            return True, f"PC wird {label}."
        detail = (result.stderr or result.stdout or "").strip()
        if "Interactive authentication required" in detail or "denied" in detail.lower():
            return False, (
                f"{label.capitalize()} braucht eine Bestaetigung des Systems "
                "(Polkit). Bitte im Sitzungsmenue ausfuehren."
            )
        return False, f"Aktion fehlgeschlagen: {detail or 'Fehler'}"
    return False, "Energie-Aktion nicht moeglich (systemctl fehlt)."


def cancel_scheduled_shutdown() -> Tuple[bool, str]:
    """Bricht einen geplanten Shutdown/Neustart ab."""
    if IS_WINDOWS:
        return False, "Unter Windows wird 'shutdown /a' genutzt."
    if have("shutdown"):
        result = run(["shutdown", "-c"], timeout=10)
        if result.returncode == 0:
            return True, "Geplantes Herunterfahren wurde abgebrochen."
        detail = (result.stderr or result.stdout or "").strip()
        return False, (f"Kein geplanter Shutdown zum Abbrechen "
                       f"({detail or 'kein Timer aktiv'}).")
    return False, "Abbrechen wird auf diesem System nicht unterstuetzt."


def empty_trash() -> Tuple[bool, str]:
    """Leert den Papierkorb."""
    if IS_WINDOWS:
        return False, "Papierkorb wird unter Windows ueber die Shell-API geleert."
    if have("gio"):
        result = run(["gio", "trash", "--empty"], timeout=60)
        if result.returncode == 0:
            return True, "Papierkorb wurde geleert."
        detail = (result.stderr or result.stdout or "").strip()
        return False, f"Papierkorb konnte nicht geleert werden: {detail or 'Fehler'}"
    return False, "Papierkorb leeren braucht 'gio' (Paket glib2)."


def trash_path(path: str) -> Tuple[bool, str]:
    """Verschiebt eine Datei in den Papierkorb (nicht endgueltig loeschen)."""
    target = os.path.abspath(os.path.expanduser(str(path or "")))
    if not os.path.exists(target):
        return False, f"Datei nicht gefunden: {target}"
    if IS_WINDOWS:
        return False, "Unter Windows wird der Papierkorb ueber PowerShell gefuellt."
    if have("gio"):
        result = run(["gio", "trash", "--", target], timeout=60)
        if result.returncode == 0:
            return True, f"'{os.path.basename(target)}' in den Papierkorb verschoben."
        detail = (result.stderr or result.stdout or "").strip()
        return False, f"Papierkorb-Verschieben fehlgeschlagen: {detail or 'Fehler'}"
    return False, "Papierkorb-Verschieben braucht 'gio' (Paket glib2)."


def set_system_theme(dark: bool) -> Tuple[bool, str]:
    """Stellt das Systemdesign auf hell/dunkel."""
    if IS_WINDOWS:
        return False, "Design wird unter Windows ueber die Registry gesetzt."
    if have("plasma-apply-colorscheme"):
        scheme = "BreezeDark" if dark else "BreezeLight"
        result = run(["plasma-apply-colorscheme", scheme], timeout=20)
        if result.returncode == 0:
            return True, f"KDE-Farbschema auf {scheme} umgestellt."
        detail = (result.stderr or result.stdout or "").strip()
        return False, f"Farbschema konnte nicht gesetzt werden: {detail or 'Fehler'}"
    if have("gsettings"):
        value = "prefer-dark" if dark else "default"
        result = run(["gsettings", "set", "org.gnome.desktop.interface",
                      "color-scheme", value], timeout=10)
        if result.returncode == 0:
            return True, f"Systemdesign auf {'Dunkel' if dark else 'Hell'} umgestellt."
    return False, (
        "Design konnte nicht geaendert werden (KDE: plasma-apply-colorscheme, "
        "GNOME: gsettings)."
    )


def set_wallpaper(path: str) -> Tuple[bool, str]:
    """Setzt das Hintergrundbild (KDE: plasma-apply-wallpaperimage)."""
    target = os.path.abspath(os.path.expanduser(str(path or "").strip().strip('"')))
    if not os.path.isfile(target):
        return False, f"Datei nicht gefunden: {target}"
    if IS_WINDOWS:
        return False, "Hintergrundbild wird unter Windows ueber die WinAPI gesetzt."
    if have("plasma-apply-wallpaperimage"):
        result = run(["plasma-apply-wallpaperimage", target], timeout=30)
        if result.returncode == 0:
            return True, f"Hintergrundbild auf '{os.path.basename(target)}' gesetzt."
        detail = (result.stderr or result.stdout or "").strip()
        return False, f"Hintergrundbild fehlgeschlagen: {detail or 'Fehler'}"
    if have("gsettings"):
        uri = f"file://{target}"
        result = run(["gsettings", "set", "org.gnome.desktop.background",
                      "picture-uri", uri], timeout=10)
        run(["gsettings", "set", "org.gnome.desktop.background",
             "picture-uri-dark", uri], timeout=10)
        if result.returncode == 0:
            return True, f"Hintergrundbild auf '{os.path.basename(target)}' gesetzt."
    return False, "Hintergrundbild fehlgeschlagen (kein passendes Werkzeug gefunden)."


# ---------------------------------------------------------------------------
# Fenster zwischen Bildschirmen verschieben (KDE: KWin-Screens)
# ---------------------------------------------------------------------------
def _monitor_geometry(monitor: Dict[str, int]) -> List[int]:
    return [int(monitor.get("left", 0)), int(monitor.get("top", 0)),
            int(monitor.get("width", 0)), int(monitor.get("height", 0))]


def _kwin_pick_screen_js(geom: List[int], index: int) -> str:
    """JS, um einen KWin-Bildschirm ueber die Monitor-Geometrie zu finden.

    KWin-Screens sind anders sortiert als list_monitors() (dort ist der
    Hauptbildschirm zuerst). Deshalb wird ueber die Geometrie zugeordnet.
    """
    return (
        "    var _geom = " + json.dumps(geom) + ";\n"
        "    var _screens = workspace.screens || [];\n"
        "    var _screen = null;\n"
        "    for (var _si = 0; _si < _screens.length; _si++) {\n"
        "        var _g = _screens[_si].geometry;\n"
        "        if (_g && Number(_g.x) === _geom[0] && Number(_g.y) === _geom[1]\n"
        "                && Number(_g.width) === _geom[2] && Number(_g.height) === _geom[3]) {\n"
        "            _screen = _screens[_si]; break;\n"
        "        }\n"
        "    }\n"
        f"    if (!_screen && _screens.length > {int(index)}) {{ _screen = _screens[{int(index)}]; }}\n"
    )


def move_all_windows(from_index: int, to_index: int) -> Tuple[bool, str]:
    """Verschiebt alle Fenster von Bildschirm ``from_index`` auf ``to_index`` (0-basiert)."""
    if IS_WINDOWS:
        return False, "move_all_windows ist unter Windows in system_tools umgesetzt."
    try:
        source, target = int(from_index), int(to_index)
    except (TypeError, ValueError):
        return False, "Bitte Bildschirm-Nummern als Zahl angeben (1, 2, ...)."
    if source == target:
        return False, "Quelle und Ziel sind derselbe Bildschirm."
    monitors = list_monitors()
    if len(monitors) < 2:
        return False, "Es ist nur ein Bildschirm angeschlossen - nichts zu verschieben."
    if not (0 <= source < len(monitors) and 0 <= target < len(monitors)):
        return False, (f"Bildschirm nicht gefunden ({len(monitors)} vorhanden).")
    if not _kwin_dbus_available():
        return False, ("Fenster konnten nicht zwischen Bildschirmen verschoben werden "
                       "(KDE/KWin noetig).")
    source_geom = _monitor_geometry(monitors[source])
    target_geom = _monitor_geometry(monitors[target])
    body = (
        "var _sourceGeom = " + json.dumps(source_geom) + ";\n"
        "var _targetGeom = " + json.dumps(target_geom) + ";\n"
        "var _screens = workspace.screens || [];\n"
        "var _source = null, _target = null;\n"
        "for (var _si = 0; _si < _screens.length; _si++) {\n"
        "    var _g = _screens[_si].geometry;\n"
        "    if (!_g) { continue; }\n"
        "    if (Number(_g.x) === _sourceGeom[0] && Number(_g.y) === _sourceGeom[1]\n"
        "            && Number(_g.width) === _sourceGeom[2] && Number(_g.height) === _sourceGeom[3]) { _source = _screens[_si]; }\n"
        "    if (Number(_g.x) === _targetGeom[0] && Number(_g.y) === _targetGeom[1]\n"
        "            && Number(_g.width) === _targetGeom[2] && Number(_g.height) === _targetGeom[3]) { _target = _screens[_si]; }\n"
        "}\n"
        f"if (!_source && _screens.length > {source}) {{ _source = _screens[{source}]; }}\n"
        f"if (!_target && _screens.length > {target}) {{ _target = _screens[{target}]; }}\n"
        "if (!_source || !_target) { _jarvisReport(\"NO_SCREEN\"); return; }\n"
        "var _moved = 0;\n"
        "var _list = _jarvisWindows();\n"
        "for (var _wi = 0; _wi < _list.length; _wi++) {\n"
        "    var _w = _list[_wi];\n"
        "    try { if (!_w.normalWindow) { continue; } } catch (e0) { continue; }\n"
        "    var _out = _w.output;\n"
        "    if (!_out || !_out.geometry) { continue; }\n"
        "    var _og = _out.geometry;\n"
        "    if (Number(_og.x) !== _sourceGeom[0] || Number(_og.y) !== _sourceGeom[1]\n"
        "            || Number(_og.width) !== _sourceGeom[2] || Number(_og.height) !== _sourceGeom[3]) { continue; }\n"
        "    var _ok = false;\n"
        "    try { _w.output = _target; _ok = true; } catch (e1) {}\n"
        "    if (!_ok) { try { workspace.sendClientToScreen(_w, _target); _ok = true; } catch (e2) {} }\n"
        "    if (_ok) { _moved++; }\n"
        "}\n"
        "_jarvisReport(\"OK\\t\" + _moved + \"\\t\" + _jarvisClean(_target.name));\n"
    )
    report = _kwin_eval(body, timeout=2.0)
    if report is None:
        return False, ("Fenster konnten nicht zwischen Bildschirmen verschoben werden "
                       "(KWin antwortet nicht).")
    if report == "NO_SCREEN":
        return False, "Bildschirm konnte in KWin nicht gefunden werden."
    if report.startswith("ERROR:"):
        return False, ("Verschieben fehlgeschlagen: " + report[6:].strip())
    if report.startswith("OK"):
        parts = report.split("\t")
        moved = _first_int(parts[1]) if len(parts) > 1 else 0
        if moved <= 0:
            return False, f"Keine Fenster auf Bildschirm {source + 1} gefunden."
        return True, (f"{moved} Fenster von Bildschirm {source + 1} auf "
                      f"Bildschirm {target + 1} verschoben (KWin).")
    return False, f"Verschieben fehlgeschlagen: {report}"


def move_window_to_screen(title: str, index: int) -> Tuple[bool, str]:
    """Verschiebt ein Fenster auf einen bestimmten Bildschirm (0-basiert)."""
    fragment = str(title or "").strip()
    try:
        index = int(index)
    except (TypeError, ValueError):
        return False, "Bildschirm-Nummer muss eine Zahl sein."
    monitors = list_monitors()
    if index < 0 or index >= len(monitors):
        return False, (f"Bildschirm {index + 1} nicht gefunden "
                       f"({len(monitors)} vorhanden).")
    if not fragment:
        return False, "Kein Fenstertitel angegeben."
    if not _kwin_dbus_available():
        return False, "Fenster konnte nicht verschoben werden (KDE/KWin noetig)."
    geom = _monitor_geometry(monitors[index])
    body = (
        "var found = _jarvisFindWindow(" + _js_quote(fragment) + ");\n"
        "if (!found) { _jarvisReport(\"NOT_FOUND\"); return; }\n"
        + _kwin_pick_screen_js(geom, index)
        + "if (!_screen) { _jarvisReport(\"NO_SCREEN\"); return; }\n"
        "var target = found.win;\n"
        "var moved = false;\n"
        "try { target.output = _screen; moved = true; } catch (e1) {}\n"
        "if (!moved) { try { workspace.sendClientToScreen(target, _screen); moved = true; } catch (e2) {} }\n"
        "if (!moved) { _jarvisReport(\"ERROR:Bildschirmwechsel wird von KWin nicht unterstuetzt\"); return; }\n"
        "_jarvisReport([\"OK\", _jarvisClean(target.caption), _jarvisClean(_screen.name),\n"
        "    _jarvisClean(target.internalId)].join(\"\\t\"));\n"
    )
    report = _kwin_eval(body, timeout=2.0)
    if report is None:
        return False, f"Fenster '{fragment}' konnte nicht verschoben werden (KWin antwortet nicht)."
    if report == "NOT_FOUND":
        return False, f"Kein Fenster mit '{fragment}' gefunden."
    if report == "NO_SCREEN":
        return False, f"Bildschirm {index + 1} konnte in KWin nicht gefunden werden."
    if report.startswith("ERROR:"):
        return False, ("Verschieben fehlgeschlagen: " + report[6:].strip())
    if report.startswith("OK"):
        parts = report.split("\t")
        caption = parts[1] if len(parts) > 1 and parts[1] else fragment
        target_screen = parts[2] if len(parts) > 2 else ""
        target_id = parts[3] if len(parts) > 3 else ""
        probe = _kwin_probe_windows(timeout=1.5)
        if probe is not None and target_screen:
            for win in probe.get("windows", []):
                wid = str(win.get("internal_id") or "").strip().strip("{}")
                tid = str(target_id or "").strip().strip("{}")
                if (tid and wid == tid) or (not tid and win.get("caption") == caption):
                    if str(win.get("output") or "") == target_screen:
                        return True, (f"'{caption}' auf Bildschirm {index + 1} "
                                      f"verschoben (KWin).")
                    return False, (f"Fenster '{caption}' ist nicht auf Bildschirm {index + 1} "
                                   f"angekommen (aktuell: {win.get('output') or '?'}).")
        return True, f"'{caption}' auf Bildschirm {index + 1} verschoben (KWin)."
    return False, f"Fenster '{fragment}' konnte nicht verschoben werden: {report}"


def desktop_entry_command(entry: DesktopEntry) -> List[str]:
    """Startbefehl eines .desktop-Eintrags als Argumentliste (ohne Platzhalter)."""
    return _strip_field_codes(entry.exec_line)
