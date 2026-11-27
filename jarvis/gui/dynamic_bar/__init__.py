"""Dynamic Bar - animierte Statusleiste am oberen Bildschirmrand.

Bausteine:

* :mod:`jarvis.gui.dynamic_bar.events` - einheitliches Ereignismodell.
* :mod:`jarvis.gui.dynamic_bar.state` - Zustandslogik (Basis/Kurz).
* :mod:`jarvis.gui.dynamic_bar.bar` - Qt-Fenster und Zeichnung.
* :mod:`jarvis.gui.dynamic_bar.controller` - Anbindung an Jarvis-Signale.

Die Bar ist eine reine Anzeige: sie liest echte Signale des Agenten, der
Spracheingabe, der Sprachausgabe und des Medien-Players. Sie veraendert
keine Jarvis-Funktion.
"""
from __future__ import annotations

from jarvis.gui.dynamic_bar.bar import DynamicBar
from jarvis.gui.dynamic_bar.controller import DynamicBarController
from jarvis.gui.dynamic_bar.events import BarEvent, EventKind, state_for, view_for
from jarvis.gui.dynamic_bar.state import (
    BASE_STATES,
    DEFAULT_TTL_MS,
    TRANSIENT_STATES,
    BarState,
    BarStateMachine,
    BarView,
)

__all__ = [
    "BarEvent",
    "BarState",
    "BarStateMachine",
    "BarView",
    "DynamicBar",
    "DynamicBarController",
    "BASE_STATES",
    "DEFAULT_TTL_MS",
    "EventKind",
    "TRANSIENT_STATES",
    "state_for",
    "view_for",
]
