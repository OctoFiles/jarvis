"""Qt-Fenster und Zeichnung der Dynamic Bar.

Die Bar ist ein frameless, klick-durchlaessiges Overlay am oberen
Bildschirmrand. Sie zeichnet alle Zustaende selbst (QPainter), damit Form,
Glow und Uebergaenge exakt zusammenpassen und keine zusaetzlichen
Abhaengigkeiten noetig sind.

Wichtig fuer die Integration:

* Alle Methoden muessen im GUI-Thread laufen. Der
  :class:`~jarvis.gui.dynamic_bar.controller.DynamicBarController` stellt das
  ueber Qt-Signale sicher.
* Die Bar blockiert nie: keine Wartezeiten, kein I/O im paintEvent, keine
  verschachtelten Event-Loops. Animationen laufen ueber einen QTimer.
"""
from __future__ import annotations

import math
import shutil
import time
from collections import deque
from typing import Deque, Dict, Optional

from PySide6.QtCore import (
    QEasingCurve,
    QFileInfo,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QFileIconProvider, QWidget

from jarvis.gui import icons
from jarvis.gui.dynamic_bar.state import BarState, BarView
from jarvis.gui.plasma.palette import C_AMBER, C_ERR, C_OK, C_TEXT, C_TEXT_DIM, C_TEXT_MUTED

# Rand fuer den weichen Schein um die Kapsel.
GLOW = 18
FPS_ACTIVE_MS = 16
FPS_IDLE_MS = 50
GEOMETRY_MS = 300
FADE_MS = 200

# Groesse des sichtbaren Koerpers je Zustand (ohne Glow-Rand).
SIZE_BY_STATE: Dict[BarState, tuple[int, int]] = {
    BarState.IDLE: (150, 34),
    BarState.LISTENING: (300, 62),
    BarState.PROCESSING: (440, 82),
    BarState.SPEAKING: (344, 70),
    BarState.VOLUME: (332, 88),
    BarState.APP_LAUNCH: (364, 86),
    BarState.MUSIC: (412, 98),
    BarState.SUCCESS: (352, 78),
    BarState.ERROR: (432, 98),
    BarState.NOTIFICATION: (452, 102),
}

_ACCENTS = {
    BarState.IDLE: C_AMBER,
    BarState.LISTENING: C_AMBER,
    BarState.PROCESSING: C_AMBER,
    BarState.SPEAKING: C_AMBER,
    BarState.VOLUME: C_AMBER,
    BarState.APP_LAUNCH: C_AMBER,
    BarState.MUSIC: C_AMBER,
    BarState.SUCCESS: C_OK,
    BarState.ERROR: C_ERR,
    BarState.NOTIFICATION: C_AMBER,
}


def _clip(text: str, limit: int = 240) -> str:
    """Kurzt beliebige Tool-Texte fuer die Anzeige (ohne Zeilenumbrueche)."""
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        value = value[: limit - 1].rstrip() + "…"
    return value


class DynamicBar(QWidget):
    """Animierte Statuskapsel am oberen Rand des Hauptbildschirms."""

    def __init__(self, parent: Optional[QWidget] = None,
                 hide_when_idle: bool = False,
                 idle_timeout_seconds: float = 10.0) -> None:
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.Tool,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._view = BarView(BarState.IDLE, title="Jarvis")
        self._hide_when_idle = bool(hide_when_idle)
        self._idle_timeout_ms = self._seconds_to_ms(idle_timeout_seconds)
        self._fading_out = False
        self._scale = 1.0
        self._phase = 0.0
        self._fade = 1.0
        self._input_level = 0.0
        self._output_level = 0.0
        self._levels: Deque[float] = deque(maxlen=32)
        self._last_tick = time.perf_counter()
        self._icon_font_ok = icons.available()
        self._app_icon_cache: Dict[str, Optional[QPixmap]] = {}

        self._geom_anim = QPropertyAnimation(self, b"geometry", self)
        self._geom_anim.setDuration(GEOMETRY_MS)
        self._geom_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._opacity_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._opacity_anim.setDuration(FADE_MS)
        self._opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._opacity_anim.finished.connect(self._hide_after_fade)

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._on_idle_timeout)

        self._timer = QTimer(self)
        self._timer.setInterval(FPS_IDLE_MS)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------------
    # Oeffentliche API (wird vom Controller benutzt)
    # ------------------------------------------------------------------
    @property
    def view(self) -> BarView:
        return self._view

    def apply(self, view: BarView) -> None:
        """Uebernimmt eine View und blendet sie weich ein."""
        if not isinstance(view, BarView):
            return
        changed = view.state != self._view.state
        self._view = view
        if view.state == BarState.APP_LAUNCH:
            # Symbolpfad einmal ausserhalb des paintEvent aufloesen (kein I/O
            # im Zeichenpfad).
            self._ensure_app_icon(str(view.meta.get("app") or view.title or ""))
        if view.state != BarState.IDLE:
            self._levels.clear()

        if not self.isVisible():
            self._scale = self._compute_scale()
            self.setGeometry(self._target_rect())
            self.setWindowOpacity(0.0)
            self.show()
            self.raise_()
            self._fade_in()
        else:
            self._retarget()
            # Ein Ereignis waehrend des Ausblendens holt die Bar sofort zurueck.
            if self._fading_out or self.windowOpacity() < 0.999:
                self._fade_in()

        if changed:
            self._fade = 0.0
        self._restart_idle_countdown()
        self.update()
        self._sync_timer()

    def show_idle(self) -> None:
        self.apply(BarView(BarState.IDLE, title="Jarvis"))

    def set_hide_when_idle(self, value: bool) -> None:
        """Ruhezustand-Ausblenden ein-/ausschalten (Zeitlimit siehe unten)."""
        self._hide_when_idle = bool(value)
        if self._hide_when_idle:
            if self._view.state == BarState.IDLE and self.isVisible():
                self._idle_timer.start(self._idle_timeout_ms)
            return
        self._idle_timer.stop()
        if self._view.state == BarState.IDLE:
            if not self.isVisible():
                self.apply(self._view)
            elif self._fading_out or self.windowOpacity() < 0.999:
                self._fade_in()

    def set_idle_timeout_seconds(self, seconds: float) -> None:
        """Zeit bis zum Ausblenden im Ruhezustand aendern (Sekunden)."""
        self._idle_timeout_ms = self._seconds_to_ms(seconds)
        if (self._hide_when_idle and self._view.state == BarState.IDLE
                and self.isVisible()):
            self._idle_timer.start(self._idle_timeout_ms)

    def set_input_level(self, level: float) -> None:
        """Mikrofon-Pegel (RMS) fuer die Listening-Wellenform."""
        self._input_level = self._clamp_level(level)
        self._levels.append(self._input_level)

    def set_output_level(self, level: float) -> None:
        """Lautstaerke der laufenden Sprachausgabe."""
        self._output_level = self._clamp_level(level)
        self._levels.append(self._output_level)

    def follow_primary_screen(self) -> None:
        """Nach Aufloesungs-/Monitorwechsel neu ausrichten."""
        if not self.isVisible():
            return
        self._scale = self._compute_scale()
        self._geom_anim.stop()
        self.setGeometry(self._target_rect())

    def shutdown(self) -> None:
        """Timer und Animationen stoppen, Fenster ausblenden."""
        try:
            self._timer.stop()
            self._idle_timer.stop()
            self._geom_anim.stop()
            self._opacity_anim.stop()
        except RuntimeError:
            pass
        self.hide()

    # ------------------------------------------------------------------
    # Animation / Geometrie
    # ------------------------------------------------------------------
    @staticmethod
    def _clamp_level(value: float) -> float:
        try:
            return max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def _seconds_to_ms(seconds: float) -> int:
        try:
            value = float(seconds)
        except (TypeError, ValueError):
            value = 10.0
        return max(1000, int(value * 1000))

    def _compute_scale(self) -> float:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return 1.0
        try:
            dpi = float(screen.logicalDotsPerInch())
        except Exception:
            dpi = 96.0
        # Bei 4K/150 % waechst die Bar mit, bleibt aber in Grenzen.
        return max(0.85, min(2.0, dpi / 96.0))

    def target_size(self) -> tuple[int, int]:
        """Sichtbare Zielgroesse (inkl. Glow) - auch fuer Tests."""
        width, height = SIZE_BY_STATE.get(self._view.state, SIZE_BY_STATE[BarState.IDLE])
        margin = int(round(GLOW * self._scale))
        return (int(round(width * self._scale)) + 2 * margin,
                int(round(height * self._scale)) + 2 * margin)

    def _target_rect(self) -> QRect:
        width, height = self.target_size()
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return QRect(0, 0, width, height)
        area = screen.availableGeometry()
        x = area.center().x() - width // 2
        y = area.top() + int(round(8 * self._scale))
        x = max(area.left(), min(x, area.right() - width))
        y = max(area.top(), min(y, area.bottom() - height))
        return QRect(int(x), int(y), int(width), int(height))

    def _retarget(self) -> None:
        target = self._target_rect()
        if self.geometry() == target:
            return
        self._geom_anim.stop()
        self._geom_anim.setStartValue(self.geometry())
        self._geom_anim.setEndValue(target)
        self._geom_anim.start()

    def _fade_in(self) -> None:
        self._fading_out = False
        self._opacity_anim.stop()
        self._opacity_anim.setStartValue(max(0.0, self.windowOpacity()))
        self._opacity_anim.setEndValue(1.0)
        self._opacity_anim.start()

    def _fade_out(self) -> None:
        if not self.isVisible():
            return
        self._fading_out = True
        self._opacity_anim.stop()
        self._opacity_anim.setStartValue(max(0.0, self.windowOpacity()))
        self._opacity_anim.setEndValue(0.0)
        self._opacity_anim.start()

    def _hide_after_fade(self) -> None:
        if (self._fading_out and self._hide_when_idle
                and self._view.state == BarState.IDLE):
            self._idle_timer.stop()
            self._timer.stop()
            self.hide()

    def _restart_idle_countdown(self) -> None:
        """Nach der letzten Aktion neu zaehlen; bei Nicht-IDLE pausieren."""
        if not self._hide_when_idle or self._view.state != BarState.IDLE:
            self._idle_timer.stop()
            return
        self._idle_timer.start(self._idle_timeout_ms)

    def _on_idle_timeout(self) -> None:
        if (self._hide_when_idle and self._view.state == BarState.IDLE
                and self.isVisible()):
            self._fade_out()

    def _sync_timer(self) -> None:
        if not self.isVisible():
            self._timer.stop()
            return
        interval = FPS_ACTIVE_MS if (
            self._view.state != BarState.IDLE or self._fade < 1.0) else FPS_IDLE_MS
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)
        if not self._timer.isActive():
            self._last_tick = time.perf_counter()
            self._timer.start()

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(0.1, max(0.001, now - self._last_tick))
        self._last_tick = now
        self._phase = (self._phase + dt) % 1000.0
        if self._fade < 1.0:
            self._fade = min(1.0, self._fade + dt * 5.0)
        # Pegel klingen ab, damit die Welle nach dem Sprechen zur Ruhe kommt.
        decay = math.exp(-3.2 * dt)
        self._input_level *= decay
        self._output_level *= decay
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt-Namensschema
        super().showEvent(event)
        self._last_tick = time.perf_counter()
        self._sync_timer()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()

    # ------------------------------------------------------------------
    # Zeichnung
    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        inset = GLOW * self._scale
        body = QRectF(inset, inset,
                      self.width() - 2 * inset, self.height() - 2 * inset)
        if body.width() < 80 * self._scale or body.height() < 20 * self._scale:
            painter.end()
            return

        accent = _ACCENTS.get(self._view.state, C_AMBER)
        radius = max(10.0 * self._scale,
                     min(body.height() / 2.0, 34.0 * self._scale))
        path = QPainterPath()
        path.addRoundedRect(body, radius, radius)

        # Weicher Schein: mehrere breite Striche mit kleiner Deckkraft.
        for step in (4.0, 2.6, 1.4):
            color = QColor(accent)
            color.setAlpha(int(10 + 5 * (4.0 - step)))
            pen = QPen(color)
            pen.setWidthF(step * self._scale)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)

        # Dunkle, leicht warme Glasflaeche.
        background = QLinearGradient(body.topLeft(), body.bottomLeft())
        background.setColorAt(0.0, QColor(24, 16, 9, 247))
        background.setColorAt(0.55, QColor(12, 8, 5, 250))
        background.setColorAt(1.0, QColor(5, 4, 3, 252))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(background)
        painter.drawPath(path)

        border = QColor(accent)
        border.setAlpha(80)
        pen = QPen(border)
        pen.setWidthF(max(1.0, 1.0 * self._scale))
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

        # Feine Lichtkante oben: laesst die Kapsel plastisch wirken.
        painter.save()
        painter.setClipPath(path)
        highlight = QLinearGradient(body.topLeft(), body.topRight())
        highlight.setColorAt(0.0, QColor(255, 240, 214, 0))
        highlight.setColorAt(0.5, QColor(255, 240, 214, 46))
        highlight.setColorAt(1.0, QColor(255, 240, 214, 0))
        painter.setPen(QPen(highlight, max(1.0, 1.2 * self._scale)))
        painter.drawLine(QPointF(body.left(), body.top() + 0.8 * self._scale),
                         QPointF(body.right(), body.top() + 0.8 * self._scale))
        painter.restore()

        painter.save()
        painter.setClipPath(path)
        painter.setOpacity(0.18 + 0.82 * self._fade)
        paint = getattr(self, f"_paint_{self._view.state.value}", None)
        if paint is not None:
            paint(painter, body)
        painter.restore()
        painter.end()

    # ---- Helfer ------------------------------------------------------
    def _px(self, value: float) -> float:
        return value * self._scale

    def _font(self, px: float, bold: bool = False,
              letter_spacing: float = 0.0) -> QFont:
        font = QFont("Segoe UI Variable Text")
        font.setPixelSize(max(8, int(round(px * self._scale))))
        font.setWeight(QFont.Weight.DemiBold if bold else QFont.Weight.Normal)
        if letter_spacing:
            font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing,
                                  letter_spacing * self._scale)
        return font

    def _elide(self, text: str, font: QFont, width: float) -> str:
        metrics = QFontMetrics(font)
        return metrics.elidedText(
            _clip(text), Qt.TextElideMode.ElideRight, max(0, int(width)))

    def _text(self, painter: QPainter, rect: QRectF, text: str, font: QFont,
              color: str, flags: int = int(Qt.AlignmentFlag.AlignLeft
                                          | Qt.AlignmentFlag.AlignVCenter)) -> None:
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(rect, flags, text)

    def _wrapped(self, painter: QPainter, rect: QRectF, text: str,
                 font: QFont, color: str) -> None:
        painter.setFont(font)
        painter.setPen(QColor(color))
        flags = (int(Qt.AlignmentFlag.AlignLeft)
                 | int(Qt.AlignmentFlag.AlignTop)
                 | int(Qt.TextFlag.TextWordWrap))
        painter.drawText(rect, flags, _clip(text, 400))

    def _icon_circle(self, painter: QPainter, center: QPointF, diameter: float,
                     name: str, accent: str, pixmap: Optional[QPixmap] = None,
                     glyph_px: float = 19.0) -> None:
        radius = diameter / 2.0
        fill = QColor(accent)
        fill.setAlpha(28)
        stroke = QColor(accent)
        stroke.setAlpha(96)
        painter.setBrush(fill)
        painter.setPen(QPen(stroke, max(1.0, self._scale)))
        painter.drawEllipse(center, radius, radius)

        if pixmap is not None and not pixmap.isNull():
            size = int(diameter * 0.62)
            target = QRectF(center.x() - size / 2.0, center.y() - size / 2.0,
                            size, size)
            painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
            return

        if self._icon_font_ok:
            painter.setFont(icons.font(int(glyph_px * self._scale)))
            painter.setPen(QColor(accent))
            painter.drawText(
                QRectF(center.x() - radius, center.y() - radius,
                       diameter, diameter),
                int(Qt.AlignmentFlag.AlignCenter),
                icons.glyph(name, "\u25cf"),
            )
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(accent))
            painter.drawEllipse(center, radius * 0.34, radius * 0.34)

    def _progress_track(self, painter: QPainter, rect: QRectF,
                        ratio: float, accent: str) -> None:
        radius = rect.height() / 2.0
        base = QColor(255, 255, 255, 26)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(base)
        painter.drawRoundedRect(rect, radius, radius)

        ratio = max(0.0, min(1.0, float(ratio)))
        if ratio <= 0.0:
            return
        width = max(rect.height(), rect.width() * ratio)
        fill = QRectF(rect.left(), rect.top(), width, rect.height())
        gradient = QLinearGradient(fill.topLeft(), fill.topRight())
        gradient.setColorAt(0.0, QColor(accent))
        hot = QColor(accent)
        hot = hot.lighter(130)
        gradient.setColorAt(1.0, hot)
        painter.setBrush(gradient)
        painter.drawRoundedRect(fill, radius, radius)

    # ---- Zustaende ---------------------------------------------------
    def _paint_idle(self, painter: QPainter, body: QRectF) -> None:
        center = QPointF(body.left() + self._px(25), body.center().y())
        breath = 0.5 + 0.5 * math.sin(self._phase * 1.5)
        halo = QColor(_ACCENTS[BarState.IDLE])
        halo.setAlpha(int(22 + 46 * breath))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(center, self._px(7.5), self._px(7.5))
        painter.setBrush(QColor(255, 214, 160, int(210 + 45 * breath)))
        painter.drawEllipse(center, self._px(3.2), self._px(3.2))

        font = self._font(11, bold=True, letter_spacing=2.4)
        self._text(painter,
                   QRectF(body.left() + self._px(41), body.top(),
                          body.width() - self._px(52), body.height()),
                   "JARVIS", font, C_TEXT_DIM)

    def _paint_voice(self, painter: QPainter, body: QRectF,
                     speaking: bool) -> None:
        accent = _ACCENTS[BarState.SPEAKING if speaking else BarState.LISTENING]
        center = QPointF(body.left() + self._px(34), body.center().y())
        self._icon_circle(painter, center, self._px(34),
                          "volume" if speaking else "mic", accent,
                          glyph_px=19)

        text_left = body.left() + self._px(62)
        text_width = body.width() - self._px(62) - self._px(98)
        title = "Jarvis spricht" if speaking else "Höre zu"
        detail = ("Antwort wird ausgegeben" if speaking
                  else (self._view.detail or "Ich bin ganz Ohr"))
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(9), text_width,
                          self._px(22)),
                   self._elide(title, self._font(14, bold=True), text_width),
                   self._font(14, bold=True), C_TEXT)
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(29), text_width,
                          self._px(18)),
                   self._elide(detail, self._font(10), text_width),
                   self._font(10), C_TEXT_MUTED)

        wave = QRectF(body.right() - self._px(88), body.top() + self._px(8),
                      self._px(70), body.height() - self._px(16))
        self._paint_wave(painter, wave, speaking)

    def _paint_wave(self, painter: QPainter, rect: QRectF,
                    speaking: bool) -> None:
        level = self._output_level if speaking else self._input_level
        amount = min(1.0, level * (3.4 if speaking else 6.0))
        count = 7
        bar_width = max(2.0, self._px(3.0))
        gap = max(2.0, self._px(4.0))
        total = count * bar_width + (count - 1) * gap
        x = rect.center().x() - total / 2.0
        accent = QColor(_ACCENTS[BarState.SPEAKING if speaking
                                 else BarState.LISTENING])
        accent.setAlpha(int(110 + 130 * amount))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        for index in range(count):
            wave = 0.45 + 0.55 * abs(
                math.sin(self._phase * 3.4 + index * 0.85))
            height = max(self._px(3.0),
                         rect.height() * (0.12 + 0.82 * amount * wave))
            top = rect.center().y() - height / 2.0
            painter.drawRoundedRect(
                QRectF(x, top, bar_width, height),
                bar_width / 2.0, bar_width / 2.0,
            )
            x += bar_width + gap

    def _paint_processing(self, painter: QPainter, body: QRectF) -> None:
        accent = _ACCENTS[BarState.PROCESSING]
        center = QPointF(body.left() + self._px(34), body.center().y())
        radius = self._px(13)
        painter.setPen(Qt.PenStyle.NoPen)
        fill = QColor(accent)
        fill.setAlpha(22)
        painter.setBrush(fill)
        painter.drawEllipse(center, radius, radius)

        rotating = QPen(QColor(accent), max(1.8, self._px(2.4)))
        rotating.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(rotating)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        start = int((self._phase * 260.0) % 360.0)
        painter.drawArc(QRectF(center.x() - radius, center.y() - radius,
                              radius * 2, radius * 2),
                        start * 16, int(110 * 16))
        dim = QColor(accent)
        dim.setAlpha(48)
        painter.setPen(QPen(dim, max(1.4, self._px(2.0))))
        painter.drawArc(QRectF(center.x() - radius, center.y() - radius,
                              radius * 2, radius * 2),
                        0, 360 * 16)

        text_left = body.left() + self._px(62)
        text_width = body.width() - self._px(78)
        title = "Verarbeite …"
        detail = self._view.detail or "Anfrage wird bearbeitet"
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(8), text_width,
                          self._px(20)),
                   self._elide(title, self._font(12, bold=True), text_width),
                   self._font(12, bold=True), C_TEXT)
        # Gesprochenes wird hier zweizeilig und groesser lesbar angezeigt.
        self._wrapped(painter,
                      QRectF(text_left, body.top() + self._px(29), text_width,
                             body.height() - self._px(38)),
                      detail, self._font(11), C_TEXT_DIM)

    def _paint_volume(self, painter: QPainter, body: QRectF) -> None:
        accent = _ACCENTS[BarState.VOLUME]
        center = QPointF(body.left() + self._px(34), body.top() + self._px(32))
        self._icon_circle(painter, center, self._px(34),
                          "mute" if self._view.muted else "volume", accent,
                          glyph_px=19)

        text_left = body.left() + self._px(62)
        title_width = body.width() - self._px(62) - self._px(96)
        title = self._view.title or "Systemlautstärke"
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(14), title_width,
                          self._px(20)),
                   self._elide(title, self._font(12, bold=True), title_width),
                   self._font(12, bold=True), C_TEXT)

        percent = int(round(max(0.0, min(100.0, self._view.value))))
        value_text = f"{percent} %"
        value_font = self._font(18, bold=True)
        self._text(painter,
                   QRectF(body.right() - self._px(102),
                          body.top() + self._px(9), self._px(84),
                          self._px(28)),
                   value_text, value_font, C_TEXT,
                   int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        if self._view.muted:
            self._text(painter,
                       QRectF(body.right() - self._px(102),
                              body.top() + self._px(35), self._px(84),
                              self._px(16)),
                       "Stumm", self._font(9, bold=True), C_ERR,
                       int(Qt.AlignmentFlag.AlignRight
                           | Qt.AlignmentFlag.AlignVCenter))

        track = QRectF(body.left() + self._px(20),
                       body.bottom() - self._px(24),
                       body.width() - self._px(40),
                       self._px(7))
        self._progress_track(painter, track, percent / 100.0, accent)
        if percent > 0:
            knob_x = track.left() + max(track.height(),
                                        track.width() * percent / 100.0)
            knob = QColor(accent).lighter(145)
            painter.setPen(QPen(QColor(255, 240, 214, 220),
                                max(1.0, self._px(1.0))))
            painter.setBrush(knob)
            painter.drawEllipse(QPointF(knob_x, track.center().y()),
                                self._px(5.6), self._px(5.6))

    def _paint_app_launch(self, painter: QPainter, body: QRectF) -> None:
        accent = _ACCENTS[BarState.APP_LAUNCH]
        app = str(self._view.meta.get("app") or self._view.title or "")
        center = QPointF(body.left() + self._px(36), body.center().y())
        pixmap = self._app_icon_cache.get(app.strip().lower())
        self._icon_circle(painter, center, self._px(38), "open", accent,
                          pixmap=pixmap, glyph_px=21)

        text_left = body.left() + self._px(66)
        text_width = body.width() - self._px(88)
        title = self._view.title or "Anwendung"
        detail = self._view.detail or "Wird gestartet …"
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(14), text_width,
                          self._px(22)),
                   self._elide(title, self._font(14, bold=True), text_width),
                   self._font(14, bold=True), C_TEXT)
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(38), text_width,
                          self._px(18)),
                   self._elide(detail, self._font(10), text_width),
                   self._font(10), C_TEXT_MUTED)

    def _ensure_app_icon(self, app: str) -> Optional[QPixmap]:
        key = app.strip().lower()
        if not key:
            return None
        if key in self._app_icon_cache:
            return self._app_icon_cache[key]
        pixmap: Optional[QPixmap] = None
        try:
            candidates = [key]
            if not key.endswith(".exe"):
                candidates.append(key + ".exe")
            path = ""
            for candidate in candidates:
                path = shutil.which(candidate) or ""
                if path:
                    break
            if path:
                icon = QFileIconProvider().icon(QFileInfo(path))
                if not icon.isNull():
                    pixmap = icon.pixmap(int(self._px(30)), int(self._px(30)))
        except Exception:
            pixmap = None
        self._app_icon_cache[key] = pixmap
        return pixmap

    def _paint_music(self, painter: QPainter, body: QRectF) -> None:
        accent = _ACCENTS[BarState.MUSIC]
        playing = bool(self._view.meta.get("playing", True))
        center = QPointF(body.left() + self._px(36), body.top() + self._px(36))
        self._icon_circle(painter, center, self._px(38),
                          "play" if playing else "stop", accent, glyph_px=20)

        text_left = body.left() + self._px(66)
        text_width = body.width() - self._px(88)
        title = self._view.title or "Musik"
        artist = self._view.detail or ""
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(16), text_width,
                          self._px(22)),
                   self._elide(title, self._font(14, bold=True), text_width),
                   self._font(14, bold=True), C_TEXT)
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(39), text_width,
                          self._px(17)),
                   self._elide(artist, self._font(10), text_width),
                   self._font(10), C_TEXT_MUTED)

        track = QRectF(body.left() + self._px(20),
                       body.bottom() - self._px(22),
                       body.width() - self._px(40),
                       self._px(5))
        self._progress_track(painter, track, self._view.progress, accent)

        duration = int(self._view.meta.get("duration_ms", 0) or 0)
        position = int(self._view.meta.get("position_ms", 0) or 0)
        if duration > 0:
            timing = f"{_format_ms(position)} / {_format_ms(duration)}"
            self._text(painter,
                       QRectF(body.left() + self._px(20),
                              body.bottom() - self._px(40),
                              body.width() - self._px(40),
                              self._px(14)),
                       timing, self._font(8), C_TEXT_MUTED,
                       int(Qt.AlignmentFlag.AlignRight
                           | Qt.AlignmentFlag.AlignVCenter))

    def _paint_success(self, painter: QPainter, body: QRectF) -> None:
        accent = _ACCENTS[BarState.SUCCESS]
        center = QPointF(body.left() + self._px(34), body.center().y())
        self._icon_circle(painter, center, self._px(34), "check", accent,
                          glyph_px=18)
        text_left = body.left() + self._px(62)
        text_width = body.width() - self._px(82)
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(14), text_width,
                          self._px(21)),
                   self._elide(self._view.title or "Erledigt",
                               self._font(13, bold=True), text_width),
                   self._font(13, bold=True), C_TEXT)
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(36), text_width,
                          self._px(17)),
                   self._elide(self._view.detail, self._font(10), text_width),
                   self._font(10), C_TEXT_MUTED)

    def _paint_error(self, painter: QPainter, body: QRectF) -> None:
        accent = _ACCENTS[BarState.ERROR]
        center = QPointF(body.left() + self._px(36), body.top() + self._px(34))
        self._icon_circle(painter, center, self._px(36), "info", accent,
                          glyph_px=19)
        text_left = body.left() + self._px(64)
        text_width = body.width() - self._px(84)
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(13), text_width,
                          self._px(21)),
                   self._elide(self._view.title or "Fehlgeschlagen",
                               self._font(13, bold=True), text_width),
                   self._font(13, bold=True), QColor(accent).lighter(125).name())
        self._wrapped(painter,
                      QRectF(text_left, body.top() + self._px(35), text_width,
                             body.height() - self._px(46)),
                      self._view.detail, self._font(10), C_TEXT_DIM)

    def _paint_notification(self, painter: QPainter, body: QRectF) -> None:
        accent = _ACCENTS[BarState.NOTIFICATION]
        center = QPointF(body.left() + self._px(36), body.top() + self._px(34))
        self._icon_circle(painter, center, self._px(36), "info", accent,
                          glyph_px=19)
        text_left = body.left() + self._px(64)
        text_width = body.width() - self._px(84)
        self._text(painter,
                   QRectF(text_left, body.top() + self._px(13), text_width,
                          self._px(21)),
                   self._elide(self._view.title, self._font(13, bold=True),
                               text_width),
                   self._font(13, bold=True), C_TEXT)
        self._wrapped(painter,
                      QRectF(text_left, body.top() + self._px(35), text_width,
                             body.height() - self._px(46)),
                      self._view.detail, self._font(10), C_TEXT_DIM)


def _format_ms(milliseconds: int) -> str:
    total = max(0, int(milliseconds)) // 1000
    minutes, seconds = divmod(total, 60)
    return f"{minutes}:{seconds:02d}"
