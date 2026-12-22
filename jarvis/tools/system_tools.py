"""Systemsteuerung: Medien-Tasten, Fenster, Energie und Design.

Windows: pyautogui-Hotkeys und win32gui.
Linux (Nobara/CachyOS, Wayland *oder* X11): MPRIS fuer Medien, KWin-Skripte
bzw. xdotool/wmctrl fuer Fenster, ``systemctl``/``loginctl`` fuer Energie
und ``plasma-apply-*``/``gsettings`` fuer Design - gebuendelt in
``jarvis.utils.platform_compat``.
"""
from __future__ import annotations

import re
from typing import Callable, Optional, Tuple

from jarvis.utils import platform_compat

MEDIA_KEYS = {
    "play_pause": "playpause",
    "play": "play",
    "pause": "pause",
    "stop": "stop",
    "next": "nexttrack",
    "previous": "prevtrack",
    "volume_up": "volumeup",
    "volume_down": "volumedown",
    "mute": "volumemute",
}
# Spulen (forward/back) braucht Sonderbehandlung: Spielerfenster fokussieren
# + Shift+Pfeil (Spotify: 5 Sekunden pro Tastendruck).
SEEK_ACTIONS = ("forward", "back")
SEEK_STEP_SECONDS = 5
MEDIA_LABELS = {
    "play_pause": "Wiedergabe gestartet/pausiert",
    "play": "Wiedergabe gestartet",
    "pause": "Wiedergabe pausiert",
    "stop": "Wiedergabe gestoppt",
    "next": "Naechster Titel",
    "previous": "Vorheriger Titel",
    "forward": "Vorgespult",
    "back": "Zurueckgespult",
    "volume_up": "Lauter",
    "volume_down": "Leiser",
    "mute": "Stumm an/aus",
}

WINDOW_HOTKEYS = {
    "fullscreen": ("f11",),
    "maximize": ("win", "up"),
    "minimize": ("win", "down"),
    "switch_window": ("alt", "tab"),
    "close": ("alt", "f4"),
    "show_desktop": ("win", "d"),
}
WINDOW_LABELS = {
    "fullscreen": "Vollbild an/aus (F11)",
    "maximize": "Fenster maximiert",
    "minimize": "Fenster minimiert",
    "switch_window": "Fensterwechsel (Alt+Tab)",
    "close": "Aktives Fenster geschlossen",
    "show_desktop": "Desktop angezeigt",
}


def _change_volume(delta: int) -> Tuple[bool, str]:
    """Aendert die Systemlautstaerke relativ (Linux: pactl)."""
    ok, message = platform_compat.get_system_volume()
    match = re.search(r"(\d{1,3})\s*%", str(message or ""))
    if not ok or match is None:
        return False, f"Lautstaerke nicht lesbar: {message}"
    level = max(0, min(100, int(match.group(1)) + int(delta)))
    return platform_compat.set_system_volume(level)


def _toggle_mute() -> Tuple[bool, str]:
    """Schaltet den System-Ton stumm bzw. wieder an (Linux: pactl)."""
    _ok, message = platform_compat.get_system_volume()
    currently_muted = "stumm" in str(message or "").lower()
    return platform_compat.mute_system(not currently_muted)


def _press(keys: Tuple[str, ...]) -> None:
    import pyautogui

    pyautogui.FAILSAFE = False
    try:
        if len(keys) == 1:
            pyautogui.press(keys[0])
        else:
            pyautogui.hotkey(*keys)
    finally:
        pyautogui.FAILSAFE = True


def media_control(action: str, amount: int = 10) -> Tuple[bool, str]:
    action = str(action or "").strip().lower()
    if platform_compat.IS_LINUX:
        # Linux: echte Mediensteuerung ueber MPRIS und echte Systemlautstaerke
        # ueber pactl - keine simulierten Tastendruecke.
        try:
            amount = max(5, min(120, int(amount)))
        except (TypeError, ValueError):
            amount = 10
        step = max(2, amount // 2)
        if action in SEEK_ACTIONS:
            return platform_compat.media_seek(
                amount if action == "forward" else -amount)
        if action == "volume_up":
            return _change_volume(step)
        if action == "volume_down":
            return _change_volume(-step)
        if action == "mute":
            return _toggle_mute()
        if action in MEDIA_KEYS:
            ok, message = platform_compat.media_action(action)
            if ok:
                return True, MEDIA_LABELS[action] + "."
            return False, message
        return False, (
            f"Unbekannte Medien-Aktion '{action}'. "
            "Erlaubt: play_pause, play, pause, stop, next, previous, forward, back, "
            "volume_up, volume_down, mute."
        )
    if action in SEEK_ACTIONS:
        # Vorspulen/Zurueckspulen: Spieler (Spotify) in den Vordergrund,
        # dann Shift+Pfeil (Spotify springt ~5s pro Tastendruck).
        try:
            amount = max(5, min(120, int(amount)))
        except Exception:
            amount = 10
        try:
            focused, focus_msg = focus_window("Spotify")
        except Exception as exc:
            return False, f"Spulen fehlgeschlagen: {exc}"
        if not focused:
            return False, f"Spulen abgebrochen: {focus_msg}"
        try:
            import time

            import pyautogui

            presses = max(1, min(24, round(amount / SEEK_STEP_SECONDS)))
            key = "right" if action == "forward" else "left"
            pyautogui.FAILSAFE = False
            try:
                for _ in range(presses):
                    pyautogui.hotkey("shift", key)
                    time.sleep(0.04)
            finally:
                pyautogui.FAILSAFE = True
            sek = presses * SEEK_STEP_SECONDS
            return True, f"{MEDIA_LABELS[action]}: ca. {sek} Sekunden."
        except Exception as exc:
            return False, f"Spulen fehlgeschlagen: {exc}"
    if action not in MEDIA_KEYS:
        return False, (
            f"Unbekannte Medien-Aktion '{action}'. "
            "Erlaubt: play_pause, play, pause, stop, next, previous, forward, back, "
            "volume_up, volume_down, mute."
        )
    try:
        _press((MEDIA_KEYS[action],))
        return True, MEDIA_LABELS[action] + "."
    except Exception as exc:
        return False, f"Mediensteuerung fehlgeschlagen: {exc}"


def window_control(action: str) -> Tuple[bool, str]:
    action = str(action or "").strip().lower()
    if platform_compat.IS_LINUX:
        return platform_compat.window_control(action)
    if action not in WINDOW_HOTKEYS:
        return False, (
            f"Unbekannte Fenster-Aktion '{action}'. "
            "Erlaubt: fullscreen, maximize, minimize, restore, switch_window, close, show_desktop."
        )
    try:
        _press(WINDOW_HOTKEYS[action])
        return True, WINDOW_LABELS[action] + "."
    except Exception as exc:
        return False, f"Fenstersteuerung fehlgeschlagen: {exc}"


def close_all_apps() -> Tuple[bool, str]:
    """Schliesst ALLE sichtbaren App-Fenster - ausser Jarvis & System.

    Schickt WM_CLOSE (wie Alt+F4); Apps mit ungespeicherten Daten fragen
    selbst nach. Systemprozesse (Explorer, Taskleiste, Tray-Tools) und
    Jarvis selbst bleiben unberuehrt.
    """
    import os

    if platform_compat.IS_LINUX:
        return platform_compat.close_all_windows()

    import win32con
    import win32gui

    own_pid = os.getpid()
    behalten = (
        "jarvis", "program manager", "windows explorer", "explorer",
        "taskleiste", "taskbar", "start", "windows input experience",
        "microsoft text input", "einstellungen", "settings",
        "nvidia", "realtek", "audio", "twinkle tray", "medal",
        "discord",  # Discord separat ueber Preset-Schritte steuerbar
    )
    geschlossen = []
    fehler = 0

    def _enum(hwnd, _param):
        nonlocal fehler
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return
            _tid, pid = win32gui.GetWindowThreadProcessId(hwnd)
            if pid == own_pid:
                return
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return
            tl = title.lower()
            if any(b in tl for b in behalten):
                return
            # Nur echte Hauptfenster (keine Tooltips/Popups ohne Rahmen)
            from ctypes import windll
            if not windll.user32.GetWindowLongW(hwnd, -16) & 0x00C00000:  # WS_CAPTION
                return
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            geschlossen.append(title[:40])
        except Exception:
            fehler += 1

    try:
        win32gui.EnumWindows(_enum, None)
    except Exception as exc:
        return False, f"Fenster konnten nicht gezaehlt werden: {exc}"

    if not geschlossen:
        return True, "Keine schliessbaren App-Fenster gefunden."
    msg = f"{len(geschlossen)} Apps geschlossen"
    if fehler:
        msg += f" ({fehler} uebersprungen)"
    return True, msg + "."


def move_windows_to_monitor(von: int, nach: int) -> Tuple[bool, str]:
    """Verschiebt ALLE sichtbaren Fenster von Monitor <von> auf Monitor <nach>.

    Nummerierung wie ueblich: 1 = Hauptbildschirm (prim\u00e4r), 2 = zweiter ...
    """
    try:
        von_i = int(von)
        nach_i = int(nach)
    except Exception:
        return False, "Bitte Bildschirm-Nummern als Zahl angeben (1, 2, ...)."

    if platform_compat.IS_LINUX:
        monitors = platform_compat.list_monitors()
        if len(monitors) < 2:
            return False, "Es ist nur ein Bildschirm angeschlossen - nichts zu verschieben."
        if von_i == nach_i:
            return False, "Quelle und Ziel sind derselbe Bildschirm."
        if not 1 <= nach_i <= len(monitors):
            return False, f"Bildschirm {nach_i} nicht gefunden ({len(monitors)} vorhanden)."
        if not 1 <= von_i <= len(monitors):
            return False, f"Bildschirm {von_i} nicht gefunden ({len(monitors)} vorhanden)."
        return platform_compat.move_all_windows(von_i - 1, nach_i - 1)

    import win32gui

    monitors = _list_monitors()
    if len(monitors) < 2:
        return False, "Es ist nur ein Bildschirm angeschlossen - nichts zu verschieben."
    if von_i == nach_i:
        return False, "Quelle und Ziel sind derselbe Bildschirm."

    ziel = _monitor_by_ref(nach_i)
    quelle = _monitor_by_ref(von_i)
    if ziel is None:
        return False, f"Bildschirm {nach_i} nicht gefunden ({len(monitors)} vorhanden)."
    if quelle is None:
        return False, f"Bildschirm {von_i} nicht gefunden ({len(monitors)} vorhanden)."

    q_left, q_top, q_right, q_bottom = (quelle["left"], quelle["top"],
                                        quelle["left"] + quelle["width"],
                                        quelle["top"] + quelle["height"])

    verschoben = 0
    fehler = 0

    def _enum(hwnd, _param):
        nonlocal verschoben, fehler
        if not win32gui.IsWindowVisible(hwnd):
            return
        if win32gui.IsIconic(hwnd):          # minimiert: laesst sich nicht sauber setzen
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return
        try:
            left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        except Exception:
            return
        cx, cy = (left + right) // 2, (top + bottom) // 2
        # Fenster-Mittelpunkt auf Quellmonitor?
        if not (q_left <= cx < q_right and q_top <= cy < q_bottom):
            return
        try:
            w = max(200, right - left)
            h = max(150, bottom - top)
            nx = ziel["left"] + max(0, min(left - q_left, ziel["width"] - w))
            ny = ziel["top"] + max(0, min(top - q_top, ziel["height"] - h))
            import win32con
            win32gui.SetWindowPos(
                hwnd, 0, nx, ny, w, h,
                win32con.SWP_NOZORDER | win32con.SWP_NOACTIVATE)
            verschoben += 1
        except Exception:
            fehler += 1

    try:
        win32gui.EnumWindows(_enum, None)
    except Exception as exc:
        return False, f"Fenster konnten nicht gezaehlt werden: {exc}"

    if verschoben == 0 and fehler == 0:
        return True, (f"Auf Bildschirm {von_i} lagen keine verschiebbaren "
                      "Fenster - alles bleibt wo es ist.")
    msg = f"{verschoben} Fenster von Bildschirm {von_i} zu Bildschirm {nach_i} verschoben."
    if fehler:
        msg += f" ({fehler} konnten nicht verschoben werden.)"
    return True, msg


# ---------------------------------------------------------------------
# Fenster gezielt ansprechen: in den Vordergrund / auf einen Monitor ziehen
# ---------------------------------------------------------------------
def _list_monitors():
    if platform_compat.IS_LINUX:
        return platform_compat.list_monitors()
    import win32api

    monitors = []
    for hmon, _hdc, _rect in win32api.EnumDisplayMonitors():
        info = win32api.GetMonitorInfo(hmon)
        rect = info["Monitor"]
        monitors.append({
            "left": rect[0],
            "top": rect[1],
            "width": rect[2] - rect[0],
            "height": rect[3] - rect[1],
            "is_primary": bool(info["Flags"] & 1),
        })
    return monitors


_MONITOR_WORDS = {
    "eins": 1, "ein": 1, "erste": 1, "erster": 1, "ersten": 1, "erstem": 1,
    "first": 1, "primary": 1, "haupt": 1, "main": 1,
    "zwei": 2, "zweit": 2, "zweite": 2, "zweiter": 2, "zweiten": 2,
    "zweitem": 2, "second": 2, "secondary": 2, "sekundaer": 2, "sekundär": 2,
    "drei": 3, "dritt": 3, "dritte": 3, "dritter": 3, "dritten": 3,
    "drittem": 3, "third": 3,
    "vier": 4, "vierte": 4, "vierter": 4, "vierten": 4, "viertem": 4,
    "fourth": 4,
}


def _monitor_number(monitor) -> Optional[int]:
    """Wandelt '2', 'secondary', 'Bildschirm 2', 'zweiter Bildschirm' in 1-basiert um."""
    if monitor is None or isinstance(monitor, bool):
        return None
    if isinstance(monitor, int):
        return monitor if monitor >= 1 else None
    text = str(monitor).strip().lower()
    if not text:
        return None
    text = text.replace(".", " ")
    text = re.sub(r"\b(bildschirm|monitor|screen|display|schirm)(\d+)\b",
                  r"\1 \2", text)
    text = re.sub(r"\s+", " ", text).strip()
    if text.isdigit():
        number = int(text)
        return number if number >= 1 else None
    compact = re.sub(
        r"\b(?:bildschirm|monitor|screen|display|schirm|nummer|nr|der|die|das|"
        r"dem|den|auf|am|im|bitte)\b",
        " ", text,
    )
    compact = re.sub(r"\s+", " ", compact).strip()
    if compact.isdigit():
        number = int(compact)
        return number if number >= 1 else None
    match = re.match(r"^(\d+)(?:te|ter|ten|tem|tes)?$", compact)
    if match:
        number = int(match.group(1))
        return number if number >= 1 else None
    return _MONITOR_WORDS.get(compact)


def _monitor_error(monitor) -> str:
    return (
        f"Monitor '{monitor}' nicht gefunden. Angabe als '1'/'primary' "
        "oder '2'/'secondary' (meist 2 = zweiter Bildschirm)."
    )


def _platform_move_to_monitor(title: str, index: int) -> Tuple[bool, str]:
    """Ruft den KWin-/Plattform-Mover mit 0-basiertem Index auf."""
    mover = getattr(platform_compat, "move_window_to_monitor", None)
    if not callable(mover):
        mover = getattr(platform_compat, "move_window_to_screen", None)
    if not callable(mover):
        return False, "Fenster konnte nicht auf den Bildschirm verschoben werden."
    return mover(title, int(index))


def _monitor_by_ref(ref):
    monitors = _list_monitors()
    if not monitors:
        return None
    ordered = sorted(monitors, key=lambda m: (not m["is_primary"], m["left"]))
    number = _monitor_number(ref)
    if number is None:
        return None
    idx = number - 1
    if 0 <= idx < len(ordered):
        return ordered[idx]
    return None


def _find_window(title_fragment):
    if platform_compat.IS_LINUX:
        return []
    import win32gui

    frag = (title_fragment or "").lower().strip()
    matches = []

    def _enum(hwnd, _arg):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd) or ""
        if not title:
            return
        if frag and frag in title.lower():
            matches.append((hwnd, title))

    win32gui.EnumWindows(_enum, None)
    return matches


def _title_or_active(title: str) -> str:
    """Leerer Titel -> aktives Fenster (z.B. 'aus Vollbild raus')."""
    value = str(title or "").strip()
    if value:
        return value
    try:
        return str(platform_compat.active_window_title() or "").strip()
    except Exception:
        return ""


def focus_window(title: str, monitor=None, fullscreen=None) -> Tuple[bool, str]:
    """Holt ein Fenster in den Vordergrund und optional auf einen Bildschirm."""
    title = _title_or_active(title)
    if not title:
        return False, "Kein Fenstertitel angegeben und kein aktives Fenster gefunden."
    # "Spotify" meint auf Linux Spotube (falls dessen Fenster existiert).
    if (platform_compat.IS_LINUX and title.strip().lower() == "spotify"):
        try:
            if any("spotube" in str(w).lower()
                   for w in platform_compat.list_windows()):
                title = "Spotube"
        except Exception:
            pass
    ok, msg = _focus_window_basic(title, monitor)
    if ok and fullscreen is not None:
        state = "fullscreen_on" if bool(fullscreen) else "fullscreen_off"
        fs_ok, fs_msg = platform_compat.set_window_state(title, state)
        if not fs_ok:
            return False, f"{msg} Danach Vollbild fehlgeschlagen: {fs_msg}"
        suffix = "Und im Vollbild." if bool(fullscreen) else "Vollbild beendet."
        return True, f"{msg} {suffix}"
    return ok, msg


def _focus_window_basic(title: str, monitor=None) -> Tuple[bool, str]:
    """Holt ein Fenster anhand eines Titelteils in den Vordergrund.

    Optional wird das Fenster vorher auf den genannten Bildschirm verschoben
    (z.B. ``monitor='2'``, ``'secondary'`` oder ``'Bildschirm 2'``).
    """
    title = str(title or "").strip()
    if not title:
        return False, "Kein Fenstertitel angegeben."
    has_monitor = monitor is not None and str(monitor).strip() != ""

    if platform_compat.IS_LINUX:
        if not has_monitor:
            return platform_compat.focus_window(title)
        number = _monitor_number(monitor)
        if number is None:
            return False, _monitor_error(monitor)
        monitors = platform_compat.list_monitors()
        index = number - 1
        if not 0 <= index < len(monitors):
            return False, (
                f"Monitor '{monitor}' nicht gefunden. "
                f"{len(monitors)} Bildschirm(e) vorhanden."
            )
        moved, move_msg = _platform_move_to_monitor(title, index)
        if not moved:
            return False, move_msg
        ok, focus_msg = platform_compat.focus_window(title)
        if not ok:
            return False, focus_msg
        message = str(focus_msg or "").strip()
        if "vordergrund" not in message.lower():
            message = f"'{title}' wurde in den Vordergrund geholt."
        return True, f"{message} (Bildschirm {number})"

    if has_monitor:
        number = _monitor_number(monitor)
        if number is None:
            return False, _monitor_error(monitor)
        # Windows: vorhandene Verschiebe-Logik (inkl. Monitor-/Fensterprüfung)
        # nutzen und danach gezielt fokussieren.
        moved, move_msg = move_window_to_monitor(title, monitor)
        if not moved:
            return False, move_msg

    import win32con
    import win32gui

    matches = _find_window(title)
    if not matches:
        return False, f"Kein sichtbares Fenster mit '{title}' gefunden."
    hwnd, wtitle = matches[0]
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        try:
            win32gui.SetForegroundWindow(hwnd)
        finally:
            win32gui.BringWindowToTop(hwnd)
        suffix = f" (Bildschirm {number})" if has_monitor else ""
        return True, f"'{wtitle}' wurde in den Vordergrund geholt{suffix}."
    except Exception as exc:  # noqa: BLE001
        return False, f"Fenster konnte nicht in den Vordergrund geholt werden: {exc}"


def move_window_to_monitor(title: str, monitor, fullscreen=None) -> Tuple[bool, str]:
    """Verschiebt ein Fenster auf einen Bildschirm (1=Haupt, 2=zweiter)."""
    title = _title_or_active(title)
    if not title:
        return False, "Kein Fenstertitel angegeben und kein aktives Fenster gefunden."
    ok, msg = _move_window_to_monitor_basic(title, monitor)
    if ok and fullscreen is not None:
        state = "fullscreen_on" if bool(fullscreen) else "fullscreen_off"
        fs_ok, fs_msg = platform_compat.set_window_state(title, state)
        if not fs_ok:
            return False, f"{msg} Danach Vollbild fehlgeschlagen: {fs_msg}"
        suffix = "Und im Vollbild." if bool(fullscreen) else "Vollbild beendet."
        return True, f"{msg} {suffix}"
    return ok, msg


def _move_window_to_monitor_basic(title: str, monitor) -> Tuple[bool, str]:
    """Verschiebt ein Fenster auf einen bestimmten Bildschirm (1=primaer, 2=sekundaer)."""
    if platform_compat.IS_LINUX:
        number = _monitor_number(monitor)
        if number is None:
            return False, _monitor_error(monitor)
        monitors = platform_compat.list_monitors()
        index = number - 1
        if not 0 <= index < len(monitors):
            return False, (f"Monitor '{monitor}' nicht gefunden. "
                           f"{len(monitors)} Bildschirm(e) vorhanden.")
        return _platform_move_to_monitor(title, index)
    import win32con
    import win32gui

    mon = _monitor_by_ref(monitor)
    if mon is None:
        return False, _monitor_error(monitor)
    matches = _find_window(title)
    if not matches:
        return False, f"Kein sichtbares Fenster mit '{title}' gefunden."
    hwnd, wtitle = matches[0]
    try:
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        win32gui.SetWindowPos(
            hwnd, win32con.HWND_NOTOPMOST,
            mon["left"] + 30, mon["top"] + 30, 0, 0,
            win32con.SWP_NOSIZE | win32con.SWP_NOZORDER | win32con.SWP_SHOWWINDOW,
        )
        win32gui.UpdateWindow(hwnd)
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass  # Fokuswechsel ist optional; das Verschieben war erfolgreich.
        return True, (
            f"'{wtitle}' wurde auf Bildschirm {monitor} verschoben "
            f"(Position {left}x{top}, Groesse {right-left}x{bottom-top})."
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"Fenster konnte nicht verschoben werden: {exc}"


def _set_window_state(title: str, state_const: int, label: str) -> Tuple[bool, str]:
    """Setzt einen Fensterzustand (maximiert/minimiert/wiederhergestellt)."""
    import win32con
    import win32gui

    matches = _find_window(title)
    if not matches:
        return False, f"Kein sichtbares Fenster mit '{title}' gefunden."
    hwnd, wtitle = matches[0]
    try:
        win32gui.ShowWindow(hwnd, state_const)
        if state_const == win32con.SW_RESTORE:
            win32gui.SetForegroundWindow(hwnd)
        return True, f"'{wtitle}' {label}."
    except Exception as exc:  # noqa: BLE001
        return False, f"Fenster konnte nicht {label}: {exc}"


def maximize_window(title: str = "") -> Tuple[bool, str]:
    """Maximiert ein Fenster (Titelteil); leer = aktives Fenster."""
    title = str(title or "").strip()
    if not title:
        return window_control("maximize")
    if platform_compat.IS_LINUX:
        return platform_compat.set_window_state(title, "maximized")
    import win32con

    return _set_window_state(title, win32con.SW_MAXIMIZE, "wurde maximiert")


def minimize_window(title: str = "") -> Tuple[bool, str]:
    """Minimiert ein Fenster (Titelteil); leer = aktives Fenster."""
    title = str(title or "").strip()
    if not title:
        return window_control("minimize")
    if platform_compat.IS_LINUX:
        return platform_compat.set_window_state(title, "minimized")
    import win32con

    return _set_window_state(title, win32con.SW_MINIMIZE, "wurde minimiert")


def restore_window(title: str = "") -> Tuple[bool, str]:
    """Stellt ein Fenster wieder her (Titelteil); leer = aktives Fenster."""
    title = str(title or "").strip()
    if not title:
        return window_control("restore")
    if platform_compat.IS_LINUX:
        return platform_compat.set_window_state(title, "normal")
    import win32con

    return _set_window_state(title, win32con.SW_RESTORE, "wurde wiederhergestellt")


def move_resize_window(title: str, x=None, y=None, width=None, height=None) -> Tuple[bool, str]:
    """Verschiebt und/oder veraendert die Groesse eines Fensters (Titelteil)."""
    if platform_compat.IS_LINUX:
        return platform_compat.move_resize_window(
            title, x=x, y=y, width=width, height=height)
    return False, "Verschieben/Groesse aendern wird unter Windows nicht unterstuetzt."


def run_command(command: str, timeout: int = 30) -> Tuple[bool, str]:
    """Fuehrt einen Systembefehl (Shell) aus und liefert Ausgabe + Exit-Code.

    Der Aufruf ist absichtlich durch das Bestaetigungs-System (Tier 3, risky)
    geschuetzt; diese Funktion selbst fuehrt den Befehl ohne Rueckfrage aus.
    """
    import os
    import subprocess

    text = str(command or "").strip()
    if not text:
        return False, "Kein Befehl angegeben."
    try:
        secs = max(1, min(120, int(timeout)))
    except (TypeError, ValueError):
        secs = 30
    try:
        if platform_compat.IS_WINDOWS:
            argv = ["cmd", "/c", text]
        else:
            argv = ["bash", "-lc", text]
        result = subprocess.run(
            argv,
            cwd=os.path.expanduser("~"),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=secs,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"Befehl hat nach {secs} s nicht geantwortet und wurde abgebrochen."
    except FileNotFoundError as exc:
        return False, f"Shell nicht gefunden: {exc}"
    except Exception as exc:  # noqa: BLE001
        return False, f"Befehl konnte nicht ausgefuehrt werden: {exc}"
    out = (result.stdout or "").strip()
    err = (result.stderr or "").strip()
    parts = []
    if out:
        parts.append(out)
    if err:
        parts.append("[stderr]\n" + err)
    body = "\n".join(parts).strip() or "(keine Ausgabe)"
    if len(body) > 4000:
        body = body[:4000].rstrip() + "\n[... Ausgabe gekuerzt ...]"
    ok = result.returncode == 0
    label = "Befehl ausgefuehrt" if ok else "Befehl fehlgeschlagen"
    return ok, f"{label} (Exit-Code {result.returncode}):\n{body}"


def media_seek(seconds: float = 5) -> Tuple[bool, str]:
    """Spult Medien vor/zurueck (ca. 5 s pro Schritt). Positiv = vor,
    negativ = zurueck. Funktioniert mit YouTube und vielen Videoprodukten."""
    try:
        secs = float(seconds)
    except (TypeError, ValueError):
        return False, "Sekunden muss eine Zahl sein (positiv = vor, negativ = zurueck)."
    if platform_compat.IS_LINUX:
        return platform_compat.media_seek(secs)
    try:
        import pyautogui
    except Exception as exc:  # noqa: BLE001
        return False, f"Medien-Steuerung nicht verfuegbar: {exc}"
    if secs == 0:
        return False, "Bitte eine Sekundenzahl angeben (positiv = vor, negativ = zurueck)."
    steps = max(1, min(60, int(round(abs(secs) / 5))))
    key = "right" if secs > 0 else "left"
    try:
        import os

        import win32gui
        import win32process

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return False, "Spulen abgebrochen: Kein aktives Fenster gefunden."
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid == os.getpid():
            return False, (
                "Spulen abgebrochen: Das Jarvis-Fenster ist aktiv. "
                "Bitte zuerst das Player- oder Browserfenster anklicken."
            )
    except Exception as exc:
        return False, f"Spulen abgebrochen: Fokus konnte nicht geprueft werden ({exc})"
    try:
        pyautogui.FAILSAFE = False
        try:
            for _ in range(steps):
                pyautogui.press(key)
        finally:
            pyautogui.FAILSAFE = True
        direction = "vor" if secs > 0 else "zurueck"
        return True, f"Medien {direction} gespult (~{steps * 5} s ueber {steps} Schritt)."
    except Exception as exc:  # noqa: BLE001
        return False, f"Spulen fehlgeschlagen: {exc}"


# ---------------------------------------------------------------------
# Coole Zusatz-Features: Status, Strom, Design, Audio, Fenster, Utils
# ---------------------------------------------------------------------
def system_info() -> Tuple[bool, str]:
    """Liefert den kompletten PC-Stand: OS, CPU, GPU, RAM, Datentraeger, Laufzeit.

    Bewusst immer ALLES, nicht nur den erfragten Wert: wer nach der CPU
    fragt, will in der Praxis auch Grafik, Speicher und Platte sehen. Ein
    zweiter Aufruf fuer jede Teilfrage waere nur laestig und langsam.
    """
    import datetime
    import os
    import platform
    import psutil
    import socket
    import time

    from jarvis.tools import hardware

    try:
        parts = []
        parts.append(
            f"Betriebssystem: {platform.system()} {platform.release()} "
            f"({platform.version()})"
        )
        try:
            user = os.getlogin()
        except OSError:
            user = (os.environ.get("USERNAME") or os.environ.get("USER")
                    or "unbekannt")
        parts.append(f"Rechner: {socket.gethostname()} | Benutzer: {user}")

        # ---- CPU -------------------------------------------------
        physical = psutil.cpu_count(logical=False) or 0
        logical = psutil.cpu_count(logical=True) or 0
        load = psutil.cpu_percent(interval=0.4)
        cpu = f"CPU: {hardware.cpu_name()}"
        if physical:
            cpu += f" ({physical} Kerne / {logical} Threads)"
        else:
            cpu += f" ({logical} Threads)"
        try:
            freq = psutil.cpu_freq()
            if freq and freq.current:
                cpu += f" | {freq.current / 1000:.1f} GHz"
        except Exception:
            pass
        cpu += f" | Auslastung {load:.0f} %"
        temp = hardware.cpu_temperature()
        if temp is not None:
            cpu += f" | {temp:.0f} Grad"
        parts.append(cpu)

        # ---- GPU -------------------------------------------------
        for card in hardware.gpus():
            gpu = f"GPU: {card.name}"
            if card.util is not None:
                gpu += f" | Auslastung {card.util} %"
            if card.mem_used_mb and card.mem_total_mb:
                gpu += (f" | VRAM {card.mem_used_mb / 1024:.1f} / "
                        f"{card.mem_total_mb / 1024:.1f} GB")
            if card.temp_c is not None:
                gpu += f" | {card.temp_c} Grad"
            parts.append(gpu)

        # ---- RAM / Auslagerung -----------------------------------
        vm = psutil.virtual_memory()
        gb = 1024 ** 3
        ram = (f"RAM: {vm.used / gb:.1f} von {vm.total / gb:.1f} GB "
               f"({vm.percent:.0f} %)")
        swap = psutil.swap_memory()
        if swap.total:
            ram += f" | Auslagerung {swap.used / gb:.1f} / {swap.total / gb:.1f} GB"
        parts.append(ram)

        # ---- Datentraeger ----------------------------------------
        for device, used, free, total in hardware.drives():
            percent = (used / total * 100) if total else 0
            parts.append(
                f"Datentraeger {device}: {used:.0f} GB belegt, "
                f"{free:.0f} GB frei von {total:.0f} GB ({percent:.0f} %)"
            )

        # ---- Akku (nur wenn vorhanden) ---------------------------
        try:
            battery = psutil.sensors_battery()
        except Exception:
            battery = None
        if battery is not None:
            state = "laedt" if battery.power_plugged else "entlaedt"
            parts.append(f"Akku: {battery.percent:.0f} % ({state})")

        up = datetime.timedelta(seconds=int(time.time() - psutil.boot_time()))
        parts.append(f"Laufzeit: {up}")
        return True, "\n".join(parts)
    except Exception as exc:  # noqa: BLE001
        return False, f"Systeminfo nicht verfuegbar: {exc}"


def battery_status() -> Tuple[bool, str]:
    try:
        import psutil

        bat = psutil.sensors_battery()
        if bat is None:
            return True, "Dieser PC hat keinen Akku."
        state = "laedt" if bat.power_plugged else "entlaedt"
        plug = " (Netz angeschlossen)" if bat.power_plugged else ""
        return True, f"Akku: {bat.percent:.0f}% - {state}{plug}"
    except Exception as exc:  # noqa: BLE001
        return False, f"Akku-Status nicht verfuegbar: {exc}"


def get_clock() -> Tuple[bool, str]:
    import datetime

    wd = ["Montag", "Dienstag", "Mittwoch", "Donnerstag",
          "Freitag", "Samstag", "Sonntag"]
    now = datetime.datetime.now()
    return True, (
        f"Es ist {now:%H:%M} Uhr am {wd[now.weekday()]}, "
        f"{now.day}.{now.month}.{now.year}."
    )


def lock_computer() -> Tuple[bool, str]:
    if platform_compat.IS_LINUX:
        return platform_compat.lock_screen()
    try:
        import ctypes

        if not ctypes.windll.user32.LockWorkStation():
            return False, "PC konnte nicht gesperrt werden."
        return True, "PC wurde gesperrt."
    except Exception as exc:  # noqa: BLE001
        return False, f"Sperren fehlgeschlagen: {exc}"


def power_action(action: str, delay_min: int = 0) -> Tuple[bool, str]:
    import subprocess

    a = str(action or "").strip().lower()
    mapping = {
        "sleep": "Energiesparmodus",
        "standby": "Energiesparmodus",
        "hibernate": "Ruhezustand",
        "restart": "neu gestartet",
        "reboot": "neu gestartet",
        "shutdown": "heruntergefahren",
        "logoff": "abgemeldet",
        "signout": "abgemeldet",
    }
    if a not in mapping:
        return False, (
            "Unbekannte Aktion. Erlaubt: sleep, hibernate, restart, "
            "shutdown, logoff."
        )
    label = mapping[a]

    if platform_compat.IS_LINUX:
        # systemctl/loginctl bzw. 'shutdown -h +N' fuer den Timer.
        return platform_compat.power_action(a, delay_min)

    # Verzoegerung: explizit uebergeben, sonst Standard aus der Config.
    if delay_min is None:
        delay_min = 0
    try:
        delay_min = int(round(float(delay_min)))
    except (TypeError, ValueError):
        delay_min = 0
    if delay_min <= 0:
        # Standard aus Config holen (0 = sofort).
        try:
            from jarvis.config.settings import Settings
            delay_min = int(getattr(Settings.load(), "shutdown_delay_min", 0) or 0)
        except Exception:
            delay_min = 0

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    def _run_shutdown(args):
        try:
            res = subprocess.run(["shutdown", *args], capture_output=True,
                                 text=True, errors="replace", timeout=15,
                                 creationflags=flags)
        except Exception as exc:
            return False, f"Shutdown-Befehl nicht ausfuehrbar: {exc}"
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()
            return False, f"Shutdown-Befehl fehlgeschlagen: {detail or res.returncode}"
        return True, ""

    def _set_suspend_state(hibernate: bool) -> Tuple[bool, str]:
        import ctypes

        powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
        powrprof.SetSuspendState.restype = ctypes.c_ubyte
        if not powrprof.SetSuspendState(hibernate, True, False):
            err = ctypes.get_last_error()
            name = "Ruhezustand" if hibernate else "Energiesparmodus"
            return False, f"{name} fehlgeschlagen (Windows-Fehler {err})."
        return True, ""

    try:
        if a in ("sleep", "standby"):
            if delay_min > 0:
                return False, (
                    "Energiesparmodus kann nicht verzoegert werden "
                    "(nur Herunterfahren/Neustart unterstuetzen einen Timer)."
                )
            ok, err = _set_suspend_state(False)
            if not ok:
                return False, err
            return True, "PC geht in den Energiesparmodus."
        if a == "hibernate":
            if delay_min > 0:
                return False, (
                    "Ruhezustand kann nicht verzoegert werden "
                    "(nur Herunterfahren/Neustart unterstuetzen einen Timer)."
                )
            ok, err = _set_suspend_state(True)
            if not ok:
                return False, err
            return True, "PC geht in den Ruhezustand."
        if a in ("logoff", "signout"):
            if delay_min > 0:
                return False, (
                    "Abmelden kann nicht verzoegert werden "
                    "(nur Herunterfahren/Neustart unterstuetzen einen Timer)."
                )
            ok, err = _run_shutdown(["/l"])
            if not ok:
                return False, err
            return True, "Abmeldung wird ausgefuehrt."
        # shutdown / restart mit Timer
        flag = "/r" if a in ("restart", "reboot") else "/s"
        if delay_min > 0:
            delay_sec = max(1, min(delay_min * 60, 31536000))
            ok, err = _run_shutdown([flag, "/t", str(delay_sec)])
            if not ok:
                return False, err
            return True, (
                f"PC wird in {delay_min} Min. {label} (Timer gestartet). "
                "Mit 'starte den Timer ab' oder 'breche das Herunterfahren ab' "
                "kannst du es stoppen."
            )
        ok, err = _run_shutdown([flag, "/t", "0"])
        if not ok:
            return False, err
        return True, f"PC wird {label}."
    except Exception as exc:  # noqa: BLE001
        return False, f"Aktion fehlgeschlagen: {exc}"


def _process_alive(name: str) -> bool:
    try:
        import psutil
    except Exception:
        return False
    wanted = str(name or "").strip().lower()
    for proc in psutil.process_iter(["name"]):
        try:
            if (proc.info.get("name") or "").strip().lower() == wanted:
                return True
        except Exception:
            continue
    return False


def set_theme(mode: str) -> Tuple[bool, str]:
    m = str(mode or "").strip().lower()
    if m not in ("light", "hell", "dark", "dunkel"):
        return False, "Modus muss 'light'/'hell' oder 'dark'/'dunkel' sein."
    dark = m in ("dark", "dunkel")
    if platform_compat.IS_LINUX:
        return platform_compat.set_system_theme(dark)
    try:
        import subprocess
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            0, winreg.KEY_SET_VALUE,
        )
        winreg.SetValueEx(key, "AppsUseLightTheme", 0, winreg.REG_DWORD, 0 if dark else 1)
        winreg.SetValueEx(key, "SystemUsesLightTheme", 0, winreg.REG_DWORD, 0 if dark else 1)
        winreg.CloseKey(key)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        kill = subprocess.run(["taskkill", "/f", "/im", "explorer.exe"],
                              capture_output=True, text=True, errors="replace",
                              timeout=10, creationflags=flags, close_fds=True)
        if kill.returncode != 0 and _process_alive("explorer.exe"):
            detail = (kill.stderr or kill.stdout or "").strip()
            return False, f"Explorer konnte nicht beendet werden: {detail or kill.returncode}"
        subprocess.run(["explorer.exe"], capture_output=True, timeout=10,
                       creationflags=flags, close_fds=True)
        return True, f"Windows-Design auf {'Dunkel' if dark else 'Hell'} umgestellt."
    except Exception as exc:  # noqa: BLE001
        return False, f"Design konnte nicht geaendert werden: {exc}"


def set_wallpaper(path: str) -> Tuple[bool, str]:
    import os

    raw = str(path or "").strip().strip('"')
    if not raw:
        return False, "Kein Bildpfad angegeben."
    p = os.path.abspath(os.path.expandvars(os.path.expanduser(raw)))
    if not os.path.isfile(p):
        return False, f"Datei nicht gefunden: {p}"
    if platform_compat.IS_LINUX:
        return platform_compat.set_wallpaper(p)
    try:
        import ctypes

        if not ctypes.windll.user32.SystemParametersInfoW(20, 0, p, 3):
            return False, "Hintergrundbild konnte nicht gesetzt werden."
        return True, f"Hintergrundbild auf '{os.path.basename(p)}' gesetzt."
    except Exception as exc:  # noqa: BLE001
        return False, f"Hintergrundbild fehlgeschlagen: {exc}"


def set_microphone_mute(state: str) -> Tuple[bool, str]:
    s = str(state or "").strip().lower()
    if s not in ("on", "off", "an", "aus", "true", "false"):
        return False, "State: 'on'/'an' (stumm) oder 'off'/'aus' (Ton an)."
    mute = s in ("on", "an", "true")
    if platform_compat.IS_LINUX:
        return platform_compat.set_microphone_mute(mute)
    try:
        from pycaw.pycaw import AudioUtilities

        device = AudioUtilities.GetMicrophone()
        if device is None:
            return False, "Kein Mikrofon gefunden."
        device.SetMute(mute, None)
        return True, f"Mikrofon ist jetzt {'stumm' if mute else 'aktiv'}."
    except Exception as exc:  # noqa: BLE001
        return False, f"Mikrofon konnte nicht geschaltet werden: {exc}"


def close_window(title: str = "") -> Tuple[bool, str]:
    title = str(title or "").strip()
    if not title:
        return window_control("close")
    if platform_compat.IS_LINUX:
        return platform_compat.close_window(title)
    import win32con
    import win32gui

    matches = _find_window(title)
    if not matches:
        return False, f"Kein sichtbares Fenster mit '{title}' gefunden."
    hwnd, wtitle = matches[0]
    try:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        return True, f"'{wtitle}' wird geschlossen."
    except Exception as exc:  # noqa: BLE001
        return False, f"Fenster konnte nicht geschlossen werden: {exc}"


def list_monitors() -> Tuple[bool, str]:
    """Listet alle Bildschirme mit Nummer, Groesse, Position und Fenstern."""
    if platform_compat.IS_LINUX:
        monitors = platform_compat.list_monitors()
    else:
        try:
            monitors = _list_monitors()
        except Exception as exc:  # noqa: BLE001
            return False, f"Bildschirme konnten nicht gelesen werden: {exc}"
    if not monitors:
        return False, "Keine Bildschirme gefunden."
    ordered = sorted(
        monitors,
        key=lambda m: (not bool(m.get("is_primary")),
                       int(m.get("left", 0)), int(m.get("top", 0))),
    )
    by_output: dict[str, list[str]] = {}
    active_output = ""
    if platform_compat.IS_LINUX:
        probe = getattr(platform_compat, "_kwin_probe_windows", lambda: None)()
        if probe:
            for win in probe.get("windows") or []:
                out = str(win.get("output") or "")
                cap = str(win.get("caption") or "").strip()
                if out and cap:
                    by_output.setdefault(out, []).append(cap)
                if win.get("active") and out:
                    active_output = out
    lines = [f"Bildschirme ({len(ordered)} gefunden; 1 = Hauptbildschirm):"]
    for idx, mon in enumerate(ordered, 1):
        width = int(mon.get("width", 0))
        height = int(mon.get("height", 0))
        left = int(mon.get("left", 0))
        top = int(mon.get("top", 0))
        name = str(mon.get("name") or f"Monitor {idx}")
        tag = " - Hauptbildschirm" if mon.get("is_primary") else ""
        lines.append(f"{idx}. {name}: {width}x{height} bei "
                     f"({left},{top}){tag}")
        windows = by_output.get(name) or []
        if windows:
            shown = "; ".join(w[:60] for w in windows[:6])
            more = f" (+{len(windows) - 6} weitere)" if len(windows) > 6 else ""
            lines.append(f"   Fenster: {shown}{more}")
    active_title = platform_compat.active_window_title()
    if active_title:
        for idx, mon in enumerate(ordered, 1):
            if active_output and str(mon.get("name") or "") == active_output:
                lines.append(f"Aktives Fenster: '{active_title}' (Bildschirm {idx})")
                break
        else:
            lines.append(f"Aktives Fenster: '{active_title}'")
    return True, "\n".join(lines)


def list_windows() -> Tuple[bool, str]:
    if platform_compat.IS_LINUX:
        titles = platform_compat.list_windows()
        if not titles:
            ok, hint = platform_compat.windows_available()
            if not ok:
                return False, hint
            return True, "(keine Fenster gefunden)"
        shown = titles[:40]
        more = "" if len(titles) <= 40 else f"\n... und {len(titles) - 40} weitere"
        return True, "Sichtbare Fenster:\n" + "\n".join(f"- {t}" for t in shown) + more
    import win32gui

    titles: list = []

    def _enum(hwnd, _arg):
        if win32gui.IsWindowVisible(hwnd):
            t = (win32gui.GetWindowText(hwnd) or "").strip()
            if t:
                titles.append(t)

    win32gui.EnumWindows(_enum, None)
    if not titles:
        return True, "(keine Fenster gefunden)"
    shown = titles[:40]
    more = "" if len(titles) <= 40 else f"\n... und {len(titles) - 40} weitere"
    return True, "Sichtbare Fenster:\n" + "\n".join(f"- {t}" for t in shown) + more


def set_always_on_top(title: str, on: bool = True) -> Tuple[bool, str]:
    if platform_compat.IS_LINUX:
        return platform_compat.set_window_state(
            title, "ontop" if on else "notontop")
    import win32con
    import win32gui

    matches = _find_window(title)
    if not matches:
        return False, f"Kein sichtbares Fenster mit '{title}' gefunden."
    hwnd, wtitle = matches[0]
    try:
        flag = win32con.HWND_TOPMOST if on else win32con.HWND_NOTOPMOST
        win32gui.SetWindowPos(
            hwnd, flag, 0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE,
        )
        return True, (
            f"'{wtitle}' ist jetzt "
            f"{'immer im Vordergrund' if on else 'nicht mehr immer im Vordergrund'}."
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"Aktion fehlgeschlagen: {exc}"


def empty_recycle_bin() -> Tuple[bool, str]:
    if platform_compat.IS_LINUX:
        return platform_compat.empty_trash()
    try:
        import ctypes

        hr = ctypes.windll.shell32.SHEmptyRecycleBinW(0, None, 0x0001 | 0x0002 | 0x0004)
    except Exception as exc:  # noqa: BLE001
        return False, f"Papierkorb konnte nicht geleert werden: {exc}"
    if hr != 0:
        return False, (
            f"Papierkorb konnte nicht geleert werden "
            f"(Fehler 0x{hr & 0xFFFFFFFF:08X})."
        )
    return True, "Papierkorb wurde geleert."


def list_voices() -> Tuple[bool, str]:
    """Listet die verfuegbaren neuronalen Piper-Stimmen und wie man weitere laedt."""
    from jarvis.tts.piper_voice import PIPER_VOICES

    lines = [
        "Verfuegbare neuronale Piper-Stimmen (Deutsch, werden bei Bedarf aus dem "
        "Internet geladen):",
    ]
    for name, label in PIPER_VOICES:
        lines.append(f"- {label}  ({name})")
    lines.append("")
    lines.append(
        "Beliebige weitere Piper-Stimmen (andere Sprachen) sind moeglich: einfach "
        "den Namen aus dem Katalog 'rhasspy/piper-voices' nennen, z.B. "
        "'en_US-ryan-medium', 'en_GB-alba-medium', 'fr_FR-upmc-medium'. Jarvis laedt "
        "sie automatisch herunter (dafuer 'Downloads erlauben' in den Einstellungen "
        "aktivieren!).",
    )
    return True, "\n".join(lines)


def calculate(expression: str) -> Tuple[bool, str]:
    import ast
    import operator

    expr = str(expression or "").strip()
    if not expr:
        return False, "Kein Ausdruck angegeben."
    opmap = {
        ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.USub: operator.neg, ast.UAdd: operator.pos,
    }

    def _eval(node):
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)):
                return node.value
            raise ValueError("Nur Zahlen erlaubt")
        if isinstance(node, ast.UnaryOp) and type(node.op) in opmap:
            return opmap[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in opmap:
            return opmap[type(node.op)](_eval(node.left), _eval(node.right))
        raise ValueError("Ausdruck nicht erlaubt")

    try:
        result = _eval(ast.parse(expr, mode="eval"))
        return True, f"{expr} = {result}"
    except Exception as exc:  # noqa: BLE001
        return False, f"Konnte '{expr}' nicht berechnen: {exc}"


# ---------------------------------------------------------------------------
# Toast-Benachrichtigungen (Job 6.1 / AP 6.1)
# ---------------------------------------------------------------------------
_TOAST_NOTIFIER: Optional[Callable[..., None]] = None


def set_toast_notifier(callback: Optional[Callable[..., None]]) -> bool:
    """Registriert den GUI-Toast-Callback (Job 6.1 / AP 6.1).

    Wird von der Haupt-GUI an den ToastManager gebunden; im Headless-Modus
    (Tests ohne GUI) bleibt kein Notifier registriert.
    """
    global _TOAST_NOTIFIER
    _TOAST_NOTIFIER = callback
    return True


def notify(
    title: str,
    text: str,
    app_id: str,
    notifier: Optional[Callable[..., None]] = None,
) -> Tuple[bool, str]:
    """Zeigt eine Toast-Benachrichtigung an (Job 6.1 / AP 6.1).

    Verwendung: Guardian-Warnungen, Reminder (Job 9) und Fokus-Ende. Der Inhalt
    wird bereinigt (Steuerzeichen entfernt, Maximalaequenzen) und ueber den
    registrierten Notifier im GUI-Thread ausgeliefert. Es werden keine
    Passwoerter/Tokens oder ungefilterte interne Fehlerdetails ausgegeben.
    """
    from jarvis.tools.safety import clean_text
    from jarvis.utils.logger import log

    t_title = clean_text(str(title or ""), 120).strip()
    t_text = clean_text(str(text or ""), 400).strip()
    if not t_title and not t_text:
        return False, "Benachrichtigung leer - nichts angezeigt."
    callback = notifier or _TOAST_NOTIFIER
    if callback is None:
        # Ohne registriertes Backend (Headless/Tests) kein Toast sichtbar.
        return True, "Kein Toast-Backend registriert."
    try:
        callback(t_title, t_text, str(app_id or ""))
    except Exception as exc:  # noqa: BLE001
        log.warning("Toast-Benachrichtigung fehlgeschlagen: %s", exc)
        return False, "Benachrichtigung konnte nicht gesendet werden."
    return True, "Benachrichtigung gesendet."
