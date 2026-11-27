"""Zustandslogik der Dynamic Bar.

Die Bar kennt zwei Ebenen:

* **Basiszustand** - der laenger anhaltende Gespraechszustand
  (``IDLE``, ``LISTENING``, ``PROCESSING``, ``SPEAKING``, ``MUSIC``).
* **Kurzzustand** - ein Ereignis, das kurz eingeblendet wird und danach
  automatisch zum Basiszustand zurueckkehrt (``VOLUME``, ``APP_LAUNCH``,
  ``SUCCESS``, ``ERROR``, ``NOTIFICATION``).

Damit bleibt die Anzeige auch bei schnell aufeinanderfolgenden Tool-Aufrufen
deterministisch: ein Kurzzustand ueberlagert nie dauerhaft das Gespraech.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class BarState(str, Enum):
    """Alle sichtbaren Zustaende der Dynamic Bar."""

    IDLE = "idle"
    LISTENING = "listening"
    PROCESSING = "processing"
    SPEAKING = "speaking"
    VOLUME = "volume"
    APP_LAUNCH = "app_launch"
    MUSIC = "music"
    SUCCESS = "success"
    ERROR = "error"
    NOTIFICATION = "notification"


# Zustaende, die nach kurzer Zeit von selbst zum Basiszustand zurueckkehren.
TRANSIENT_STATES = frozenset({
    BarState.VOLUME,
    BarState.APP_LAUNCH,
    BarState.SUCCESS,
    BarState.ERROR,
    BarState.NOTIFICATION,
})

BASE_STATES = frozenset({
    BarState.IDLE,
    BarState.LISTENING,
    BarState.PROCESSING,
    BarState.SPEAKING,
    BarState.MUSIC,
})

# Standard-Anzeigedauer der Kurzzustaende (Millisekunden).
DEFAULT_TTL_MS: Dict[BarState, int] = {
    BarState.VOLUME: 2400,
    BarState.APP_LAUNCH: 4200,
    BarState.SUCCESS: 2800,
    BarState.ERROR: 6000,
    BarState.NOTIFICATION: 5500,
}


@dataclass
class BarView:
    """Beschreibt genau das, was die Bar in einem Zustand darstellt.

    Die View ist ein reines Datenobjekt (keine Qt-Typen), damit Zustandslogik
    und Darstellung getrennt bleiben und ohne GUI getestet werden koennen.
    """

    state: BarState
    title: str = ""
    detail: str = ""
    # Lautstaerke 0..100 (VOLUME) bzw. Fortschritt 0..1 (MUSIC).
    value: float = 0.0
    muted: bool = False
    progress: float = 0.0
    icon: str = ""
    ttl_ms: int = 0
    meta: Dict[str, Any] = field(default_factory=dict)

    def copy_with(self, **changes: Any) -> "BarView":
        data = {
            "state": self.state,
            "title": self.title,
            "detail": self.detail,
            "value": self.value,
            "muted": self.muted,
            "progress": self.progress,
            "icon": self.icon,
            "ttl_ms": self.ttl_ms,
            "meta": dict(self.meta),
        }
        data.update(changes)
        return BarView(**data)


class BarStateMachine:
    """Basis-/Kurzzustand mit Ablaufzeit.

    Die Klasse ist absichtlich frei von Qt: der Controller treibt sie im
    GUI-Thread, Tests koennen sie direkt verwenden.
    """

    def __init__(self) -> None:
        self._base: BarView = BarView(BarState.IDLE, title="Jarvis")
        self._transient: Optional[BarView] = None
        self._transient_until = 0.0

    # ------------------------------------------------------------------
    @property
    def base_state(self) -> BarState:
        return self._base.state

    def set_base(self, view: BarView) -> None:
        if view.state not in BASE_STATES:
            raise ValueError(f"{view.state} ist kein Basis-Zustand")
        self._base = view

    def base_view(self) -> BarView:
        return self._base

    # ------------------------------------------------------------------
    def flash(self, view: BarView, now: Optional[float] = None,
              ttl_ms: Optional[int] = None) -> None:
        """Zeigt einen Kurzzustand und plant die Rueckkehr zum Basiszustand."""
        if view.state not in TRANSIENT_STATES:
            raise ValueError(f"{view.state} ist kein Kurz-Zustand")
        duration = int(ttl_ms or view.ttl_ms
                       or DEFAULT_TTL_MS.get(view.state, 3000))
        if duration <= 0:
            duration = 3000
        self._transient = view.copy_with(ttl_ms=duration)
        self._transient_until = (time.monotonic() if now is None else now) \
            + duration / 1000.0

    def clear(self) -> None:
        self._transient = None
        self._transient_until = 0.0

    def expire(self, now: Optional[float] = None) -> bool:
        """Entfernt einen abgelaufenen Kurzzustand. True = Anzeige geaendert."""
        if self._transient is None:
            return False
        moment = time.monotonic() if now is None else now
        if moment < self._transient_until:
            return False
        self._transient = None
        self._transient_until = 0.0
        return True

    def transient_active(self, now: Optional[float] = None) -> bool:
        if self._transient is None:
            return False
        moment = time.monotonic() if now is None else now
        return moment < self._transient_until

    def remaining_ms(self, now: Optional[float] = None) -> int:
        if self._transient is None:
            return 0
        moment = time.monotonic() if now is None else now
        return max(0, int((self._transient_until - moment) * 1000))

    def current(self, now: Optional[float] = None) -> BarView:
        if self.transient_active(now) and self._transient is not None:
            return self._transient
        return self._base
