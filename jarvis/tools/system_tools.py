"""Systemsteuerung: Medien-Tasten und Fenster-Modi (Vollbild etc.).

Nutzt pyautogui fuer Multimedia-/Hotkeys - funktioniert systemweit mit dem
aktiven Fenster bzw. dem aktiven Mediaplayer (Spotify, YouTube, VLC, ...).
"""
from __future__ import annotations

from typing import Callable, Optional, Tuple

MEDIA_KEYS = {
    "play_pause": "playpause",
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
            "Erlaubt: play_pause, next, previous, forward, back, "
            "volume_up, volume_down, mute."
        )
    try:
        _press((MEDIA_KEYS[action],))
        return True, MEDIA_LABELS[action] + "."
    except Exception as exc:
        return False, f"Mediensteuerung fehlgeschlagen: {exc}"


def window_control(action: str) -> Tuple[bool, str]:
    action = str(action or "").strip().lower()
    if action not in WINDOW_HOTKEYS:
        return False, (
            f"Unbekannte Fenster-Aktion '{action}'. "
            "Erlaubt: fullscreen, maximize, minimize, switch_window, close, show_desktop."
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
    import win32gui

    try:
        von_i = int(von)
        nach_i = int(nach)
    except Exception:
        return False, "Bitte Bildschirm-Nummern als Zahl angeben (1, 2, ...)."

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


def _monitor_by_ref(ref):
    monitors = _list_monitors()
    if not monitors:
        return None
    ordered = sorted(monitors, key=lambda m: (not m["is_primary"], m["left"]))
    if isinstance(ref, int) or (isinstance(ref, str) and str(ref).strip().isdigit()):
        idx = int(ref) - 1
        if 0 <= idx < len(ordered):
            return ordered[idx]
        return None
    r = str(ref).strip().lower()
    if r in ("primary", "haupt", "main", "1", "erster", "bildschirm 1", "bildschirm1"):
        return ordered[0]
    if r in ("secondary", "zweit", "zwei", "2", "bildschirm 2", "bildschirm2"):
        return ordered[1] if len(ordered) > 1 else None
    return None


def _find_window(title_fragment):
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


def focus_window(title: str) -> Tuple[bool, str]:
    """Holt ein Fenster (anhand eines Titelteils) in den Vordergrund."""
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
        return True, f"'{wtitle}' wurde in den Vordergrund geholt."
    except Exception as exc:  # noqa: BLE001
        return False, f"Fenster konnte nicht in den Vordergrund geholt werden: {exc}"


def move_window_to_monitor(title: str, monitor) -> Tuple[bool, str]:
    """Verschiebt ein Fenster auf einen bestimmten Bildschirm (1=primär, 2=sekundär)."""
    import win32con
    import win32gui

    mon = _monitor_by_ref(monitor)
    if mon is None:
        return False, (
            f"Monitor '{monitor}' nicht gefunden. "
            "Angabe als '1'/'primary' oder '2'/'secondary' (meist 2 = zweiter Bildschirm)."
        )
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


def maximize_window(title: str) -> Tuple[bool, str]:
    """Maximiert ein bestimmtes Fenster (anhand eines Titelteils)."""
    import win32con

    return _set_window_state(title, win32con.SW_MAXIMIZE, "wurde maximiert")


def minimize_window(title: str) -> Tuple[bool, str]:
    """Minimiert ein bestimmtes Fenster (anhand eines Titelteils)."""
    import win32con

    return _set_window_state(title, win32con.SW_MINIMIZE, "wurde minimiert")


def restore_window(title: str) -> Tuple[bool, str]:
    """Stellt ein minimiertes/maximiertes Fenster wieder in Normalgroesse her."""
    import win32con

    return _set_window_state(title, win32con.SW_RESTORE, "wurde wiederhergestellt")


def media_seek(seconds: float = 5) -> Tuple[bool, str]:
    """Spult Medien vor/zurueck (ca. 5 s pro Schritt). Positiv = vor,
    negativ = zurueck. Funktioniert mit YouTube und vielen Videoprodukten."""
    try:
        import pyautogui
    except Exception as exc:  # noqa: BLE001
        return False, f"Medien-Steuerung nicht verfuegbar: {exc}"
    try:
        secs = float(seconds)
    except (TypeError, ValueError):
        return False, "Sekunden muss eine Zahl sein (positiv = vor, negativ = zurueck)."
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
            user = os.environ.get("USERNAME", "unbekannt")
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
    try:
        from pycaw.pycaw import AudioUtilities

        device = AudioUtilities.GetMicrophone()
        if device is None:
            return False, "Kein Mikrofon gefunden."
        device.SetMute(mute, None)
        return True, f"Mikrofon ist jetzt {'stumm' if mute else 'aktiv'}."
    except Exception as exc:  # noqa: BLE001
        return False, f"Mikrofon konnte nicht geschaltet werden: {exc}"


def close_window(title: str) -> Tuple[bool, str]:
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


def list_windows() -> Tuple[bool, str]:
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
    from jarvis.tts.piper_tts import PIPER_VOICES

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
