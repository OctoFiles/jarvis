"""JARVIS (Iron Man) – Stil-Bausteine (Grafik-Ebene).

Alle gezeichneten Elemente liegen an einer Stelle, damit Farbwelt und
Proportionen konsistent bleiben. Die Tokens kommen aus ``jarvis.gui.theme``,
das Stylesheet aus ``DARK_STYLESHEET`` – dadurch haben QSS-Widgets und
QPainter-Widgets exakt dieselbe Palette.

Bausteine
---------
- ``draw_hud_frame`` : feine Kante + leuchtende Ecken-Klammern.
- ``HudFrame``       : Milchglas-Panel mit Verlauf, weichem Rand,
                       Ecken-Klammern und optionalem Schatten.
- ``TechBackground`` : Fallback-Hintergrund (Grid + Radar-Sweep +
                       Zielringe), falls das GIF fehlt.
- ``GifBackground``  : das echte JARVIS-GIF, fuellend animiert, mit
                       Wake-Puls. Verfuegbar per
                       ``GifBackground``/``GifOrb``.

Die Bausteine behalten bewusst ihre alte, von ``main_window`` benutzte API
(``set_state``/``set_level``/``set_idle_animation``/``wake_pulse``), damit die
Logik unveraendert weiterlaeuft.
"""
from __future__ import annotations

import math
import os
import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QLinearGradient,
    QMovie,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QFrame, QWidget

from jarvis.gui.theme import (
    C_ACCENT,
    C_ACCENT_BRIGHT,
    C_ACCENT_GLOW,
    C_BASE,
    C_LINE,
    C_SURFACE,
    C_TEXT,
    C_TEXT_MUTED,
    RADIUS_LG,
)

GIF_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "assets", "hud_background.gif"
)

GRID_SIZE = 44
SWEEP_ALPHA = 22

# ---- Farbwerte (Grafik) ---------------------------------------------
BG_COLOR = QColor(C_BASE)
GRID_COLOR = QColor(C_LINE)
FRAME_COLOR = QColor(C_ACCENT)
ACCENT_COLOR = QColor(C_ACCENT_BRIGHT)
GLOW_COLOR = QColor(C_ACCENT_GLOW)
TEXT_COLOR = QColor(C_TEXT)
MUTED_COLOR = QColor(C_TEXT_MUTED)


def draw_hud_frame(painter: QPainter, rect: QRectF,
                   corner: int = 18, line: float = 1.0,
                   frame_alpha: int = 110, corner_alpha: int = 230,
                   accent: QColor | None = None) -> None:
    """Duenne Kante + leuchtende Ecken-Klammern (das HUD-Markenzeichen).

    Der Rahmen ist zurueckhaltend, die vier L-Klammern sind die einzigen
    wirklich hellen Elemente – so bleibt das Panel ruhig und die
    Aufmerksamkeit liegt auf dem Inhalt.
    """
    ac = accent or ACCENT_COLOR
    x, y, w, h = rect.x(), rect.y(), rect.width(), rect.height()
    c = min(corner, w / 3, h / 3)

    fc = QColor(ac)
    fc.setAlpha(frame_alpha)
    pen = QPen(fc)
    pen.setWidthF(line)
    pen.setJoinStyle(Qt.MiterJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawRect(rect.adjusted(line / 2, line / 2, -line / 2, -line / 2))

    corners = (
        (x, y, 1, 1),
        (x + w, y, -1, 1),
        (x, y + h, 1, -1),
        (x + w, y + h, -1, -1),
    )

    brow = QColor(ac)
    brow.setAlpha(max(corner_alpha, frame_alpha))
    cpen = QPen(brow)
    cpen.setWidthF(line * 1.6)
    cpen.setCapStyle(Qt.RoundCap)
    painter.setPen(cpen)
    for cx, cy, sx, sy in corners:
        painter.drawLine(QPointF(cx + sx * c, cy), QPointF(cx, cy))
        painter.drawLine(QPointF(cx, cy), QPointF(cx, cy + sy * c))

    # hellster Punkt an der Klammer-Spitze. Die Deckkraft folgt der
    # Klammer, sonst leuchteten Punkte auch dann, wenn der Rahmen
    # transparent gesetzt wurde (alpha == 0).
    tip = QColor(ac)
    tip.setAlpha(brow.alpha())
    gpen = QPen(tip)
    gpen.setWidthF(line * 2.2)
    gpen.setCapStyle(Qt.RoundCap)
    painter.setPen(gpen)
    for cx, cy, _sx, _sy in corners:
        painter.drawPoint(QPointF(cx, cy))


class HudFrame(QFrame):
    """Milchglas-Panel im JARVIS-Look.

    Weicher Vertikalverlauf statt flacher Fuellung, zarter Rand statt harter
    Kante, optionaler Schatten fuer Hoehenunterschied. Laesst sich wie ein
    normales ``QFrame`` als Layout-Container verwenden.
    """

    def __init__(self, parent=None, accent: str = C_ACCENT,
                 frame_alpha: int = 110, corner_alpha: int = 230,
                 fill: str = C_SURFACE,
                 radius: int = RADIUS_LG,
                 shadow: bool = True,
                 brackets: bool = True) -> None:
        super().__init__(parent)
        self._accent = QColor(accent)
        self._frame_alpha = frame_alpha
        self._corner_alpha = corner_alpha
        self._fill = QColor(fill)
        self._radius = int(radius)
        self._shadow = bool(shadow)
        self._brackets = bool(brackets)
        self.setAttribute(Qt.WA_StyledBackground, False)

    # ---- Konfiguration -------------------------------------------------
    def set_accent(self, color: str) -> None:
        self._accent = QColor(color)
        self.update()

    def set_fill(self, color: str) -> None:
        self._fill = QColor(color)
        self.update()

    def set_shadow(self, enabled: bool) -> None:
        self._shadow = bool(enabled)
        self.update()

    # ---- Zeichnen ------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        pad = 6.0 if self._shadow else 0.0
        r = QRectF(self.rect()).adjusted(pad, pad, -pad, -pad)
        radius = self._radius
        path = _rounded_path(r, radius)

        # weicher Schatten unter dem Panel
        if self._shadow:
            for i in range(6, 0, -1):
                a = 16 - i * 2
                sc = QColor(0, 0, 0, max(0, a))
                painter.setPen(Qt.NoPen)
                painter.setBrush(sc)
                painter.drawRoundedRect(
                    r.adjusted(-i * 0.6, i * 0.5 - i, i * 0.6, i * 1.1),
                    radius + i, radius + i,
                )

        # Milchglas: leichter Verlauf von oben (heller) nach unten
        painter.setPen(Qt.NoPen)
        base = QColor(self._fill)
        top = QColor(base)
        top.setAlpha(min(255, base.alpha() + 26))
        bottom = QColor(base)
        bottom.setAlpha(max(0, base.alpha() - 22))
        grad = QLinearGradient(r.topLeft(), r.bottomLeft())
        grad.setColorAt(0.0, top)
        grad.setColorAt(1.0, bottom)
        painter.setBrush(grad)
        painter.drawPath(path)

        # innerer Lichtsaum oben: gibt dem Glas Tiefe
        edge = QColor(self._accent)
        edge.setAlpha(28)
        painter.setBrush(Qt.NoBrush)
        pen = QPen(edge, 1.0)
        painter.setPen(pen)
        painter.drawPath(path)

        if self._brackets:
            inner = r.adjusted(0.5, 0.5, -0.5, -0.5)
            draw_hud_frame(
                painter, inner,
                corner=int(min(r.width(), r.height()) * 0.14),
                line=1.0,
                frame_alpha=self._frame_alpha,
                corner_alpha=self._corner_alpha,
                accent=self._accent,
            )
        painter.end()


def _rounded_path(rect: QRectF, radius: int) -> QPainterPath:
    """Abgerundetes Rechteck als QPainterPath."""
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    return path


class TechBackground(QWidget):
    """Holografischer Fallback-Hintergrund: Grid + Radar-Sweep + Zielringe."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._phase = 0.0
        self._state = "idle"
        self.setAttribute(Qt.WA_StyledBackground, True)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(100)  # ~10 fps reichen fuer das langsame Muster

    def set_state(self, state: str) -> None:
        if state in ("idle", "listening", "thinking", "speaking"):
            self._state = state

    def set_idle_animation(self, enabled: bool) -> None:
        # Sichtbarkeit steuert die Animation, wie beim GIF.
        if enabled:
            self.show()
        else:
            self._timer.stop()

    def wake_pulse(self) -> None:
        self._phase += 0.6

    def set_level(self, value: float) -> None:
        return

    def _tick(self) -> None:
        speed = {"idle": 0.004, "listening": 0.02,
                 "thinking": 0.018, "speaking": 0.025}[self._state]
        self._phase += speed
        self.update()

    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()

        painter.fillRect(self.rect(), BG_COLOR)

        # ---- Technisches Grid (grob + fein, sehr zurueckhaltend) ----
        grid_a = QColor(GRID_COLOR)
        grid_a.setAlpha(52)
        painter.setPen(QPen(grid_a, 1.0))
        x = 0.0
        while x < w:
            painter.drawLine(QPointF(x, 0), QPointF(x, h))
            x += GRID_SIZE
        y = 0.0
        while y < h:
            painter.drawLine(QPointF(0, y), QPointF(w, y))
            y += GRID_SIZE
        sub = QColor(GRID_COLOR)
        sub.setAlpha(20)
        painter.setPen(QPen(sub, 1.0))
        x = GRID_SIZE / 2
        while x < w:
            painter.drawLine(QPointF(x, 0), QPointF(x, h))
            x += GRID_SIZE
        y = GRID_SIZE / 2
        while y < h:
            painter.drawLine(QPointF(0, y), QPointF(w, y))
            y += GRID_SIZE

        # ---- Radar-Sweep (rotierender Aufhell-Kegel) ----
        cx, cy = w / 2, h * 0.42
        sweep_r = max(w, h) * 0.7
        grad = QConicalGradient(cx, cy, math.degrees(self._phase) * 57.29578)
        lead = QColor(ACCENT_COLOR)
        lead.setAlpha(SWEEP_ALPHA)
        grad.setColorAt(0.0, lead)
        mid = QColor(ACCENT_COLOR)
        mid.setAlpha(6)
        grad.setColorAt(0.06, mid)
        fade = QColor(ACCENT_COLOR)
        fade.setAlpha(0)
        grad.setColorAt(0.3, fade)
        grad.setColorAt(1.0, fade)
        painter.setBrush(grad)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QPointF(cx, cy), sweep_r, sweep_r)

        # ---- HUD-Zielringe ----
        ca = QColor(FRAME_COLOR)
        ca.setAlpha(60)
        painter.setPen(QPen(ca, 1.0))
        painter.setBrush(Qt.NoBrush)
        for rr in (0.40, 0.62, 0.84):
            radius = min(w, h) * rr
            painter.drawEllipse(QPointF(cx, cy), radius, radius)

        # ---- umlaufende Tick-Marken ----
        tk = QColor(ACCENT_COLOR)
        tk.setAlpha(80)
        painter.setPen(QPen(tk, 2.0))
        radius = min(w, h) * 0.62
        for i in range(48):
            ang = math.tau * i / 48 + self._phase * 12
            p1 = QPointF(cx + radius * math.cos(ang), cy + radius * math.sin(ang))
            p2 = QPointF(cx + (radius + 6) * math.cos(ang),
                         cy + (radius + 6) * math.sin(ang))
            painter.drawLine(p1, p2)

        painter.end()


GIF_STATE_SPEED = {
    "idle": 60,
    "listening": 110,
    "thinking": 150,
    "speaking": 130,
}

WAKE_BOOST_SPEED = 260
WAKE_BOOST_SECONDS = 2.2
WAKE_RING_SECONDS = 1.6


class GifBackground(QWidget):
    """Das JARVIS-GIF als bildfuellender, animierter App-Hintergrund.

    Spielt ``hud_background.gif`` per QMovie ab und zeichnet jeden Frame
    fuellend (zentriert, Seitenverhaeltnis erhaltend, Raender beschnitten).
    Darueber liegen die Glas-Panels. Fehlt das GIF, wird ein ruhiger,
    dunkler Verlauf als Fallback gezeichnet.

    Orb-kompatible API (``set_state``/``state``/``set_level``/
    ``set_idle_animation``/``wake_pulse``), damit alle bestehenden
    Signal-Verbindungen weiterlaufen.
    """

    def __init__(self, gif_path: str = GIF_PATH, parent=None) -> None:
        super().__init__(parent)
        self._movie: QMovie | None = None
        self._state = "idle"
        self._level = 0.0
        self._idle_anim = True          # Settings-Schalter "idle_animation"
        self._scaled_cache = None       # (Frame-Nr, QSize, QPixmap) - 1 Eintrag
        self._pulses: list[float] = []   # Wake-Ringe, Fortschritt 0..1
        self._flash = 0.0                # Helligkeits-Flash 0..1
        self._boost_until = 0.0          # Wake-Boost aktiv bis (perf_counter)
        if gif_path and os.path.isfile(gif_path):
            try:
                movie = QMovie(gif_path)
                if movie.isValid():
                    # CacheNone bewusst: CacheAll haelt ALLE Frames dekodiert
                    # im RAM (26 Frames a 1440x900 x 4 Byte ~ 135 MB, bei
                    # Fullscreen deutlich mehr). Das steht in keinem
                    # Verhaeltnis zum Nutzen. Die eigentliche CPU-Last kam
                    # nicht vom Dekodieren, sondern vom Skalieren bei JEDEM
                    # paintEvent - das ist unten pro Frame gecacht.
                    movie.setCacheMode(QMovie.CacheNone)
                    movie.setSpeed(GIF_STATE_SPEED["idle"])
                    movie.frameChanged.connect(self.update)
                    movie.start()
                    self._movie = movie
            except Exception:
                self._movie = None
        self._pulse_timer = QTimer(self)
        self._pulse_timer.timeout.connect(self._pulse_tick)
        self.setAttribute(Qt.WA_StyledBackground, True)

    # ---- CPU: GIF nur laufen lassen, wenn auch sichtbar ---------------
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._movie is not None:
            try:
                self._movie.setPaused(not self._idle_anim and self._state == "idle")
            except Exception:
                pass

    def hideEvent(self, event) -> None:  # noqa: N802
        # Versteckt/minimiert -> Dekodierung anhalten (sonst dauerhafte
        # CPU-Last, auch wenn niemand hinschaut).
        super().hideEvent(event)
        if self._movie is not None:
            try:
                self._movie.setPaused(True)
            except Exception:
                pass
        if self._pulse_timer.isActive():
            self._pulse_timer.stop()

    # ---- Orb-kompatible API -------------------------------------------
    def set_state(self, state: str) -> None:
        if state not in GIF_STATE_SPEED:
            state = "idle"
        self._state = state
        if self._movie is not None and not self._boosted():
            try:
                if state == "idle" and not self._idle_anim:
                    self._movie.setPaused(True)
                elif self.isVisible():
                    self._movie.setPaused(False)
                    self._movie.setSpeed(GIF_STATE_SPEED[state])
            except Exception:
                pass

    def state(self) -> str:
        return self._state

    def set_level(self, value: float) -> None:
        try:
            self._level = max(0.0, min(1.0, float(value) * 6.0))
        except Exception:
            self._level = 0.0

    def set_idle_animation(self, enabled: bool) -> None:
        self._idle_anim = bool(enabled)
        if self._movie is None:
            return
        try:
            if not self.isVisible():
                return  # unsichtbar ohnehin pausiert (siehe hideEvent)
            if enabled:
                self._movie.setPaused(False)
            elif self._state == "idle":
                self._movie.setPaused(True)
        except Exception:
            pass

    # ---- Wake-Reaktion ("Hey Jarvis") ----------------------------------
    def wake_pulse(self) -> None:
        """GIF-Boost + 3 expandierende Leucht-Ringe + Flash. Klingt ab."""
        now = time.perf_counter()
        self._boost_until = now + WAKE_BOOST_SECONDS
        self._pulses = [0.0, -0.15, -0.30]  # gestaffelte Ringe
        self._flash = 1.0
        if self._movie is not None:
            try:
                self._movie.setSpeed(WAKE_BOOST_SPEED)
            except Exception:
                pass
        if not self._pulse_timer.isActive():
            self._pulse_timer.start(33)
        self.update()

    def _boosted(self) -> bool:
        return time.perf_counter() < self._boost_until

    def _pulse_tick(self) -> None:
        dt = 0.033 / WAKE_RING_SECONDS
        self._pulses = [p + dt for p in self._pulses if p + dt < 1.25]
        self._flash = max(0.0, self._flash - 0.033 / 0.9)
        if not self._pulses and self._flash <= 0.0:
            self._pulse_timer.stop()
            if self._movie is not None:
                try:
                    self._movie.setSpeed(GIF_STATE_SPEED.get(self._state, 60))
                except Exception:
                    pass
        self.update()

    # ---- Zeichnen --------------------------------------------------------
    def _paint_fallback(self, painter: QPainter) -> None:
        """Ruhiger Verlauf mit dezentem Radial-Glow –nie pechschwarz."""
        w = max(1, self.width())
        h = max(1, self.height())
        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0.0, QColor(C_BASE))
        grad.setColorAt(0.55, QColor(C_SURFACE))
        grad.setColorAt(1.0, QColor(C_BASE))
        painter.fillRect(self.rect(), grad)

        glow = QColor(C_ACCENT)
        glow.setAlpha(26)
        cx, cy = w / 2, h * 0.45
        radius = max(w, h) * 0.55
        for i in range(10, 0, -1):
            c = QColor(glow)
            c.setAlpha(max(0, glow.alpha() // 10))
            painter.setPen(Qt.NoPen)
            painter.setBrush(c)
            painter.drawEllipse(QPointF(cx, cy), radius * i / 10,
                                radius * i / 10)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        if self._movie is not None:
            pixmap = self._movie.currentPixmap()
            if not pixmap.isNull():
                # Fuellend zeichnen: skalieren bis alles bedeckt ist,
                # zentrieren.
                #
                # Der Cache haelt bewusst NUR den aktuellen Frame, nicht alle:
                # ein Cache pro Frame waeren bei Fullscreen ~200 MB. Stattdessen
                # einmal pro Frame-Umschaltung skalieren; alle weiteren
                # paintEvents im selben Frame kosten dann nur noch ein
                # drawPixmap.
                #
                # Der alte Key war pixmap.cacheKey() - der aendert sich pro
                # Frame, der Cache traf also NIE und SmoothTransformation lief
                # bei jedem paintEvent neu.
                target = QSize(max(1, self.width()), max(1, self.height()))
                frame_no = self._movie.currentFrameNumber()
                cached = self._scaled_cache
                if (cached is not None
                        and cached[0] == frame_no
                        and cached[1] == target):
                    scaled = cached[2]
                else:
                    scaled = pixmap.scaled(
                        target, Qt.KeepAspectRatioByExpanding,
                        Qt.SmoothTransformation,
                    )
                    self._scaled_cache = (frame_no, target, scaled)
                x = (self.width() - scaled.width()) // 2
                y = (self.height() - scaled.height()) // 2
                painter.drawPixmap(x, y, scaled)
            else:
                self._paint_fallback(painter)
        else:
            self._paint_fallback(painter)

        # Wake-Ringe: von der Mitte expandierend, verblassend.
        if self._pulses:
            cx, cy = self.width() / 2, self.height() / 2
            max_r = math.hypot(self.width(), self.height()) / 2
            painter.setBrush(Qt.NoBrush)
            for p in self._pulses:
                if p < 0.0:
                    continue
                rr = max_r * (0.08 + 0.92 * p)
                alpha = int(200 * max(0.0, 1.0 - p))
                rc = QColor(ACCENT_COLOR)
                rc.setAlpha(alpha)
                pen = QPen(rc)
                pen.setWidthF(1.5 + 3.5 * (1.0 - p))
                painter.setPen(pen)
                painter.drawEllipse(QRectF(cx - rr, cy - rr, rr * 2, rr * 2))
                # Kern-Glow um die Mitte beim Start des Pulses.
                if p < 0.35:
                    glow_r = max_r * 0.22 * (1.0 - p / 0.35) + 10
                    gc = QColor(GLOW_COLOR)
                    gc.setAlpha(int(90 * (1.0 - p / 0.35)))
                    painter.setBrush(gc)
                    painter.setPen(Qt.NoPen)
                    painter.drawEllipse(QRectF(cx - glow_r, cy - glow_r,
                                               glow_r * 2, glow_r * 2))
                    painter.setBrush(Qt.NoBrush)

        # Helligkeits-Flash ueber das ganze Bild.
        if self._flash > 0.0:
            fc = QColor(GLOW_COLOR)
            fc.setAlpha(int(55 * self._flash))
            painter.fillRect(self.rect(), fc)

        painter.end()


# Alias mit sprechendem Namen: main_window behandelt das Widget als "Orb".
GifOrb = GifBackground
