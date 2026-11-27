"""GUI-Paket mit lazyem Import.

WICHTIG: Dieses Modul darf beim Import NICHT schwere Submodule laden.
``jarvis/main.py`` importiert ``jarvis.gui.theme`` noch VOR der Erzeugung der
QApplication. Ein top-level ``from ... import MainWindow`` wuerde dadurch den
kompletten Import-Graphen (Tool-Registry, pycaw/COM, mss, requests, Whisper,
Piper, ...) synchron auf dem Hauptthread laden und den Start um hunderte
Millisekunden bis Sekunden verzoegern.

Daher wird hier nur noch ``__getattr__`` (PEP 562) benutzt: die Attribute
werden erst beim tatsaechlichen Zugriff aufgeloest.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

__all__ = ["ChatWidget", "MainWindow", "DARK_STYLESHEET"]

_LAZY = {
    "ChatWidget": ("jarvis.gui.chat_widget", "ChatWidget"),
    "MainWindow": ("jarvis.gui.main_window", "MainWindow"),
    "DARK_STYLESHEET": ("jarvis.gui.theme", "DARK_STYLESHEET"),
}

if TYPE_CHECKING:  # pragma: no cover - nur fuer Typpruefer/Editoren
    from jarvis.gui.chat_widget import ChatWidget
    from jarvis.gui.main_window import MainWindow
    from jarvis.gui.theme import DARK_STYLESHEET


def __getattr__(name: str) -> Any:
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = target
    from importlib import import_module

    value = getattr(import_module(module_name), attr)
    # In den Modul-Cache legen, damit __getattr__ nur einmal laeuft.
    globals()[name] = value
    return value


def __dir__() -> list:
    return sorted(set(globals()) | set(__all__))
