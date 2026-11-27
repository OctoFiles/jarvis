"""Bildschirmrand-Overlay: leuchtet mit Jarvis' Stimme auf.

Das Fenster liegt unsichtbar über dem oberen Rand des Hauptbildschirms,
nimmt keine Klicks an und erscheint nicht in der Taskleiste. Gezeichnet wird
nur, während Jarvis spricht - sonst ist es vollständig transparent.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import QWidget

# Hoehe des Overlays: Kante + weicher Schein nach unten.
EDGE_HEIGHT = 170


class ScreenEdgeOverlay(QWidget):
    """Durchsichtiger Lichtrand am oberen Rand des Hauptbildschirms."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            parent,
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowTransparentForInput
            | Qt.WindowDoesNotAcceptFocus
            | Qt.Tool,
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)

        self._level = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._tick)

        self.follow_primary_screen()

    # ------------------------------------------------------------------
    def follow_primary_screen(self) -> None:
        """An den Hauptbildschirm heften (auch nach Aufloesungswechsel)."""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.geometry()
        self.setGeometry(area.x(), area.y(), area.width(), EDGE_HEIGHT)
        self.show()
        self.raise_()

    # ------------------------------------------------------------------
    def set_level(self, level: float) -> None:
        """Lautstaerke von Jarvis' Stimme (0..1) -> Rand leuchtet entsprechend."""
        try:
            value = max(0.0, min(1.0, float(level)))
        except (TypeError, ValueError):
            value = 0.0
        # Anstiege sofort zeigen, Abfall dem Timer ueberlassen.
        self._level = max(value, self._level * 0.75)
        if self._level > 0.01:
            if not self._timer.isActive():
                self._timer.start()
            self.update()
        elif self._timer.isActive():
            self._timer.stop()
            self.update()

    def _tick(self) -> None:
        self._level *= 0.90
        if self._level < 0.01:
            self._level = 0.0
            self._timer.stop()
        self.update()

    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802 - Qt-Namensschema
        if self._level <= 0.01:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        width = max(1, self.width())
        level = self._level

        # Weicher Schein, der nach unten auslaeuft.
        glow = QLinearGradient(0.0, 0.0, 0.0, float(self.height()))
        glow.setColorAt(0.0, QColor(255, 206, 140, int(170 * level)))
        glow.setColorAt(0.30, QColor(255, 160, 62, int(72 * level)))
        glow.setColorAt(1.0, QColor(255, 140, 30, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawRect(QRectF(0.0, 0.0, float(width), float(self.height())))

        # Die eigentliche Kante: zur Mitte hin heller, an den Seiten weich.
        line = QLinearGradient(0.0, 0.0, float(width), 0.0)
        alpha = int(45 + 210 * level)
        line.setColorAt(0.0, QColor(255, 154, 46, 0))
        line.setColorAt(0.14, QColor(255, 176, 88, int(alpha * 0.5)))
        line.setColorAt(0.5, QColor(255, 236, 196, alpha))
        line.setColorAt(0.86, QColor(255, 176, 88, int(alpha * 0.5)))
        line.setColorAt(1.0, QColor(255, 154, 46, 0))
        thickness = 3.0 + 8.0 * level
        painter.setPen(QPen(line, thickness))
        painter.drawLine(0.0, thickness * 0.5, float(width), thickness * 0.5)
        painter.end()
