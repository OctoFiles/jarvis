"""GIF-Menü: das JARVIS-GIF als zentrales Menü im Vordergrund.

GifHero zeigt hud_background.gif gross in der Mitte der App - mit
HUD-Rahmen (Ecken-Klammern), Status-Glow und angepasster
Abspielgeschwindigkeit je nach Zustand.

Die API ist kompatibel zum alten OrbWidget (set_state, set_level,
set_idle_animation, state), damit alle bestehenden Signal-
Verbindungen in main_window.py unveraendert weiterlaufen.
"""
from __future__ import annotations

import os
import time

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QMovie, QPainter, QPen
from PySide6.QtWidgets import QWidget

from jarvis.gui.jarvis_style import BG_COLOR, GIF_PATH, draw_hud_frame
from jarvis.gui.theme import C_ACCENT, C_ACCENT_BRIGHT, C_ACCENT_GLOW
from jarvis.utils.logger import log

# Zustand -> GIF-Abspielgeschwindigkeit in Prozent.
STATE_SPEED = {
    "idle": 60,
    "listening": 100,
    "thinking": 140,
    "speaking": 120,
}

# Zustand -> Rahmen-Glow (Tokens aus jarvis.gui.theme).
STATE_GLOW = {
    "idle": C_ACCENT,
    "listening": C_ACCENT_BRIGHT,
    "thinking": C_ACCENT_GLOW,
    "speaking": C_ACCENT_BRIGHT,
}

GIF_RATIO = 16.0 / 10.0  # 1440x900

WAKE_SPEED = 260
WAKE_SECONDS = 1.5
WAKE_TICK_MS = 33


def _release_movie(movie: QMovie) -> None:
    try:
        movie.stop()
        movie.deleteLater()
    except RuntimeError:
        pass


class GifHero(QWidget):
    """Das GIF als Menü-Mittelpunkt im Vordergrund."""

    def __init__(self, gif_path: str = GIF_PATH, parent=None) -> None:
        super().__init__(parent)
        self._state = "idle"
        self._level = 0.0
        self._idle_anim = True
        self._wake_until = 0.0
        self._movie: QMovie | None = None
        self._has_movie = False
        self._wake_timer = QTimer(self)
        self._wake_timer.setInterval(WAKE_TICK_MS)
        self._wake_timer.timeout.connect(self._wake_tick)
        if gif_path and os.path.isfile(gif_path):
            try:
                movie = QMovie(gif_path)
                if movie.isValid():
                    movie.setParent(self)
                    movie.setCacheMode(QMovie.CacheNone)
                    movie.setSpeed(STATE_SPEED["idle"])
                    movie.frameChanged.connect(self._on_frame)
                    movie.start()
                    self._movie = movie
                    self._has_movie = True
                    self.destroyed.connect(
                        lambda _obj=None, _m=movie: _release_movie(_m))
            except Exception:
                log.exception("GIF konnte nicht geladen werden: %s", gif_path)
                self._movie = None
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setMinimumSize(420, 280)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._movie is not None:
            try:
                paused = self._state == "idle" and not self._idle_anim
                self._movie.setPaused(paused)
                if not paused:
                    self._movie.setSpeed(STATE_SPEED[self._state])
            except Exception:
                pass

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        if self._movie is not None:
            try:
                self._movie.setPaused(True)
            except Exception:
                pass

    def _on_frame(self, _frame: int) -> None:
        try:
            self.update()
        except RuntimeError:
            pass

    # ---- Orb-kompatible API -------------------------------------------
    def sizeHint(self) -> QSize:
        return QSize(560, 360)

    def set_idle_animation(self, enabled: bool) -> None:
        self._idle_anim = bool(enabled)
        if self._movie is None:
            return
        try:
            if not self.isVisible():
                return
            if enabled:
                self._movie.setPaused(False)
            elif self._state == "idle":
                self._movie.setPaused(True)
        except Exception:
            pass

    def set_state(self, state: str) -> None:
        if state not in STATE_SPEED:
            state = "idle"
        self._state = state
        if self._movie is not None:
            try:
                if state == "idle" and not self._idle_anim:
                    self._movie.setPaused(True)
                elif self.isVisible():
                    self._movie.setPaused(False)
                    self._movie.setSpeed(STATE_SPEED[state])
            except Exception:
                pass
        self.update()

    def state(self) -> str:
        return self._state

    def set_level(self, value: float) -> None:
        try:
            self._level = max(0.0, min(1.0, float(value) * 6.0))
        except Exception:
            self._level = 0.0

    def wake_pulse(self) -> None:
        self._wake_until = time.perf_counter() + WAKE_SECONDS
        if self._movie is not None and self.isVisible():
            try:
                self._movie.setPaused(False)
                self._movie.setSpeed(WAKE_SPEED)
            except RuntimeError:
                pass
        if not self._wake_timer.isActive():
            self._wake_timer.start()
        self.update()

    def _wake_tick(self) -> None:
        if time.perf_counter() >= self._wake_until:
            self._wake_timer.stop()
            self._wake_until = 0.0
            if self._movie is not None:
                try:
                    paused = (not self.isVisible()
                              or (self._state == "idle" and not self._idle_anim))
                    self._movie.setPaused(paused)
                    if not paused:
                        self._movie.setSpeed(STATE_SPEED[self._state])
                except RuntimeError:
                    pass
        self.update()

    # ---- Zeichnen ------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()

        # Flaeche fuers GIF (16:10, zentriert, mit Rand fuers HUD).
        margin = 10
        avail_w, avail_h = w - margin * 2, h - margin * 2
        if avail_w / avail_h > GIF_RATIO:
            gh = avail_h
            gw = int(gh * GIF_RATIO)
        else:
            gw = avail_w
            gh = int(gw / GIF_RATIO)
        gx = (w - gw) // 2
        gy = (h - gh) // 2

        # Hintergrund der Hero-Flaeche (dunkel, falls GIF fehlt).
        painter.fillRect(self.rect(), BG_COLOR)

        if self._movie is not None:
            pixmap = self._movie.currentPixmap()
            if not pixmap.isNull():
                scaled = pixmap.scaled(
                    QSize(max(1, gw), max(1, gh)),
                    Qt.IgnoreAspectRatio,
                    Qt.SmoothTransformation,
                )
                painter.drawPixmap(gx, gy, scaled)

        # HUD-Rahmen mit Ecken-Klammern um das GIF.
        glow = QColor(STATE_GLOW.get(self._state, C_ACCENT))
        frame_rect = QRectF(gx - 3.0, gy - 3.0, gw + 6.0, gh + 6.0)
        frame_alpha = min(255, int(130 + 110 * self._level))
        draw_hud_frame(
            painter, frame_rect,
            corner=26, line=1.0,
            frame_alpha=frame_alpha, corner_alpha=240,
            accent=glow,
        )
        self._draw_wake(painter, gx, gy, gw, gh)
        self._level *= 0.92
        painter.end()

    def _draw_wake(self, painter: QPainter, gx: int, gy: int,
                   gw: int, gh: int) -> None:
        if self._wake_until <= 0.0:
            return
        left = self._wake_until - time.perf_counter()
        if left <= 0.0:
            return
        prog = 1.0 - left / WAKE_SECONDS
        cx = gx + gw / 2.0
        cy = gy + gh / 2.0
        radius = min(gw, gh) * (0.12 + 0.88 * prog)
        ring = QColor(STATE_GLOW.get(self._state, C_ACCENT_GLOW))
        ring.setAlpha(int(220 * max(0.0, 1.0 - prog)))
        pen = QPen(ring)
        pen.setWidthF(1.5 + 3.5 * (1.0 - prog))
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QRectF(cx - radius, cy - radius,
                                   radius * 2, radius * 2))
        if prog < 0.35:
            flash = QColor(C_ACCENT_GLOW)
            flash.setAlpha(int(70 * (1.0 - prog / 0.35)))
            painter.fillRect(self.rect(), flash)
