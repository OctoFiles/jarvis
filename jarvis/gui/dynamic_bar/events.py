"""Einheitliche Ereignisse fuer die Dynamic Bar.

Jede Jarvis-Funktion (Sprache, TTS, Werkzeuge, Medien, Benachrichtigungen)
meldet ihren Zustand als :class:`BarEvent`. Die Bar selbst kennt keine
Werkzeugnamen - neue Ereignisquellen brauchen nur ein Event zu posten.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict

from jarvis.gui.dynamic_bar.state import BarState


class EventKind(str, Enum):
    """Arten von Ereignissen, die die Bar versteht."""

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


@dataclass
class BarEvent:
    """Ein einzelnes Ereignis fuer die Bar."""

    kind: EventKind
    title: str = ""
    detail: str = ""
    value: float = 0.0
    muted: bool = False
    progress: float = 0.0
    icon: str = ""
    ttl_ms: int = 0
    meta: Dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------
    # Konstruktoren fuer die haeufigsten Faelle. Sie halten die Aufrufer
    # kurz und machen die Absicht im Code lesbar.
    # ------------------------------------------------------------------
    @classmethod
    def idle(cls) -> "BarEvent":
        return cls(EventKind.IDLE)

    @classmethod
    def listening(cls, active: bool = True, detail: str = "") -> "BarEvent":
        return cls(EventKind.LISTENING, detail=detail,
                   meta={"active": bool(active)})

    @classmethod
    def processing(cls, active: bool = True, detail: str = "") -> "BarEvent":
        return cls(EventKind.PROCESSING, detail=detail,
                   meta={"active": bool(active)})

    @classmethod
    def speaking(cls, active: bool = True, detail: str = "") -> "BarEvent":
        return cls(EventKind.SPEAKING, detail=detail,
                   meta={"active": bool(active)})

    @classmethod
    def volume(cls, value: float, muted: bool = False,
               title: str = "Systemlautstärke") -> "BarEvent":
        return cls(EventKind.VOLUME, title=title, value=float(value),
                   muted=bool(muted),
                   icon="mute" if muted else "volume")

    @classmethod
    def app_launch(cls, app: str, detail: str = "",
                   icon: str = "open") -> "BarEvent":
        return cls(EventKind.APP_LAUNCH, title=str(app or ""),
                   detail=detail, icon=icon,
                   meta={"app": str(app or "")})

    @classmethod
    def music(cls, title: str, artist: str = "", progress: float = 0.0,
              position_ms: int = 0, duration_ms: int = 0,
              playing: bool = True) -> "BarEvent":
        return cls(EventKind.MUSIC, title=title, detail=artist,
                   progress=max(0.0, min(1.0, float(progress))),
                   icon="play" if playing else "stop",
                   meta={"position_ms": int(position_ms),
                         "duration_ms": int(duration_ms),
                         "playing": bool(playing),
                         "active": True})

    @classmethod
    def success(cls, title: str = "Erledigt", detail: str = "",
                icon: str = "check") -> "BarEvent":
        return cls(EventKind.SUCCESS, title=title, detail=detail, icon=icon)

    @classmethod
    def error(cls, title: str = "Fehlgeschlagen", detail: str = "",
              icon: str = "info") -> "BarEvent":
        return cls(EventKind.ERROR, title=title, detail=detail, icon=icon,
                   ttl_ms=6000)

    @classmethod
    def notification(cls, title: str, detail: str = "") -> "BarEvent":
        return cls(EventKind.NOTIFICATION, title=title, detail=detail,
                   icon="info")


# Zuordnung Ereignis -> Zustand (eine Stelle fuer die gesamte Anzeige).
_KIND_TO_STATE = {
    EventKind.IDLE: BarState.IDLE,
    EventKind.LISTENING: BarState.LISTENING,
    EventKind.PROCESSING: BarState.PROCESSING,
    EventKind.SPEAKING: BarState.SPEAKING,
    EventKind.VOLUME: BarState.VOLUME,
    EventKind.APP_LAUNCH: BarState.APP_LAUNCH,
    EventKind.MUSIC: BarState.MUSIC,
    EventKind.SUCCESS: BarState.SUCCESS,
    EventKind.ERROR: BarState.ERROR,
    EventKind.NOTIFICATION: BarState.NOTIFICATION,
}


def state_for(kind: EventKind) -> BarState:
    return _KIND_TO_STATE[kind]


def view_for(event: BarEvent):
    """Baut aus einem Event die Daten-View der Bar (ohne Qt)."""
    from jarvis.gui.dynamic_bar.state import BarView

    return BarView(
        state=state_for(event.kind),
        title=event.title,
        detail=event.detail,
        value=event.value,
        muted=event.muted,
        progress=event.progress,
        icon=event.icon,
        ttl_ms=event.ttl_ms,
        meta=dict(event.meta),
    )
