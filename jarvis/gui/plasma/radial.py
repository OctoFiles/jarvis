"""Radiales Schnellmenü rund um den Plasmakern.

Die Knöpfe sind die ganz normalen QPushButton-Instanzen der Anwendung -
das Menü legt sie nur kreisförmig um den Kern und blendet sie mit einer
kurzen Geometrie-/Deckkraft-Animation ein und aus. Dadurch bleiben alle
bestehenden Signale unverändert gültig.
"""
from __future__ import annotations

import math

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPropertyAnimation,
    QRect,
    Qt,
    QTimer,
)
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QPushButton,
    QWidget,
)

from jarvis.gui.plasma.palette import C_AMBER, C_AMBER_FAINT, rgba

_MENU_CSS = f"""
QPushButton {{
    background-color: {rgba('#140c05', 235)};
    color: {C_AMBER};
    border: 1px solid {rgba(C_AMBER, 150)};
    border-radius: 22px;
    font-family: "Segoe UI Symbol", "Segoe UI";
    font-size: 12pt;
    padding: 0px;
}}
QPushButton:hover {{
    background-color: {rgba(C_AMBER, 40)};
    border-color: {C_AMBER};
    color: #fff3dc;
}}
QPushButton:checked {{
    background-color: {rgba(C_AMBER, 70)};
    border-color: {C_AMBER};
    color: #fff3dc;
}}
QPushButton:disabled {{ color: {C_AMBER_FAINT}; border-color: {C_AMBER_FAINT}; }}
"""

BUTTON_SIZE = 44


class RadialMenu(QWidget):
    """Kreisförmig angeordnete Schnellaktionen."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setStyleSheet(_MENU_CSS)
        self._buttons: list[QPushButton] = []
        self._anims: list[QPropertyAnimation] = []
        self._effects: list[QGraphicsOpacityEffect] = []
        self._open = False
        self._center = QPoint(0, 0)
        self._radius = 150
        # Nach dem Schließen wird das Overlay ausgeblendet. Sonst bliebe ein
        # unsichtbares, aber mausempfindliches Rechteck über dem ganzen
        # Fenster liegen - dann öffnet der Kern das Menü nur noch einmal.
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide_if_closed)
        self.hide()

    # ------------------------------------------------------------------
    def add_button(self, button: QPushButton) -> None:
        button.setParent(self)
        button.setFixedSize(BUTTON_SIZE, BUTTON_SIZE)
        button.setCursor(Qt.PointingHandCursor)
        button.hide()
        self._buttons.append(button)

    @property
    def buttons(self) -> list[QPushButton]:
        return list(self._buttons)

    def is_open(self) -> bool:
        return self._open

    # ------------------------------------------------------------------
    def open_at(self, center: QPoint, radius: int) -> None:
        self._center = center
        self._radius = radius
        count = max(1, len(self._buttons))
        # 300°-Bogen, unten bleibt Platz für die Eingabeleiste.
        start = math.radians(-150)
        step = math.radians(300) / count
        self._hide_timer.stop()
        self.show()
        self.raise_()
        for index, button in enumerate(self._buttons):
            angle = start + step * index
            target = QPoint(
                int(center.x() + math.cos(angle) * radius - BUTTON_SIZE / 2),
                int(center.y() + math.sin(angle) * radius - BUTTON_SIZE / 2),
            )
            button.show()
            button.raise_()
            self._animate(button, target, fade_to=0.92)
        self._open = True

    def close_menu(self) -> None:
        if not self._open:
            return
        for button in self._buttons:
            self._animate(button, self._center, fade_to=0.0, hide_after=True)
        self._open = False
        # Kurz warten, bis die Ausblendung durch ist, dann das Overlay selbst
        # verstecken (siehe Kommentar im __init__).
        self._hide_timer.start(240)

    def _hide_if_closed(self) -> None:
        if self._open:
            return
        for button in self._buttons:
            button.hide()
        self.hide()

    def reposition(self, center: QPoint, radius: int) -> None:
        self._center = center
        self._radius = radius
        if self._open:
            self.open_at(center, radius)

    # ------------------------------------------------------------------
    def _effect_for(self, button: QPushButton) -> QGraphicsOpacityEffect:
        effect = button.graphicsEffect()
        if not isinstance(effect, QGraphicsOpacityEffect):
            effect = QGraphicsOpacityEffect(button)
            button.setGraphicsEffect(effect)
            self._effects.append(effect)
        return effect

    def _animate(self, button: QPushButton, target: QPoint, fade_to: float,
                 hide_after: bool = False) -> None:
        effect = self._effect_for(button)
        geo = QPropertyAnimation(button, b"geometry", self)
        geo.setDuration(260 if fade_to > 0 else 190)
        geo.setEasingCurve(QEasingCurve.OutCubic)
        geo.setStartValue(QRect(button.x(), button.y(), BUTTON_SIZE, BUTTON_SIZE))
        geo.setEndValue(QRect(target.x(), target.y(), BUTTON_SIZE, BUTTON_SIZE))
        geo.start()
        self._anims.append(geo)

        fade = QPropertyAnimation(effect, b"opacity", self)
        fade.setDuration(220 if fade_to > 0 else 160)
        fade.setStartValue(effect.opacity())
        fade.setEndValue(fade_to)
        if hide_after:
            fade.finished.connect(button.hide)
        fade.start()
        self._anims.append(fade)

        # Aufräumen: fertige Animationen nicht ewig halten.
        geo.finished.connect(lambda a=geo: self._drop(a))
        fade.finished.connect(lambda a=fade: self._drop(a))

    def _drop(self, anim: QPropertyAnimation) -> None:
        try:
            self._anims.remove(anim)
        except ValueError:
            pass
        anim.deleteLater()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        # Klick neben die Knöpfe schließt das Menü (der Stage fängt den
        # Rest ab, hier zählt nur der leere Bereich des Menüs selbst).
        self.close_menu()
        super().mousePressEvent(event)
