"""Hilfsfunktionen (Autostart, Pfade, Lazy-Importe)."""
from __future__ import annotations

import os
import sys
import threading
from typing import Callable, Optional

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
    try:
        import winreg
    except ImportError:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                # Standard-Oberflaeche ist die Tauri-App. Wenn sie gebaut
                # vorliegt, soll der Autostart sie starten; sonst wie bisher
                # die Python-Oberflaeche.
                tauri = os.path.join(
                    project_root(), "desktop", "src-tauri", "target",
                    "release", "jarvis-desktop.exe",
                )
                if os.path.isfile(tauri):
                    winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ,
                                      f'"{tauri}"')
                    return True
                exe = sys.executable
                if not getattr(sys, "frozen", False):
                    if os.path.basename(exe).lower() == "python.exe":
                        pythonw = os.path.join(os.path.dirname(exe), "pythonw.exe")
                        if os.path.exists(pythonw):
                            exe = pythonw
                    main_py = os.path.join(project_root(), "main.py")
                    command = f'"{exe}" "{main_py}"'
                else:
                    command = f'"{exe}"'
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False
