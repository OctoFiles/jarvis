"""Dynamische Mindmap-Äste, die aus dem Plasmakern wachsen.

Ein Ast ist unsichtbar, bis ein Intent ihn anfordert. Dann wächst die Kurve
aus dem Kern heraus (Easing: OutCubic), die Knoten erscheinen versetzt an
ihrem Ende. Nach Ablauf der Lebensdauer (Standard: 10 s) oder per Aufruf
ziehen sich Ast und Knoten wieder in den Kern zurück.

Gezeichnet wird auf einem transparenten Overlay - der Kern bleibt frei
bedienbar, die Karte fängt keine Mausklicks ab.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from jarvis.gui import icons
from jarvis.gui.plasma.palette import (
    C_AMBER,
    C_AMBER_DEEP,
    C_AMBER_DIM,
    C_AMBER_FAINT,
    C_AMBER_HOT,
    C_AMBER_MID,
    C_PANEL,
    MINDMAP_AUTO_COLLAPSE_MS,
    RADIUS_MD,
)


@dataclass
class Branch:
    """Ein Logik-Ast mit Titel und Kennwert-Knoten."""

    key: str
    title: str
    nodes: list[tuple[str, str]] = field(default_factory=list)
    side: int = 1                     # +1 rechts, -1 links
    progress: float = 0.0             # 0 = im Kern verborgen, 1 = entfaltet
    source: str = ""                  # z. B. "tool:list_files" (nur Diagnose)


class MindMap(QWidget):
    """Overlay mit allen Ästen; zeichnet weiche Kurven und Knotenkarten."""

    collapsed = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self._center = QPointF(0, 0)
        self._core_radius = 100.0
        self._branches: dict[str, Branch] = {}
        self._anims: list[QVariantAnimation] = []
        self._timers: dict[str, QTimer] = {}

    # ------------------------------------------------------------------
    # Geometrie vom Stage
    def set_geometry_hint(self, center: QPointF, core_radius: float) -> None:
        self._center = center
        self._core_radius = max(20.0, core_radius)
        if self._branches:
            self.update()

    # ------------------------------------------------------------------
    # Öffentliche API
    def show_branch(self, key: str, title: str, nodes: list[tuple[str, str]],
                    side: int | None = None, ttl_ms: int = MINDMAP_AUTO_COLLAPSE_MS,
                    source: str = "") -> None:
        """Entfaltet einen Ast (oder aktualisiert ihn, wenn er schon offen ist)."""
        branch = self._branches.get(key)
        if branch is None:
            if side is None:
                # Rechts bevorzugt; bei mehreren offenen Ästen abwechseln.
                right = sum(1 for b in self._branches.values() if b.side > 0)
                left = len(self._branches) - right
                side = -1 if left < right else 1
            branch = Branch(key=key, title=title, nodes=list(nodes),
                            side=side, source=source)
            self._branches[key] = branch
            self._animate(branch, 1.0)
        else:
            branch.title = title
            branch.nodes = list(nodes)
            branch.source = source or branch.source
            if branch.progress < 1.0:
                self._animate(branch, 1.0)
            self.update()
        self._restart_ttl(key, ttl_ms)

    def update_branch(self, key: str, nodes: list[tuple[str, str]]) -> None:
        """Aktualisiert die Werte eines offenen Astes ohne Neu-Animation."""
        branch = self._branches.get(key)
        if branch is None or branch.nodes == nodes:
            return
        branch.nodes = list(nodes)
        self.update()

    def is_open(self, key: str) -> bool:
        branch = self._branches.get(key)
        return bool(branch and branch.progress > 0.05)

    def open_keys(self) -> list[str]:
        return [key for key, branch in self._branches.items() if branch.progress > 0.05]

    def collapse(self, key: str) -> None:
        branch = self._branches.get(key)
        if branch is None:
            return
        self._stop_ttl(key)
        self._animate(branch, 0.0, remove=True)

    def collapse_all(self) -> None:
        for key in list(self._branches):
            self.collapse(key)

    def toggle(self, key: str, title: str, nodes: list[tuple[str, str]]) -> bool:
        """Klappt einen Ast auf oder zu; liefert den neuen Zustand."""
        if self.is_open(key):
            self.collapse(key)
            return False
        self.show_branch(key, title, nodes)
        return True

    # ------------------------------------------------------------------
    # Animation / Lebensdauer
    def _restart_ttl(self, key: str, ttl_ms: int) -> None:
        if ttl_ms <= 0:
            return
        timer = self._timers.get(key)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda k=key: self.collapse(k))
            self._timers[key] = timer
        timer.start(ttl_ms)

    def _stop_ttl(self, key: str) -> None:
        timer = self._timers.get(key)
        if timer is not None:
            timer.stop()

    def _animate(self, branch: Branch, target: float, remove: bool = False) -> None:
        anim = QVariantAnimation(self)
        anim.setDuration(520 if target > 0 else 380)
        anim.setStartValue(float(branch.progress))
        anim.setEndValue(float(target))
        anim.setEasingCurve(QEasingCurve.OutCubic if target > 0
                            else QEasingCurve.InCubic)

        def _apply(value) -> None:
            branch.progress = float(value)
            self.update()

        def _done() -> None:
            if remove and branch.progress <= 0.01:
                self._branches.pop(branch.key, None)
                self.collapsed.emit(branch.key)
                self.update()
            try:
                self._anims.remove(anim)
            except ValueError:
                pass

        anim.valueChanged.connect(_apply)
        anim.finished.connect(_done)
        self._anims.append(anim)
        anim.start()

    # ------------------------------------------------------------------
    # Zeichnen
    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._branches:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        ordered = sorted(self._branches.values(), key=lambda b: (b.side, b.key))
        sides: dict[int, int] = {}
        for branch in ordered:
            index = sides.get(branch.side, 0)
            sides[branch.side] = index + 1
            self._paint_branch(painter, branch, index)
        painter.end()

    def _anchor(self, branch: Branch, index: int) -> tuple[QPointF, QPointF]:
        """Startpunkt am Kern und Endpunkt der Karte."""
        cx, cy = self._center.x(), self._center.y()
        side = 1 if branch.side >= 0 else -1
        # Karte (248 px) muss zwischen Kern und Fensterrand passen, sonst
        # wird der Text am Rand abgeschnitten.
        spread = max(190.0, min(380.0, self.width() / 2.0 - 300.0))
        slots = sum(1 for b in self._branches.values() if b.side == branch.side)
        # Äste vertikal fächern: bei einem Ast mittig, sonst gestaffelt.
        if slots <= 1:
            y = cy - max(60.0, self._core_radius * 0.35)
        else:
            step = min(150.0, self.height() * 0.24)
            y = cy - (slots - 1) * step / 2.0 + index * step
        start = QPointF(cx + side * self._core_radius * 0.55,
                        cy + (y - cy) * 0.18)
        end = QPointF(cx + side * spread, y)
        return start, end

    def _paint_branch(self, painter: QPainter, branch: Branch, index: int) -> None:
        progress = max(0.0, min(1.0, branch.progress))
        if progress <= 0.01:
            return
        start, end = self._anchor(branch, index)
        side = 1 if branch.side >= 0 else -1

        path = QPainterPath(start)
        ctrl_a = QPointF(start.x() + side * self._core_radius * 0.7, start.y())
        ctrl_b = QPointF(end.x() - side * 110.0, end.y())
        path.cubicTo(ctrl_a, ctrl_b, end)

        # Sichtbarer Teil der Kurve entsprechend dem Fortschritt.
        steps = 26
        visible = QPainterPath(path.pointAtPercent(0.0))
        for step in range(1, steps + 1):
            t = (step / steps) * progress
            visible.lineTo(path.pointAtPercent(min(0.999, t)))

        glow = QColor(C_AMBER_MID)
        glow.setAlpha(90)
        painter.setPen(QPen(glow, 4.5, Qt.SolidLine, Qt.RoundCap))
        painter.drawPath(visible)
        line = QColor(C_AMBER)
        line.setAlpha(230)
        painter.setPen(QPen(line, 1.4, Qt.SolidLine, Qt.RoundCap))
        painter.drawPath(visible)

        # Wandernder Lichtpunkt auf dem Ast.
        if progress > 0.15:
            dot = path.pointAtPercent(min(0.999, progress))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(C_AMBER_HOT))
            painter.drawEllipse(dot, 2.6, 2.6)
            halo = QColor(C_AMBER)
            halo.setAlpha(70)
            painter.setBrush(halo)
            painter.drawEllipse(dot, 7.0, 7.0)
            painter.setBrush(Qt.NoBrush)

        # Knotenkarte erst zeichnen, wenn der Ast fast angekommen ist.
        card_alpha = max(0.0, (progress - 0.45) / 0.55)
        if card_alpha > 0.01:
            self._paint_card(painter, branch, end, side, card_alpha)

    def _paint_card(self, painter: QPainter, branch: Branch, anchor: QPointF,
                    side: int, alpha: float) -> None:
        width = 248.0
        row_h = 20.0
        head_h = 26.0
        height = head_h + row_h * max(1, len(branch.nodes)) + 14.0
        x = anchor.x() if side > 0 else anchor.x() - width
        y = anchor.y() - head_h / 2.0
        rect = QRectF(x, y, width, height)

        painter.save()
        painter.setOpacity(alpha)
        panel = QColor(C_PANEL)
        panel.setAlpha(214)
        border = QColor(C_AMBER_MID)
        border.setAlpha(150)
        painter.setPen(QPen(border, 1.0))
        painter.setBrush(panel)
        painter.drawRoundedRect(rect, RADIUS_MD, RADIUS_MD)

        # Verbindungslinie Anker -> Karte
        base_font = QFont(painter.font())
        painter.setPen(QPen(border, 1.0))
        painter.drawLine(anchor, QPointF(x if side > 0 else x + width, anchor.y()))

        # Jede Art von Ast traegt ihr Symbol: System, Dateien, Gedaechtnis,
        # Recherche, Medien - so ist die Karte ohne Lesen einzuordnen.
        icon_color = QColor(C_AMBER)
        icon_color.setAlpha(int(220 * alpha))
        painter.setPen(icon_color)
        painter.setFont(icons.font(13))
        painter.drawText(
            QRectF(x + 13, y + 6, 16, head_h - 6),
            Qt.AlignCenter,
            icons.glyph(icons.BRANCH_ICONS.get(branch.key, "activity")),
        )

        title_font = QFont(base_font)
        title_font.setPointSizeF(8.6)
        title_font.setWeight(QFont.DemiBold)
        title_font.setLetterSpacing(QFont.AbsoluteSpacing, 1.6)
        painter.setFont(title_font)
        painter.setPen(QColor(C_AMBER_HOT))
        painter.drawText(
            QRectF(x + 33, y + 6, width - 47, head_h - 6),
            Qt.AlignLeft | Qt.AlignVCenter,
            branch.title.upper(),
        )

        row_font = QFont(base_font)
        row_font.setPointSizeF(8.2)
        row_font.setWeight(QFont.Normal)
        row_font.setLetterSpacing(QFont.AbsoluteSpacing, 0.9)
        painter.setFont(row_font)
        for index, (label, value) in enumerate(branch.nodes):
            row_y = y + head_h + 2 + index * row_h
            label_color = QColor(C_AMBER_DIM)
            label_color.setAlpha(int(210 * alpha))
            painter.setPen(label_color)
            painter.drawText(
                QRectF(x + 14, row_y, width * 0.48, row_h),
                Qt.AlignLeft | Qt.AlignVCenter,
                label.upper(),
            )
            value_color = QColor(C_AMBER_HOT if index == 0 else C_AMBER)
            value_color.setAlpha(int(235 * alpha))
            painter.setPen(value_color)
            painter.drawText(
                QRectF(x + width * 0.46, row_y, width * 0.50, row_h),
                Qt.AlignRight | Qt.AlignVCenter,
                value,
            )

        # Kleine Eckmarken - technische Anmutung wie im Referenzbild.
        painter.setPen(QPen(QColor(C_AMBER), 1.0))
        tick = 7.0
        painter.drawLine(QPointF(x, y), QPointF(x + tick, y))
        painter.drawLine(QPointF(x, y), QPointF(x, y + tick))
        painter.drawLine(QPointF(x + width, y + height),
                         QPointF(x + width - tick, y + height))
        painter.drawLine(QPointF(x + width, y + height),
                         QPointF(x + width, y + height - tick))
        painter.restore()
