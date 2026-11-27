"""Hilfs-Bridge: fuehrt Callable im GUI-Thread aus.

Da Jarvis Tools in einem Worker-Thread (threading.Thread) ausfuehren, duerfen
Qt-Widgets (3D-Viewer, Clipboard) nicht direkt dort erzeugt/angelesen werden.
Diese Bridge marshalled den Aufruf sicher in den GUI-Thread.

Wichtig: Das Bruecken-Objekt muss in genau EINEM Thread leben. Es wird daher
grundsaetzlich im GUI-Thread erzeugt und dorthin verschoben. Fehler und das
Senden eines Signals mit gebundenem Kontext sind in diesem Modul vermieden;
beides erzeugt sonst DirectConnections und damit Widget-Zugriffe aus
Worker-Threads heraus.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional, TypeVar

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication

_R = TypeVar("_R")

logger = logging.getLogger("jarvis.qt_bridge")

# Obergrenze fuer das Warten auf die Erzeugung im GUI-Thread.
_CREATE_TIMEOUT_S = 2.0


class _GuiBridge(QObject):
    _do = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        # Gebundene QObject-Methode -> Qt marshalled automatisch in den
        # Thread des Objekts. QueuedConnection ist damit explizit garantiert.
        self._do.connect(self._exec, Qt.QueuedConnection)

    def _exec(self, fn: object) -> None:
        if callable(fn):
            try:
                fn()
            except Exception:
                logger.exception("GUI-Thread-Aufruf fehlgeschlagen")

    def shutdown(self) -> None:
        try:
            self._do.disconnect(self._exec)
        except (RuntimeError, TypeError):
            pass


_bridge: Optional[_GuiBridge] = None
_bridge_lock = threading.Lock()


def _create_in_gui_thread() -> Optional[_GuiBridge]:
    """Erzeugt die Bridge im GUI-Thread und verschiebt sie dorthin.

    ``moveToThread`` ist nur legal, solange das Objekt im selben Thread lebt,
    in dem es erzeugt wurde. Ein reines ``_GuiBridge(); moveToThread(...)`` aus
    einem Worker heraus ist daher fehleranfaellig. Wir planen die Erzeugung
    ueber den Eventloop des GUI-Threads ein und warten kurz darauf.
    """
    app = QApplication.instance()
    if app is None:
        return None

    done = threading.Event()
    holder: list = []

    def _make() -> None:
        try:
            obj = _GuiBridge()
            obj.moveToThread(app.thread())
            holder.append(obj)
        except Exception:
            logger.exception("Qt-Bridge konnte nicht erzeugt werden")
        finally:
            done.set()

    QTimer.singleShot(0, _make)
    if not done.wait(_CREATE_TIMEOUT_S):
        logger.error(
            "Qt-Bridge-Erzeugung Timeout - GUI-Thread reagiert nicht. "
            "GUI-Aufrufe aus Worker-Threads werden uebersprungen."
        )
        return None
    return holder[0] if holder else None


def _get_bridge() -> Optional[_GuiBridge]:
    global _bridge
    bridge = _bridge
    if bridge is not None:
        return bridge
    with _bridge_lock:
        if _bridge is None:
            _bridge = _create_in_gui_thread()
        return _bridge


def run_on_gui_thread(fn: Callable[[], _R]) -> Optional[_R]:
    """Fuehrt fn im GUI-Thread aus.

    - Im GUI-Thread: direkt (Rueckgabewert kommt zurueck).
    - Im Worker-Thread: queued in den GUI-Thread (Rueckgabe ist None).
    - Ohne laufende QApplication: direkt (best effort).
    """
    app = QApplication.instance()
    if app is None:
        return fn()  # Kein Eventloop -> best effort
    if QThread.currentThread() is app.thread():
        return fn()

    bridge = _get_bridge()
    if bridge is None:
        logger.warning("Qt-Bridge nicht verfuegbar - Aufruf uebersprungen.")
        return None
    bridge._do.emit(fn)
    return None
