"""Denkprozess als verblassende Liste am linken Rand.

Kein eigenes Fenster, kein Panel mit Rahmen: die Zeilen stehen frei auf der
Bühne, werden nach oben hin immer schwächer und verschwinden am oberen Rand.
Gezeichnet wird direkt im ``paintEvent`` - damit kostet die Anzeige keine
Layoutdurchläufe und keine Kind-Widgets.

Sichtbarkeit: während einer Anfrage blendet die Liste ein, hält nach der
Antwort noch kurz nach und zieht sich dann von selbst zurück.
"""
from __future__ import annotations

from PySide6.QtCore import (
    QEasingCurve,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import QWidget

from jarvis.gui.plasma.palette import C_AMBER, C_AMBER_FAINT, C_AMBER_MID

# Platzbedarf: bewusst schmal, die Liste soll den Kern nicht bedrängen.
THOUGHT_WIDTH = 300
THOUGHT_MAX_LINES = 160
THOUGHT_LINGER_MS = 7000      # Nachlaufzeit, bevor die Liste in den Hintergrund tritt
THOUGHT_OPACITY = 0.62        # während einer Anfrage: gut lesbar, aber leise
THOUGHT_IDLE_OPACITY = 0.30   # danach: bleibt als Hintergrundnotiz stehen

_HEADER = "DENKPROZESS"
_PAD = 10
_LINE_GAP = 5


class ThoughtTrace(QWidget):
    """Frei gezeichnete, nach oben ausblendende Liste des Denkprozesses."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Reine Anzeige: darf niemals Klicks vom Kern abziehen.
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

        self._lines: list[str] = []
        self._fade = THOUGHT_IDLE_OPACITY
        self._anim: QVariantAnimation | None = None
        self._linger_ms = THOUGHT_LINGER_MS

        self._text_font = QFont("Segoe UI")
        self._text_font.setPointSizeF(8.3)
        self._head_font = QFont("Segoe UI")
        self._head_font.setPointSizeF(6.9)
        self._head_font.setLetterSpacing(QFont.AbsoluteSpacing, 1.6)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.fade_out)

        # Das Fach bleibt dauerhaft da - erst recht leer, damit man sieht,
        # wo der Denkprozess erscheint.
        self.show()

    # ------------------------------------------------------------------
    # Inhalt
    @property
    def lines(self) -> list[str]:
        return list(self._lines)

    def line_count(self) -> int:
        return len(self._lines)

    def opacity(self) -> float:
        return self._fade

    def begin(self) -> None:
        """Neue Anfrage: mit leerer Liste starten und hervorheben."""
        self._lines = []
        self._timer.stop()
        self.show()
        self.raise_()
        self._fade_to(THOUGHT_OPACITY, 200)
        self.update()

    def push(self, text: str) -> None:
        """Zeilen anhängen (ein Denkschritt kann mehrzeilig sein)."""
        new_lines = [line.strip() for line in (text or "").splitlines()]
        new_lines = [line for line in new_lines if line]
        if not new_lines:
            return
        self._lines.extend(new_lines)
        if len(self._lines) > THOUGHT_MAX_LINES:
            del self._lines[:-THOUGHT_MAX_LINES]
        self._timer.stop()
        if not self.isVisible():
            self.show()
        self.raise_()
        self._fade_to(THOUGHT_OPACITY, 220)
        self.update()

    def note(self, text: str) -> None:
        """Arbeitsschritt als leise Zeile (Status/Werkzeug, kein Modell-CoT).

        Damit ist das Fach auch dann gefuellt, wenn das Modell gar keinen
        Denktext liefert: man sieht, was Jarvis gerade tut.
        """
        line = " ".join((text or "").split())
        if not line:
            return
        if self._lines and self._lines[-1] == line:
            return
        self._lines.append(line)
        if len(self._lines) > THOUGHT_MAX_LINES:
            del self._lines[:-THOUGHT_MAX_LINES]
        self._timer.stop()
        if not self.isVisible():
            self.show()
        self.raise_()
        self._fade_to(THOUGHT_OPACITY, 180)
        self.update()

    def end(self, linger_ms: int | None = None) -> None:
        """Antwort ist da: leise in den Hintergrund treten (nicht verschwinden)."""
        self._timer.stop()
        if not self.isVisible():
            self.show()
        self._fade_to(THOUGHT_IDLE_OPACITY, 700)

    def fade_out(self) -> None:
        """Zurueck in den Hintergrund - die Liste bleibt stehen."""
        self._timer.stop()
        if not self.isVisible():
            return
        self._fade_to(THOUGHT_IDLE_OPACITY, 700)

    def clear(self) -> None:
        self._timer.stop()
        self._lines = []
        self._fade = 0.0
        self.hide()

    def restore(self) -> None:
        """Nach dem Ruhemodus wieder zeigen (das Fach bleibt sichtbar)."""
        self.show()
        if self._fade <= 0.02:
            self._fade = THOUGHT_IDLE_OPACITY
        self.raise_()
        self.update()

    # ------------------------------------------------------------------
    # Ein-/Ausblenden
    def _fade_to(self, target: float, duration: int) -> None:
        if self._anim is not None:
            try:
                self._anim.stop()
            except RuntimeError:  # Objekt schon abgebaut
                pass
            self._anim = None
        start = self._fade
        if abs(start - target) < 0.01:
            self._fade = target
            if self._fade <= 0.01:
                self.hide()
            return
        anim = QVariantAnimation(self)
        anim.setStartValue(float(start))
        anim.setEndValue(float(target))
        anim.setDuration(max(60, duration))
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.valueChanged.connect(self._on_fade)
        anim.finished.connect(self._on_fade_done)
        self._anim = anim
        anim.start()

    def _on_fade(self, value) -> None:
        self._fade = float(value)
        self.update()

    def _on_fade_done(self) -> None:
        self._anim = None
        if self._fade <= 0.02:
            self._fade = 0.0
            self.hide()
        self.update()

    # ------------------------------------------------------------------
    # Zeichnen
    def paintEvent(self, event) -> None:  # noqa: N802
        if self._fade <= 0.01:
            return
        w, h = self.width(), self.height()
        if w <= 20 or h <= 20:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setOpacity(max(0.0, min(1.0, self._fade)))

        # Feine Kante links: oben hell, nach unten auslaufend.
        edge = QLinearGradient(0, 0, 0, h)
        edge.setColorAt(0.0, QColor(0, 0, 0, 0))
        edge.setColorAt(0.12, QColor(C_AMBER_MID))
        edge.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(QPen(edge, 1.0))
        painter.drawLine(int(1), int(h * 0.04), int(1), int(h * 0.96))

        self._paint_header(painter, w)
        self._paint_lines(painter, w, h)
        painter.end()

    def _paint_header(self, painter: QPainter, w: int) -> None:
        painter.setFont(self._head_font)
        color = QColor(C_AMBER_FAINT)
        color.setAlpha(150)
        painter.setPen(color)
        painter.drawText(
            QRectF(_PAD + 6, 0, max(40, w - _PAD * 2), 14),
            Qt.AlignLeft | Qt.AlignVCenter, _HEADER)

    def _paint_lines(self, painter: QPainter, w: int, h: int) -> None:
        if not self._lines:
            return
        text_x = _PAD + 6
        inner_w = max(40, w - text_x - _PAD)
        metrics = QFontMetrics(self._text_font)
        painter.setFont(self._text_font)
        flags = int(Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap)

        # Von unten nach oben: die neueste Zeile steht direkt am unteren Rand,
        # ältere wandern nach oben und werden dabei schwächer.
        y = float(h - 2)
        header_bottom = 18.0
        for depth, line in enumerate(reversed(self._lines)):
            height = float(metrics.boundingRect(
                QRect(0, 0, int(inner_w), 10000), Qt.TextWordWrap, line).height())
            top = y - height
            if top < header_bottom:
                break
            alpha = max(38, 186 - depth * 30)
            color = QColor(C_AMBER if depth == 0 else C_AMBER_MID)
            color.setAlpha(alpha if depth else min(210, alpha))
            painter.setPen(color)
            painter.drawText(QRectF(text_x, top, inner_w, height), flags, line)
            y = top - _LINE_GAP
