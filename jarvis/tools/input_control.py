"""Tastatur- und Maussteuerung ueber PyAutoGUI."""
from __future__ import annotations

import os
import shutil
import socket as _socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Optional, Tuple

try:
    import pyperclip
except Exception:  # Fehlt pyperclip, darf Jarvis trotzdem starten.
    class _ClipboardFallback:
        """Zwischenablage ueber wl-copy/xclip, falls pyperclip fehlt."""

        _COPY = (
            ["wl-copy"],
            ["xclip", "-selection", "clipboard"],
            ["xsel", "--clipboard", "--input"],
        )
        _PASTE = (
            ["wl-paste", "--no-newline"],
            ["xclip", "-selection", "clipboard", "-o"],
            ["xsel", "--clipboard", "--output"],
        )

        def paste(self) -> str:
            for command in self._PASTE:
                try:
                    result = subprocess.run(
                        command, capture_output=True, text=True, timeout=3
                    )
                except Exception:
                    continue
                if result.returncode == 0:
                    return result.stdout
            return ""

        def copy(self, text) -> None:
            data = str(text)
            for command in self._COPY:
                try:
                    result = subprocess.run(
                        command, input=data, text=True, timeout=3
                    )
                except Exception:
                    continue
                if result.returncode == 0:
                    return
            raise RuntimeError(
                "Zwischenablage nicht verfuegbar (pyperclip, wl-clipboard oder xclip fehlt)."
            )

    pyperclip = _ClipboardFallback()

from jarvis.utils.helpers import LazyModule

# pyautogui erst bei erster Nutzung laden (schnellerer App-Start).
pyautogui = LazyModule(
    "pyautogui",
    configure=lambda m: (setattr(m, "FAILSAFE", False),
                         setattr(m, "PAUSE", 0.02)),
)

VALID_BUTTONS = {"left", "right", "middle"}
MAX_TEXT_LEN = 5000

# Deutsche / umgangssprachliche Tastennamen -> pyautogui-Namen.
# Ohne Mapping schlaegt z.B. "Strg+Umschalt+E" oder "Bild auf" fehl,
# weil pyautogui KEYBOARD_KEYS nur englische Bezeichnungen kennt.
_KEY_ALIASES = {
    "strg": "ctrl", "steuerung": "ctrl", "control": "ctrl",
    "umschalt": "shift", "umschalttaste": "shift",
    "alternativ": "alt", "alttaste": "alt",
    "eingabetaste": "enter", "return": "enter", "enter": "enter",
    "rücktaste": "backspace", "ruecktaste": "backspace", "backspace": "backspace",
    "entfernen": "delete", "entf": "delete", "delete": "delete",
    "einfügen": "insert", "einfuegen": "insert", "insert": "insert",
    "pos1": "home", "anfang": "home", "home": "home",
    "ende": "end", "end": "end",
    "bild auf": "pageup", "seitenauf": "pageup", "page up": "pageup", "pageup": "pageup",
    "bild ab": "pagedown", "seiteab": "pagedown", "page down": "pagedown",
    "pagedown": "pagedown",
    "bildlauf auf": "pageup", "bildlauf ab": "pagedown",
    "esc": "escape", "escape": "escape",
    "tab": "tab", "tabulator": "tab",
    "leertaste": "space", "leer": "space", "space": "space",
    "feststelltaste": "capslock", "capslock": "capslock", "caps": "capslock",
    "hoch": "up", "oben": "up", "auf": "up", "pfeil hoch": "up", "up": "up",
    "runter": "down", "unten": "down", "ab": "down", "pfeil runter": "down",
    "down": "down",
    "links": "left", "pfeil links": "left", "left": "left",
    "rechts": "right", "pfeil rechts": "right", "right": "right",
    "druck": "printscreen", "print": "printscreen", "bildschirmtaste": "printscreen",
    "printscreen": "printscreen", "screenshot": "printscreen",
    "rollen": "scrolllock", "scroll": "scrolllock", "scrolllock": "scrolllock",
    "menü": "menu", "menue": "menu", "menu": "menu",
    # Rueckgaengig ist Strg+Z, nicht die einzelne Taste Z.
    "rückgängig": "ctrl+z", "rueckgaengig": "ctrl+z",
    "windows": "win", "windows-taste": "win", "windowstaste": "win",
    "super": "win", "cmd": "win", "command": "win", "meta": "win",
}
for _i in range(1, 13):
    _KEY_ALIASES[f"f{_i}"] = f"f{_i}"


def _normalize_key(part: str) -> str:
    """Uebersetzt einen Tastennamen (dt./engl.) in den pyautogui-Namen."""
    p = str(part or "").strip().lower()
    if not p:
        return p
    if p in _KEY_ALIASES:
        return _KEY_ALIASES[p]
    # Mehrwoerter synonym wie "bild auf" ohne Leerzeichen/Unterschied.
    compact = p.replace("_", " ").replace("-", " ")
    if compact in _KEY_ALIASES:
        return _KEY_ALIASES[compact]
    return p


# ---------------------------------------------------------------------------
# Wayland-Eingabe ueber ydotool
#
# pyautogui spricht nur X11/XWayland. Unter KDE Wayland bewegt das den echten
# Zeiger nicht (er bleibt auf einer Position stehen) und Tastendruecke kommen
# nicht im aktiven Wayland-Fenster an. ydotool schreibt ueber /dev/uinput in
# den Kernel und erreicht deshalb auch native Wayland-Fenster.
# ---------------------------------------------------------------------------
_ydotool_lock = threading.Lock()
_ydotool_state = {"socket": "", "proc": None, "flat": False,
                  "flat_path": "", "pos": None, "pos_seq": -1,
                  "pos_override": None}

# Logische Tasten -> Linux-Keycodes (KEY_*). QWERTZ: z liegt auf KEY_Y (21),
# y auf KEY_Z (44).
_YDOTOOL_KEYS = {
    "ctrl": 29, "control": 29, "leftctrl": 29,
    "shift": 42, "leftshift": 42,
    "alt": 56, "leftalt": 56, "option": 56,
    "win": 125, "winleft": 125, "super": 125, "meta": 125,
    "cmd": 125, "command": 125, "windows": 125,
    "enter": 28, "return": 28, "esc": 1, "escape": 1, "tab": 15,
    "backspace": 14, "delete": 111, "insert": 110,
    "home": 102, "end": 107, "pageup": 104, "pagedown": 109,
    "up": 103, "down": 108, "left": 105, "right": 106,
    "space": 57, "capslock": 58, "printscreen": 99, "scrolllock": 70,
    "pause": 119, "menu": 127,
    "minus": 12, "equal": 13, "leftbrace": 26, "rightbrace": 27,
    "semicolon": 39, "apostrophe": 40, "grave": 41, "backslash": 43,
    "comma": 51, "period": 52, "slash": 53,
    "volumeup": 115, "volumedown": 114, "volumemute": 113,
    "nexttrack": 163, "prevtrack": 165, "playpause": 164,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "z": 21,
    "u": 22, "i": 23, "o": 24, "p": 25,
    "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35,
    "j": 36, "k": 37, "l": 38,
    "y": 44, "x": 45, "c": 46, "v": 47, "b": 48, "n": 49, "m": 50,
    "1": 2, "2": 3, "3": 4, "4": 5, "5": 6,
    "6": 7, "7": 8, "8": 9, "9": 10, "0": 11,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64,
    "f7": 65, "f8": 66, "f9": 67, "f10": 68, "f11": 87, "f12": 88,
}


def _is_wayland_linux() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    return bool(os.environ.get("WAYLAND_DISPLAY")) or (
        str(os.environ.get("XDG_SESSION_TYPE", "")).strip().lower() == "wayland"
    )


def _use_ydotool() -> bool:
    return (_is_wayland_linux()
            and bool(shutil.which("ydotool") and shutil.which("ydotoold")))


def _ydotool_socket_path() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return os.path.join(base, "jarvis-ydotool.sock")


def _unix_socket_alive(path: str) -> bool:
    if not path or not os.path.exists(path):
        return False
    # ydotoold nutzt einen DGRAM-Socket (nicht STREAM); mit dem falschen Typ
    # schlaegt connect mit EPROTOTYPE fehl, obwohl der Daemon laeuft.
    sock = _socket.socket(_socket.AF_UNIX, _socket.SOCK_DGRAM)
    sock.settimeout(0.25)
    try:
        sock.connect(path)
        return True
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _ensure_ydotool() -> str:
    """Startet ydotoold bei Bedarf und liefert den Socket-Pfad."""
    with _ydotool_lock:
        sock = _ydotool_state.get("socket") or _ydotool_socket_path()
        if _unix_socket_alive(sock):
            _ydotool_state["socket"] = sock
            return sock
        # Alten, nicht mehr erreichbaren Socket nur entfernen, wenn er uns gehoert.
        try:
            if os.path.exists(sock) and os.stat(sock).st_uid == os.getuid():
                os.unlink(sock)
        except OSError:
            pass
        env = os.environ.copy()
        env["YDOTOOL_SOCKET"] = sock
        try:
            proc = subprocess.Popen(
                ["ydotoold", f"--socket-path={sock}", "--socket-perm=0600"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
            # Neuer Daemon = neues virtuelles Geraet in KWin: Flat-Profil
            # muss neu gesetzt werden, sobald das Geraet erscheint.
            _ydotool_state["flat"] = False
            _ydotool_state["flat_path"] = ""
            _ydotool_state["pos"] = None
            _ydotool_state["pos_seq"] = -1
            _ydotool_state["pos_override"] = None
            _ydotool_state.pop("boost_x", None)
            _ydotool_state.pop("boost_y", None)
        except Exception as exc:
            raise RuntimeError(
                f"Maus-/Tastatursteuerung unter Wayland nicht verfuegbar: ydotoold fehlt ({exc})."
            ) from exc
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if _unix_socket_alive(sock):
                _ydotool_state["socket"] = sock
                _ydotool_state["proc"] = proc
                return sock
            if proc.poll() is not None:
                break
            time.sleep(0.04)
        raise RuntimeError(
            "Maus-/Tastatursteuerung unter Wayland nicht verfuegbar: "
            "ydotoold startet nicht. Bitte Zugriff auf /dev/uinput pruefen."
        )


def _run_ydotool(args, timeout: float = 4.0) -> str:
    sock = _ensure_ydotool()
    env = os.environ.copy()
    env["YDOTOOL_SOCKET"] = sock
    try:
        res = subprocess.run(
            ["ydotool", *args], env=env, capture_output=True, text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("ydotool ist nicht installiert.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ydotool-Zeitueberschreitung.") from exc
    out = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
    low = out.lower()
    if (res.returncode != 0 or "failed to connect" in low
            or "permission denied" in low or "no such file" in low):
        raise RuntimeError(out or f"ydotool fehlgeschlagen (rc={res.returncode}).")
    return out


def _is_kde_wayland() -> bool:
    if not _is_wayland_linux():
        return False
    desktop = " ".join([
        str(os.environ.get("XDG_CURRENT_DESKTOP", "") or ""),
        str(os.environ.get("XDG_SESSION_DESKTOP", "") or ""),
        str(os.environ.get("KDE_FULL_SESSION", "") or ""),
    ]).lower()
    return "kde" in desktop


def _kwin_device_path() -> str:
    """D-Bus-Pfad des ydotoold-Virtuellzeigers in KWin (oder '')."""
    cached = _ydotool_state.get("flat_path") or ""
    if cached:
        return str(cached)
    try:
        import dbus
    except Exception:
        return ""
    try:
        bus = dbus.SessionBus()
    except Exception:
        return ""
    for index in range(0, 48):
        path = f"/org/kde/KWin/InputDevice/event{index}"
        try:
            name = str(bus.call_blocking(
                "org.kde.KWin", path, "org.freedesktop.DBus.Properties",
                "Get", "ss", ("org.kde.KWin.InputDevice", "name")) or "")
        except Exception:
            continue
        if "ydotool" in name.lower():
            _ydotool_state["flat_path"] = path
            return path
    return ""


def _ensure_ydotool_flat() -> bool:
    """Schaltet die Zeigerbeschleunigung NUR fuer den ydotool-Zeiger aus.

    KWin behandelt den virtuellen Zeiger sonst mit adaptiver Beschleunigung
    (Bewegungen kommen doppelt so weit an). Die Einstellung gilt nur zur
    Laufzeit fuer dieses virtuelle Geraet, nicht fuer die echte Maus.
    """
    if _ydotool_state.get("flat"):
        return True
    if not _is_kde_wayland():
        return False
    try:
        import dbus
        bus = dbus.SessionBus()
    except Exception:
        return False
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        path = _kwin_device_path()
        if not path:
            _ydotool_state["flat_path"] = ""
            time.sleep(0.05)
            continue
        try:
            obj = bus.get_object("org.kde.KWin", path)
            props = dbus.Interface(obj, "org.freedesktop.DBus.Properties")
            props.Set("org.kde.KWin.InputDevice",
                      "pointerAccelerationProfileFlat",
                      dbus.Boolean(True, variant_level=1))
            props.Set("org.kde.KWin.InputDevice", "pointerAcceleration",
                      dbus.Double(0.0, variant_level=1))
            _ydotool_state["flat"] = True
            return True
        except Exception:
            _ydotool_state["flat_path"] = ""
            time.sleep(0.08)
    return False


def _kwin_cursor_pos():
    """Echte Zeigerposition aus KWin (nur KDE Wayland) oder None.

    Solange KWin eine gerade gesendete relative Bewegung noch nicht bestaetigt
    hat, gilt die selbst berechnete Zielposition. Sobald KWin eine neue
    Position meldet (auch durch die echte Maus), gilt wieder der echte Wert.
    So gehen schnelle Touch-Bewegungen nicht verloren.
    """
    if not _is_kde_wayland():
        return None
    try:
        from jarvis.utils import kwin_cursor

        pos, seq = kwin_cursor.get_state()
        if pos is None:
            return None
        last_seq = _ydotool_state.get("pos_seq", -1)
        override = _ydotool_state.get("pos_override")
        if override is not None and seq == last_seq:
            return override
        _ydotool_state["pos_override"] = None
        _ydotool_state["pos_seq"] = seq
        pos = (int(pos[0]), int(pos[1]))
        _ydotool_state["pos"] = pos
        return pos
    except Exception:
        pass
    return None


def _kwin_relative_move_to(px: int, py: int, start) -> None:
    """Relative Bewegung mit geschlossener Korrektur ueber KWin-Position.

    KDEs optionale Randbarriere (Edge Barrier) verschluckt beim Ueberqueren
    einer Monitor-Grenze einen Teil der Bewegung. Deshalb wird nach jeder
    Bewegung die echte KWin-Position gelesen und bei Bedarf mit etwas
    Zusatzschub korrigiert, bis der Zielpunkt exakt erreicht ist.
    """
    cur = (int(start[0]), int(start[1]))
    last_seq = _ydotool_state.get("pos_seq", -1)
    try:
        from jarvis.utils import kwin_cursor
    except Exception:
        kwin_cursor = None
    for _attempt in range(5):
        rx = px - cur[0]
        ry = py - cur[1]
        if rx == 0 and ry == 0:
            break
        # Zusatzschub nur, wenn die letzte Bewegung in dieselbe Richtung
        # durch die Randbarriere teilweise verschluckt wurde.
        boost_x = _ydotool_state.pop("boost_x", 0)
        boost_y = _ydotool_state.pop("boost_y", 0)
        dx = rx + (boost_x if (rx and (rx > 0) == (boost_x > 0)) else 0)
        dy = ry + (boost_y if (ry and (ry > 0) == (boost_y > 0)) else 0)
        if dx == 0 and dy == 0:
            break
        before_seq = None
        if kwin_cursor is not None:
            try:
                _, before_seq = kwin_cursor.get_state()
            except Exception:
                before_seq = None
        _run_ydotool(["mousemove", "-x", str(dx), "-y", str(dy)])
        if before_seq is None:
            cur = (px, py)
            break
        actual = None
        new_seq = before_seq
        deadline = time.monotonic() + 0.15
        while time.monotonic() < deadline:
            pos, seq = kwin_cursor.get_state()
            if seq != before_seq and pos is not None:
                actual = (int(pos[0]), int(pos[1]))
                new_seq = seq
                break
            time.sleep(0.002)
        if actual is None:
            # Keine Bestaetigung (z.B. Skript startet gerade neu): Ziel merken.
            cur = (px, py)
            last_seq = before_seq
            break
        moved_x = actual[0] - cur[0]
        moved_y = actual[1] - cur[1]
        cur = actual
        last_seq = new_seq
        if cur == (px, py):
            break
        # Verlorene Strecke (Randbarriere) erkennen und fuer den naechsten
        # Versuch nur dann Zusatzschub vormerken, wenn der Rest in dieselbe
        # Richtung weitergeht (nicht beim Korrigieren eines Ueberschusses).
        lost_x = (abs(dx) - abs(moved_x)) if (
            dx and (moved_x == 0 or (moved_x > 0) == (dx > 0))) else 0
        lost_y = (abs(dy) - abs(moved_y)) if (
            dy and (moved_y == 0 or (moved_y > 0) == (dy > 0))) else 0
        if lost_x > 0 and (px - cur[0]) and (px - cur[0] > 0) == (dx > 0):
            _ydotool_state["boost_x"] = (1 if dx > 0 else -1) * 130
        if lost_y > 0 and (py - cur[1]) and (py - cur[1] > 0) == (dy > 0):
            _ydotool_state["boost_y"] = (1 if dy > 0 else -1) * 130
    _ydotool_state["pos"] = cur
    _ydotool_state["pos_seq"] = last_seq
    _ydotool_state["pos_override"] = cur if cur == (px, py) else None


def _ydotool_move_abs(x: float, y: float) -> None:
    """Bewegt den echten Zeiger auf Bildschirm-Pixel (x, y).

    Unter KDE Wayland ist ``ydotool mousemove --absolute`` unzuverlaessig
    (der Zeiger landet oft in der Ecke). Deshalb wird die echte Position aus
    KWin gelesen und die Differenz als relative Bewegung gesendet; der
    virtuelle Zeiger wird vorher auf lineare Uebersetzung gestellt.
    """
    left, top, width, height = _screen_geometry()
    max_x = max(1, width - 1)
    max_y = max(1, height - 1)
    px = max(left, min(int(round(float(x))), left + max_x))
    py = max(top, min(int(round(float(y))), top + max_y))

    if _is_kde_wayland():
        cur = _kwin_cursor_pos()
        if cur is not None:
            # Relativ + geschlossene Korrektur ueber die echte KWin-Position.
            # Auch ohne lineare Uebersetzung funktioniert die Korrektur; sie
            # ist nur etwas langsamer. --absolute ist unter KDE unzuverlaessig
            # und wurde frueher still als Erfolg gemeldet (falscher Ort).
            _ensure_ydotool_flat()
            if cur != (px, py):
                _kwin_relative_move_to(px, py, cur)
            return
        raise RuntimeError(
            "Mausposition nicht lesbar (KWin-Cursor nicht bereit) - "
            "absolute Bewegung waere unter KDE unzuverlaessig."
        )

    # Fallback nur fuer andere Desktops (nicht KDE Wayland): altes Verhalten.
    _ydotool_state.pop("boost_x", None)
    _ydotool_state.pop("boost_y", None)
    ax = int(round(px / max_x * 65535))
    ay = int(round(py / max_y * 65535))
    _run_ydotool(["mousemove", "--absolute", str(ax), str(ay)])
    _ydotool_state["pos"] = (px, py)
    _ydotool_state["pos_override"] = None


def _ydotool_key_events(codes: list) -> list:
    events = [f"{code}:1" for code in codes]
    events.extend(f"{code}:0" for code in reversed(codes))
    return events


def _ydotool_press(parts: list) -> None:
    codes = []
    for part in parts:
        code = _YDOTOOL_KEYS.get(part)
        if code is None and len(part) == 1:
            code = _YDOTOOL_KEYS.get(part.lower())
        if code is None:
            raise RuntimeError(f"Unbekannte Taste: {part}")
        codes.append(code)
    _run_ydotool(["key", *_ydotool_key_events(codes)])


def _wayland_clipboard_paste() -> str:
    if not shutil.which("wl-paste"):
        return ""
    try:
        res = subprocess.run(["wl-paste", "--no-newline"], capture_output=True,
                             text=True, timeout=3)
        return res.stdout if res.returncode == 0 else ""
    except Exception:
        return ""


def _wayland_clipboard_copy(text: str) -> bool:
    if not shutil.which("wl-copy"):
        return False
    try:
        subprocess.run(["wl-copy"], input=str(text), text=True, timeout=3,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except Exception:
        return False


def _ydotool_type_short(text: str) -> bool:
    """Tippt kurze reine ASCII-Texte direkt als Tasten (ohne Zwischenablage)."""
    events = []
    for ch in text:
        shifted = False
        key = ch
        if ch == " ":
            code = _YDOTOOL_KEYS["space"]
        elif ch.isalpha() and ch.isascii():
            shifted = ch.isupper()
            key = ch.lower()
            code = _YDOTOOL_KEYS.get(key)
        elif ch.isdigit():
            code = _YDOTOOL_KEYS.get(ch)
        else:
            return False
        if code is None:
            return False
        if shifted:
            events.append(f"{_YDOTOOL_KEYS['shift']}:1")
        events.extend(_ydotool_key_events([code]))
        if shifted:
            events.append(f"{_YDOTOOL_KEYS['shift']}:0")
    if not events:
        return False
    _run_ydotool(["key", *events])
    return True


def _screen_geometry() -> Tuple[int, int, int, int]:
    """Gesamte Desktop-Flaeche (left, top, width, height) ueber ALLE Monitore."""
    try:
        from jarvis.utils import platform_compat

        monitors = platform_compat.list_monitors()
        if monitors:
            left = min(int(m.get("left", 0)) for m in monitors)
            top = min(int(m.get("top", 0)) for m in monitors)
            right = max(int(m.get("left", 0)) + int(m.get("width", 0))
                        for m in monitors)
            bottom = max(int(m.get("top", 0)) + int(m.get("height", 0))
                         for m in monitors)
            if right > left and bottom > top:
                return left, top, right - left, bottom - top
    except Exception:
        pass
    try:
        size = pyautogui.size()
        return 0, 0, int(size.width), int(size.height)
    except Exception:
        return 0, 0, 1920, 1080


def _screen_size() -> Tuple[int, int]:
    _left, _top, width, height = _screen_geometry()
    return width, height


def _clamp_coord(x, y) -> Optional[Tuple[int, int]]:
    left, top, width, height = _screen_geometry()

    def clamp(value, minimum, maximum):
        return max(minimum, min(int(round(float(value))), maximum))

    try:
        return (clamp(x, left, left + width - 1),
                clamp(y, top, top + height - 1))
    except (TypeError, ValueError):
        return None


def type_text(text) -> Tuple[bool, str]:
    text = str(text if text is not None else "")
    if not text.strip():
        return False, "Kein Text zum Eingeben angegeben."
    text = text[:MAX_TEXT_LEN]
    if _use_ydotool():
        try:
            if (all(ord(ch) < 128 for ch in text) and len(text) <= 2
                    and _ydotool_type_short(text)):
                preview = text if len(text) <= 40 else text[:37] + "..."
                return True, f"Text wurde eingegeben: '{preview}'"
            saved = _wayland_clipboard_paste()
            if not _wayland_clipboard_copy(text):
                return False, ("Texteingabe fehlgeschlagen: wl-copy (wl-clipboard) "
                               "ist nicht verfuegbar.")
            _ydotool_press(["ctrl", "v"])
            time.sleep(0.25)
            try:
                if saved and saved != text:
                    _wayland_clipboard_copy(saved)
            except Exception:
                pass
            preview = text if len(text) <= 40 else text[:37] + "..."
            return True, f"Text wurde eingegeben: '{preview}'"
        except Exception as exc:
            return False, f"Texteingabe fehlgeschlagen: {exc}"
    try:
        ascii_only = all(ord(ch) < 128 for ch in text)
        if ascii_only and len(text) <= 2:
            # Einzelne Zeichen sofort tippen (Enter, Buchstaben ...)
            pyautogui.write(text, interval=0.01)
        else:
            # Alles ab 3 Zeichen (oder mit Sonderzeichen) sofort per
            # Zwischenablage einfuegen statt zeichenweise - deutlich schneller
            # und zuverlaessiger (auch Umlaute/emojis).
            saved = ""
            try:
                saved = pyperclip.paste()
            except Exception:
                pass
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.25)
            try:
                if saved:
                    pyperclip.copy(saved)
            except Exception:
                pass
        preview = text if len(text) <= 40 else text[:37] + "..."
        return True, f"Text wurde eingegeben: '{preview}'"
    except Exception as exc:
        return False, f"Texteingabe fehlgeschlagen: {exc}"


def press_key(combo) -> Tuple[bool, str]:
    combo = str(combo or "").strip().lower()
    parts = [p.strip() for p in combo.split("+") if p.strip()]
    if not parts:
        return False, "Keine Taste angegeben (z.B. 'enter' oder 'ctrl+s')."
    # Deutsche Namen uebersetzen (strg -> ctrl, ruecktaste -> backspace ...),
    # sonst schlagen alltaegliche Kombinationen fehl.
    # Ein Alias kann selbst eine Kombination sein (rueckgaengig -> ctrl+z).
    parts = [sub for p in parts for sub in _normalize_key(p).split("+") if sub]
    if _use_ydotool():
        unknown = [p for p in parts
                   if p not in _YDOTOOL_KEYS and p.lower() not in _YDOTOOL_KEYS]
        if unknown:
            return False, f"Unbekannte Taste(n): {', '.join(unknown)}"
        try:
            _ydotool_press(parts)
            return True, f"Tastenkombination '{combo}' wurde gesendet."
        except Exception as exc:
            return False, f"Tastendruck fehlgeschlagen: {exc}"
    valid_keys = set(pyautogui.KEYBOARD_KEYS)
    # Einzelne Zeichen (auch Umlaute) immer zulassen - die stecken in
    # KEYBOARD_KEYS nur teilweise drin, pyautogui kann sie trotzdem.
    def known(p: str) -> bool:
        if p in valid_keys:
            return True
        return len(p) == 1
    unknown = [p for p in parts if not known(p)]
    if unknown:
        return False, f"Unbekannte Taste(n): {', '.join(unknown)}"
    try:
        if len(parts) == 1:
            pyautogui.press(parts[0])
        else:
            pyautogui.hotkey(*parts)
        return True, f"Tastenkombination '{combo}' wurde gesendet."
    except Exception as exc:
        return False, f"Tastendruck fehlgeschlagen: {exc}"


def click_raw(x=None, y=None, button="left", clicks=1) -> Tuple[bool, str]:
    """Klick mit echten Bildschirm-Koordinaten (auch negativ bei Mehrschirm)."""
    button = str(button or "left").lower()
    if button not in VALID_BUTTONS:
        button = "left"
    try:
        clicks = max(1, min(int(clicks), 3))
    except (TypeError, ValueError):
        clicks = 1
    label = {"left": "Linksklick", "right": "Rechtsklick", "middle": "Mittelklick"}[button]
    plural = "" if clicks == 1 else f" x{clicks}"
    try:
        if _use_ydotool():
            if x is not None and y is not None:
                _ydotool_move_abs(x, y)
                time.sleep(0.03)
            code = {"left": "0xC0", "right": "0xC1", "middle": "0xC2"}[button]
            for i in range(clicks):
                _run_ydotool(["click", code])
                if i + 1 < clicks:
                    time.sleep(0.06)
            where = f"bei ({int(round(x))}, {int(round(y))})" if x is not None and y is not None else "an der aktuellen Position"
            return True, f"{label}{plural} {where} wurde ausgefuehrt."
        if x is not None and y is not None:
            pyautogui.click(x=int(round(x)), y=int(round(y)), clicks=clicks, button=button)
            where = f"bei ({int(round(x))}, {int(round(y))})"
        else:
            pyautogui.click(clicks=clicks, button=button)
            where = "an der aktuellen Position"
        return True, f"{label}{plural} {where} wurde ausgefuehrt."
    except Exception as exc:
        return False, f"Mausklick fehlgeschlagen: {exc}"


def click(x=None, y=None, button="left", clicks=1) -> Tuple[bool, str]:
    coords = _clamp_coord(x, y) if x is not None and y is not None else None
    if coords:
        return click_raw(coords[0], coords[1], button=button, clicks=clicks)
    return click_raw(None, None, button=button, clicks=clicks)


def move_mouse_raw(x, y) -> Tuple[bool, str]:
    """Bewegt die Maus auf Bildschirm-Koordinaten ohne Zuschneiden."""
    try:
        px, py = int(round(float(x))), int(round(float(y)))
    except (TypeError, ValueError):
        return False, "Ungueltige Koordinaten."
    try:
        if _use_ydotool():
            if _is_kde_wayland():
                # Neues ydotoold? Dann muss die Flat-Einstellung neu gesetzt werden.
                sock = _ensure_ydotool()
                if sock != _ydotool_state.get("socket"):
                    _ydotool_state["flat"] = False
            _ydotool_move_abs(px, py)
            return True, f"Maus wurde nach ({px}, {py}) bewegt."
        pyautogui.moveTo(px, py, duration=0.02)
        return True, f"Maus wurde nach ({px}, {py}) bewegt."
    except Exception as exc:
        return False, f"Mausbewegung fehlgeschlagen: {exc}"


def move_mouse(x, y) -> Tuple[bool, str]:
    coords = _clamp_coord(x, y)
    if coords is None:
        return False, "Ungueltige Koordinaten."
    try:
        if _use_ydotool():
            _ydotool_move_abs(coords[0], coords[1])
            return True, f"Maus wurde nach ({coords[0]}, {coords[1]}) bewegt."
        pyautogui.moveTo(coords[0], coords[1], duration=0.15)
        return True, f"Maus wurde nach ({coords[0]}, {coords[1]}) bewegt."
    except Exception as exc:
        return False, f"Mausbewegung fehlgeschlagen: {exc}"


_BUTTON_BASE = {"left": 0x00, "right": 0x01, "middle": 0x02}


def _button_name(button) -> str:
    value = str(button or "left").strip().lower()
    return value if value in _BUTTON_BASE else "left"


def mouse_down(button="left") -> Tuple[bool, str]:
    """Haelt eine Maustaste gedrueckt (fuer Halten und Ziehen)."""
    button = _button_name(button)
    label = {"left": "Links", "right": "Rechts", "middle": "Mittel"}[button]
    try:
        if _use_ydotool():
            code = f"0x{_BUTTON_BASE[button] | 0x40:02X}"
            _run_ydotool(["click", code])
        else:
            pyautogui.mouseDown(button=button)
        return True, f"{label}maustaste gedrueckt."
    except Exception as exc:
        return False, f"Maustaste druecken fehlgeschlagen: {exc}"


def mouse_up(button="left") -> Tuple[bool, str]:
    """Laesst eine gedrueckte Maustaste wieder los."""
    button = _button_name(button)
    label = {"left": "Links", "right": "Rechts", "middle": "Mittel"}[button]
    try:
        if _use_ydotool():
            code = f"0x{_BUTTON_BASE[button] | 0x80:02X}"
            _run_ydotool(["click", code])
        else:
            pyautogui.mouseUp(button=button)
        return True, f"{label}maustaste losgelassen."
    except Exception as exc:
        return False, f"Maustaste loslassen fehlgeschlagen: {exc}"


def key_down(combo) -> Tuple[bool, str]:
    """Haelt eine Taste oder Tastenkombination gedrueckt."""
    combo = str(combo or "").strip().lower()
    parts = [sub for p in combo.split("+") for sub in _normalize_key(p.strip()).split("+") if sub]
    if not parts:
        return False, "Keine Taste angegeben."
    if _use_ydotool():
        unknown = [p for p in parts
                   if p not in _YDOTOOL_KEYS and p.lower() not in _YDOTOOL_KEYS]
        if unknown:
            return False, f"Unbekannte Taste(n): {', '.join(unknown)}"
        try:
            events = [f"{_YDOTOOL_KEYS.get(p, _YDOTOOL_KEYS.get(p.lower()))}:1" for p in parts]
            _run_ydotool(["key", *events])
            return True, f"Taste(n) '{combo}' gedrueckt gehalten."
        except Exception as exc:
            return False, f"Taste halten fehlgeschlagen: {exc}"
    try:
        for part in parts:
            pyautogui.keyDown(part)
        return True, f"Taste(n) '{combo}' gedrueckt gehalten."
    except Exception as exc:
        return False, f"Taste halten fehlgeschlagen: {exc}"


def key_up(combo) -> Tuple[bool, str]:
    """Laesst gedrueckte Tasten wieder los."""
    combo = str(combo or "").strip().lower()
    parts = [sub for p in combo.split("+") for sub in _normalize_key(p.strip()).split("+") if sub]
    if not parts:
        return False, "Keine Taste angegeben."
    if _use_ydotool():
        unknown = [p for p in parts
                   if p not in _YDOTOOL_KEYS and p.lower() not in _YDOTOOL_KEYS]
        if unknown:
            return False, f"Unbekannte Taste(n): {', '.join(unknown)}"
        try:
            events = [f"{_YDOTOOL_KEYS.get(p, _YDOTOOL_KEYS.get(p.lower()))}:0" for p in reversed(parts)]
            _run_ydotool(["key", *events])
            return True, f"Taste(n) '{combo}' losgelassen."
        except Exception as exc:
            return False, f"Taste loslassen fehlgeschlagen: {exc}"
    try:
        for part in reversed(parts):
            pyautogui.keyUp(part)
        return True, f"Taste(n) '{combo}' losgelassen."
    except Exception as exc:
        return False, f"Taste loslassen fehlgeschlagen: {exc}"


def get_cursor_position() -> Optional[Tuple[int, int]]:
    """Aktuelle Mausposition in Bildschirm-Koordinaten (oder None)."""
    try:
        if _use_ydotool():
            pos = _kwin_cursor_pos()
            if pos is not None:
                return pos
            try:
                from jarvis.utils import kwin_cursor

                pos, _seq = kwin_cursor.get_state()
                if pos is not None:
                    return int(pos[0]), int(pos[1])
            except Exception:
                pass
            if _is_kde_wayland():
                # pyautogui liefert unter Wayland veraltete Koordinaten.
                return None
        pos = pyautogui.position()
        return int(pos.x), int(pos.y)
    except Exception:
        return None


def move_mouse_relative(dx, dy) -> Tuple[bool, str]:
    """Bewegt den Mauszeiger relativ um (dx, dy) Pixel."""
    try:
        ddx, ddy = int(round(float(dx))), int(round(float(dy)))
    except (TypeError, ValueError):
        return False, "Ungueltige relative Mausbewegung."
    if ddx == 0 and ddy == 0:
        return True, "Maus wurde nicht bewegt (0, 0)."
    try:
        if _use_ydotool():
            cur = _kwin_cursor_pos()
            if cur is not None:
                _ydotool_move_abs(cur[0] + ddx, cur[1] + ddy)
            else:
                _run_ydotool(["mousemove", "-x", str(ddx), "-y", str(ddy)])
            pos = get_cursor_position()
            where = f" (jetzt bei {pos[0]}, {pos[1]})" if pos else ""
            return True, f"Maus wurde um ({ddx}, {ddy}) Pixel bewegt{where}."
        cur = get_cursor_position() or (0, 0)
        pyautogui.moveTo(cur[0] + ddx, cur[1] + ddy, duration=0.15)
        return True, f"Maus wurde um ({ddx}, {ddy}) Pixel bewegt."
    except Exception as exc:
        return False, f"Mausbewegung fehlgeschlagen: {exc}"


def drag(x1, y1, x2, y2, button="left", duration=0.3) -> Tuple[bool, str]:
    """Zieht den Mauszeiger mit gedrueckter Taste von (x1,y1) nach (x2,y2)."""
    button = _button_name(button)
    try:
        sx, sy = int(round(float(x1))), int(round(float(y1)))
        ex, ey = int(round(float(x2))), int(round(float(y2)))
        dur = max(0.05, min(float(duration or 0.3), 5.0))
    except (TypeError, ValueError):
        return False, "Ungueltige Koordinaten fuer Ziehen."
    try:
        if _use_ydotool():
            _ydotool_move_abs(sx, sy)
            time.sleep(0.06)
            down_code = f"0x{_BUTTON_BASE[button] | 0x40:02X}"
            up_code = f"0x{_BUTTON_BASE[button] | 0x80:02X}"
            _run_ydotool(["click", down_code])
            time.sleep(0.06)
            steps = max(2, min(20, int(dur * 40)))
            try:
                for step in range(1, steps + 1):
                    factor = step / steps
                    _ydotool_move_abs(sx + (ex - sx) * factor,
                                      sy + (ey - sy) * factor)
                    time.sleep(dur / steps)
            finally:
                _run_ydotool(["click", up_code])
            return True, f"Maus von ({sx}, {sy}) nach ({ex}, {ey}) gezogen ({button})."
        pyautogui.moveTo(sx, sy)
        pyautogui.mouseDown(button=button)
        try:
            pyautogui.moveTo(ex, ey, duration=dur)
        finally:
            pyautogui.mouseUp(button=button)
        return True, f"Maus von ({sx}, {sy}) nach ({ex}, {ey}) gezogen ({button})."
    except Exception as exc:
        return False, f"Ziehen fehlgeschlagen: {exc}"


def warmup_pointer() -> bool:
    """Startet ydotoold und meldet den virtuellen Zeiger bei KWin an.

    Laeuft einmalig im Hintergrund beim Dienststart. Ohne Aufwaermen wird
    ydotoold erst bei der ersten Mausbewegung gestartet; KWin braucht dann
    teilweise fast eine Sekunde, bis das neue virtuelle Geraet Eingaben
    verarbeitet, und die ersten Bewegungen gehen verloren oder kommen zu
    spaet. Das Aufwaermen sendet eine Nullbewegung (bewegt den Zeiger nicht)
    und laedt das KWin-Cursor-Skript vorab.
    """
    try:
        if not _use_ydotool():
            return False
        _ensure_ydotool()
        if _is_kde_wayland():
            _ensure_ydotool_flat()
            try:
                from jarvis.utils import kwin_cursor

                kwin_cursor.start()
            except Exception:
                pass
        _run_ydotool(["mousemove", "-x", "0", "-y", "0"], timeout=2.0)
        return True
    except Exception as exc:
        try:
            from jarvis.utils.logger import log

            log.debug("Zeiger-Aufwaermen fehlgeschlagen: %s", exc)
        except Exception:
            pass
        return False


def scroll(amount, horizontal=0) -> Tuple[bool, str]:
    try:
        amount = max(-1200, min(int(float(amount)), 1200))
        horizontal = max(-1200, min(int(float(horizontal or 0)), 1200))
    except (TypeError, ValueError):
        return False, "Ungueltiger Scroll-Betrag."
    try:
        if _use_ydotool():
            if amount == 0 and horizontal == 0:
                return True, "Es wurde nicht gescrollt (0 Einheiten)."
            _run_ydotool(["mousemove", "--wheel", "-x", str(horizontal), "-y", str(amount)])
            if horizontal and not amount:
                direction = "nach rechts" if horizontal > 0 else "nach links"
                return True, f"Es wurde {direction} gescrollt ({abs(horizontal)} Einheiten)."
            direction = "nach oben" if amount > 0 else "nach unten"
            extra = f", waagerecht {horizontal}" if horizontal else ""
            return True, f"Es wurde {direction} gescrollt ({abs(amount)} Einheiten{extra})."
        pyautogui.scroll(amount)
        if horizontal:
            pyautogui.hscroll(horizontal)
        direction = "nach oben" if amount > 0 else "nach unten"
        return True, f"Es wurde {direction} gescrollt ({abs(amount)} Einheiten)."
    except Exception as exc:
        return False, f"Scrollen fehlgeschlagen: {exc}"
