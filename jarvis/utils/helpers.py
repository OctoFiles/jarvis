"""Hilfsfunktionen (Autostart, Pfade, Lazy-Importe)."""
from __future__ import annotations

import os
import sys
import threading
from typing import Callable, Optional

# Windows-Registry-Schluessel (nur dort genutzt; Linux nutzt
# ~/.config/autostart/jarvis.desktop ueber jarvis.utils.platform_compat).
AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_NAME = "JarvisAssistant"


class LazyModule:
    """Laedt ein Python-Modul erst bei der ersten echten Nutzung.

    Spar beim Start einige hundert Millisekunden pro schwerem Modul
    (z.B. pyautogui). Attribut-Zugriffe UND -Zuweisungen werden an das
    echte Modul durchgereicht; optional wird ein configure()-Callback
    einmalig nach dem Laden ausgefuehrt (z.B. fuer FAILSAFE=False).
    """

    def __init__(self, name: str,
                 configure: Optional[Callable[[object], None]] = None) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_module", None)
        object.__setattr__(self, "_configure", configure)
        object.__setattr__(self, "_load_lock", threading.Lock())

    def _ensure(self):
        module = object.__getattribute__(self, "_module")
        if module is None:
            lock = object.__getattribute__(self, "_load_lock")
            with lock:
                module = object.__getattribute__(self, "_module")
                if module is None:
                    import importlib
                    module = importlib.import_module(
                        object.__getattribute__(self, "_name"))
                    object.__setattr__(self, "_module", module)
                    configure = object.__getattribute__(self, "_configure")
                    if configure is not None:
                        configure(module)
        return module

    def __getattr__(self, item):
        return getattr(self._ensure(), item)

    def __setattr__(self, key, value):
        setattr(self._ensure(), key, value)


def project_root() -> str:
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def set_autostart(enabled: bool) -> bool:
    """Aktiviert/deaktiviert den Autostart.

    Windows: Registry-Wert unter ``...\\CurrentVersion\\Run``.
    Linux: ``~/.config/autostart/jarvis.desktop`` (KDE, GNOME, Xfce ...).
    Die Plattform-Unterscheidung steckt in ``jarvis.utils.platform_compat``.
    """
    from jarvis.utils import platform_compat

    return platform_compat.set_autostart(bool(enabled))
