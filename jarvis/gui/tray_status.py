"""Animierter Status-Punkt im Infobereich der Taskleiste.

Das Tray-Symbol ist kein statisches Bild mehr, sondern ein transparenter
Punkt, der den Zustand zeigt:

* ``idle``      - ruhiger, halbtransparenter Amber-Punkt (kein Timer)
* ``listening`` - heller Punkt, waechst mit dem Mikrofonpegel
* ``thinking``  - warmes Pulsieren
* ``speaking``  - kraeftiges, ruhigeres Pulsieren

Gezeichnet wird in 64 x 64 px auf transparentem Grund; Windows skaliert das
Symbol selbst auf Taskleisten-Groesse herunter.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QObject, QPointF, QTimer, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QRadialGradient

from jarvis.gui.theme import (
    C_ACCENT,
    C_ACCENT_BRIGHT,
    C_ACCENT_GLOW,
    C_TEXT_MUTED,
    C_WARN,
)

_SIZE = 64
_CENTER = _SIZE / 2
_TICK_MS = 90

_TOOLTIPS = {
    "idle": "Jarvis \u2013 bereit (sag \u201eHey Jarvis\u201c)",
    "listening": "Jarvis \u2013 h\u00f6rt zu",
    "thinking": "Jarvis \u2013 denkt nach",
    "speaking": "Jarvis \u2013 spricht",
}


class TrayIndicator(QObject):
    """Haelt das Tray-Symbol und animiert es passend zum Orb-Zustand."""

    def __init__(self, tray, parent=None) -> None:
        super().__init__(parent)
        self._tray = tray
        self._state = "idle"
        self._level = 0.0
        self._phase = 0.0
        self._last_icon: QIcon | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(_TICK_MS)
        self._timer.timeout.connect(self._tick)
        self._apply()

    # ------------------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    def is_animating(self) -> bool:
        return self._timer.isActive()

    def set_state(self, state: str) -> None:
        if state not in _TOOLTIPS:
            state = "idle"
        changed = state != self._state
        self._state = state
        if state == "idle":
            self._timer.stop()
            self._level = 0.0
        elif not self._timer.isActive():
            self._timer.start()
        # Auch ohne Zustandswechsel neu zeichnen: das erste set_state() nach
        # dem Aufbau soll das Icon sicher setzen.
        if changed or self._last_icon is None:
            self._apply()

    def set_level(self, level) -> None:
        """Mikrofonpegel (RMS). Nur waehrend des Zuhoerens sichtbar."""
        try:
            value = float(level)
        except (TypeError, ValueError):
            return
        self._level = max(0.0, min(1.0, value))
        # Neu gezeichnet wird im naechsten Tick. Der Timer laeuft beim Zuhoeren
        # ohnehin; ein Icon-Update pro Pegelwert waeren ~30/s fuer die
        # Taskleiste - sichtbar besser wird davon nichts.

    # ------------------------------------------------------------------
    def _tick(self) -> None:
        self._phase = (self._phase + 0.14) % 1.0
        self._apply()

    def _look(self) -> tuple[str, float, int, bool]:
        """(Farbe, Kernradius, Glow-Deckkraft, Ring an/aus) je Zustand."""
        pulse = 0.5 + 0.5 * math.sin(self._phase * 2 * math.pi)
        if self._state == "listening":
            level = min(1.0, self._level * 7.0)
            return C_ACCENT_BRIGHT, 10 + 8 * level, 150 + int(80 * pulse), True
        if self._state == "thinking":
            return C_WARN, 10 + 2 * pulse, 120 + int(90 * pulse), False
        if self._state == "speaking":
            return C_ACCENT, 11 + 2 * pulse, 160 + int(70 * pulse), False
        return C_TEXT_MUTED, 9.0, 80, False

    def _pixmap(self) -> QPixmap:
        color_hex, core, glow_alpha, ring = self._look()
        color = QColor(color_hex)
        rc, gc, bc = color.red(), color.green(), color.blue()

        pm = QPixmap(_SIZE, _SIZE)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing)

        center = QPointF(_CENTER, _CENTER)
        # Weicher Schein: macht den Punkt auch auf dunkler Taskleiste sichtbar.
        glow = QRadialGradient(center, core + 18)
        glow.setColorAt(0.0, QColor(rc, gc, bc, glow_alpha))
        glow.setColorAt(0.55, QColor(rc, gc, bc, int(glow_alpha * 0.45)))
        glow.setColorAt(1.0, QColor(rc, gc, bc, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(center, core + 18, core + 18)

        # Kern
        painter.setBrush(QColor(rc, gc, bc, 255))
        painter.drawEllipse(center, core, core)

        # Heller Kern in der Mitte: der Punkt wirkt dadurch "an".
        highlight = QColor(C_ACCENT_GLOW)
        painter.setBrush(QColor(highlight.red(), highlight.green(), highlight.blue(), 150))
        painter.drawEllipse(center, core * 0.42, core * 0.42)

        if ring:
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(rc, gc, bc, 130), 2))
            painter.drawEllipse(center, core + 5, core + 5)

        painter.end()
        return pm

    def _apply(self) -> None:
        if self._tray is None:
            return
        try:
            icon = QIcon(self._pixmap())
            self._tray.setIcon(icon)
            self._tray.setToolTip(_TOOLTIPS.get(self._state, "Jarvis"))
            self._last_icon = icon
        except Exception:
            # Ein fehlendes Tray darf Jarvis nie stoeren.
            pass
