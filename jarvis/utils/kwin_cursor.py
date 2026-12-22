"""Live-Mausposition unter KDE Plasma / Wayland.

KWin stellt die echte Zeigerposition nur Skripten bereit
(``workspace.cursorPos``). Ein kleines KWin-Skript meldet jede Bewegung per
``callDBus`` an einen winzigen D-Bus-Dienst in Jarvis. Damit kann die
Fernsteuerung relative ydotool-Bewegungen exakt berechnen, statt sich auf das
unter KDE fehlerhafte ``ydotool mousemove --absolute`` zu verlassen.
"""
from __future__ import annotations

import atexit
import os
import sys
import tempfile
import threading
import time

_LOCK = threading.Lock()
_POS = None
_SEQ = 0
_STARTED = False
_READY = None
_LAST_FAIL = 0.0
_RETRY_AFTER = 30.0
_SCRIPT_PATH = ""
_SCRIPT_NAME = "jarvis_cursor_tracker"
_BUS = None        # private Verbindung des Dienst-Threads (nur Mainloop)
_CTL_BUS = None    # separate Verbindung zum Laden/Entladen des Skripts
_LOOP = None

_SCRIPT_JS = """
function jarvisReportCursor() {
    try {
        callDBus("org.jarvis.Pointer", "/Pointer", "org.jarvis.Pointer",
                 "Update", workspace.cursorPos.x, workspace.cursorPos.y);
    } catch (err) {}
}
try { workspace.cursorPosChanged.connect(jarvisReportCursor); } catch (err) {}
jarvisReportCursor();
"""


def _wayland_kde() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    session = str(os.environ.get("XDG_SESSION_TYPE", "") or "").lower()
    desktop = " ".join([
        str(os.environ.get("XDG_CURRENT_DESKTOP", "") or ""),
        str(os.environ.get("XDG_SESSION_DESKTOP", "") or ""),
        str(os.environ.get("KDE_FULL_SESSION", "") or ""),
    ]).lower()
    wayland = bool(os.environ.get("WAYLAND_DISPLAY")) or session == "wayland"
    return wayland and "kde" in desktop


def _log_debug(message: str, *args) -> None:
    try:
        from jarvis.utils.logger import log

        log.debug(message, *args)
    except Exception:
        pass


def _kwin_call(bus, member, signature="", args=(), path="/Scripting",
               interface="org.kde.kwin.Scripting"):
    return bus.call_blocking("org.kde.KWin", path, interface, member,
                             signature, args)


def _write_script() -> str:
    fd, path = tempfile.mkstemp(prefix="jarvis-kwin-cursor-", suffix=".js")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(_SCRIPT_JS)
    return path


def _worker(ready: threading.Event) -> None:
    """D-Bus-Dienst im eigenen Thread; verarbeitet nur eingehende Updates."""
    global _POS, _SEQ, _BUS, _LOOP
    try:
        import dbus
        import dbus.mainloop.glib
        import dbus.service
        from gi.repository import GLib

        dbus.mainloop.glib.threads_init()
        # Eigene, private Verbindung mit eigenem GLib-Mainloop: die shared
        # SessionBus kann bereits in einem anderen Thread ohne Mainloop
        # angelegt worden sein, dann wuerden hier nie Nachrichten ankommen.
        dbus_loop = dbus.mainloop.glib.DBusGMainLoop(set_as_default=False)
        bus = dbus.SessionBus(private=True, mainloop=dbus_loop)
        _BUS = bus

        class _Pointer(dbus.service.Object):
            @dbus.service.method("org.jarvis.Pointer", in_signature="ii",
                                 out_signature="")
            def Update(self, x, y):
                global _POS, _SEQ
                with _LOCK:
                    first = _POS is None
                    _POS = (int(x), int(y))
                    _SEQ += 1
                if first:
                    try:
                        from jarvis.utils.logger import log
                        log.info("KWin-Cursor: erste Position (%s, %s)",
                                 int(x), int(y))
                    except Exception:
                        pass

        pointer = _Pointer(bus, "/Pointer")
        # Referenz halten, sonst wird das D-Bus-Objekt aufgeraeumt.
        pointer._jarvis_name = dbus.service.BusName("org.jarvis.Pointer", bus)
    except Exception as exc:
        _log_debug("KWin-Cursor-Dienst nicht verfuegbar: %s", exc)
        ready.set()
        return
    ready.set()
    loop = GLib.MainLoop()
    _LOOP = loop
    try:
        loop.run()
    except Exception:
        pass


def start() -> bool:
    """Startet den D-Bus-Dienst und laedt das KWin-Skript einmalig.

    Wichtig: Das Skript wird NICHT aus dem Dienst-Thread geladen. KWin ruft
    beim Start des Skripts sofort ``Update`` auf; wuerde der Dienst-Thread
    noch im ``run``-Aufruf festhaengen, blockierte das den KWin-Skriptmotor.
    Der Mainloop des Dienstes laeuft deshalb bereits, bevor eine separate
    Verbindung das Skript laedt.
    """
    global _STARTED, _READY, _LAST_FAIL, _SCRIPT_PATH, _CTL_BUS
    if not _wayland_kde():
        return False
    with _LOCK:
        if _STARTED:
            return True
        if time.monotonic() - _LAST_FAIL < _RETRY_AFTER:
            return False
        ready = threading.Event()
        _READY = ready
    thread = threading.Thread(target=_worker, args=(ready,), daemon=True,
                              name="jarvis-kwin-cursor")
    thread.start()
    if not ready.wait(timeout=2.5):
        with _LOCK:
            _LAST_FAIL = time.monotonic()
        return False
    try:
        import dbus

        ctl = dbus.SessionBus(private=True)
        _CTL_BUS = ctl
        _SCRIPT_PATH = _write_script()
        script_id = -1
        for _attempt in range(8):
            try:
                _kwin_call(ctl, "unloadScript", "s", (_SCRIPT_NAME,))
            except Exception:
                pass
            # KWin raeumt entladenene Skripte per deleteLater ab; kurz
            # warten, damit der Name wirklich frei ist.
            time.sleep(0.04)
            script_id = int(_kwin_call(
                ctl, "loadScript", "ss", (_SCRIPT_PATH, _SCRIPT_NAME)))
            if script_id >= 0:
                break
        if script_id < 0:
            raise RuntimeError("loadScript lieferte keine Skript-ID")
        # KWin 6.7 vergibt Skript-IDs ueber die Listengroesse; nach dem
        # Entladen kann /Scripting/Script<id> auf ein anderes Skript zeigen.
        # Scripting.start() ruft run() direkt auf allen geladenen Skripten
        # auf (bereits laufende brechen sofort ab) und startet so sicher
        # unsere Instanz.
        _kwin_call(ctl, "start", "", ())
    except Exception as exc:
        _log_debug("KWin-Cursor-Skript nicht ladbar: %s", exc)
        with _LOCK:
            _STARTED = True
            _LAST_FAIL = time.monotonic()
        return False
    # Auf den ersten Report warten (das Skript meldet sich sofort).
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline:
        with _LOCK:
            if _POS is not None:
                _STARTED = True
                return True
        time.sleep(0.02)
    with _LOCK:
        _STARTED = True
        _LAST_FAIL = time.monotonic()
    return False


def get_state(wait: float = 0.0):
    """Aktuelle echte Zeigerposition und Meldezaehler: ((x, y)|None, seq)."""
    with _LOCK:
        pos, seq = _POS, _SEQ
    if pos is not None:
        return pos, seq
    if not start():
        with _LOCK:
            return _POS, _SEQ
    deadline = time.monotonic() + max(0.0, float(wait or 0.0))
    while True:
        with _LOCK:
            pos, seq = _POS, _SEQ
        if pos is not None or time.monotonic() >= deadline:
            return pos, seq
        time.sleep(0.02)


def get_position(wait: float = 0.0):
    """Aktuelle echte Zeigerposition (x, y) oder None."""
    return get_state(wait)[0]


def _cleanup() -> None:
    try:
        bus = _CTL_BUS
        if bus is not None:
            try:
                _kwin_call(bus, "unloadScript", "s", (_SCRIPT_NAME,))
            except Exception:
                pass
    except Exception:
        pass
    try:
        if _LOOP is not None:
            _LOOP.quit()
    except Exception:
        pass
    try:
        if _SCRIPT_PATH and os.path.exists(_SCRIPT_PATH):
            os.remove(_SCRIPT_PATH)
    except OSError:
        pass


atexit.register(_cleanup)
