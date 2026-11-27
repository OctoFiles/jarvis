"""Iron Man Jarvis HUD - zentrales Widget.

Zeichnet den Iron Man Anzug als farbiges Wireframe-Drahtmodell
mit Arc-Reactor in der Brust, rotierenden HUD-Ringen, animiertem
Radar-Sweep und schwebenden Daten-Readouts.

Farben (aus echtem JARVIS-Interface gemessen):
- Helm/Basis:  #2080b0  (Stahlblau)
- Augen:       #70c0d0  (helles Cyan)
- Arc-Reactor: #40b0d0  (leuchtend Cyan)
- Schulter:    #4a6f88  (gedämpftes Blau)
- Highlight:   #b8e4f0  (helles Highlight)
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QSize
from PySide6.QtGui import QColor, QConicalGradient, QPainter, QPen, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QWidget

# ------------------------------------------------------------------
# State -> Farbschema
# ------------------------------------------------------------------
STATE_STYLES = {
    # (basis_farbe, akzent_farbe, gluh_alpha, rot_speed)
    "idle":      ("#2080b0", "#40b0d0", 100, 20.0),
    "listening": ("#40b0d0", "#70c0d0", 200, 55.0),
    "thinking":  ("#70c0d0", "#b8e4f0", 220, 60.0),
    "speaking":  ("#40b0d0", "#b8e4f0", 230, 70.0),
}

# ------------------------------------------------------------------
# Anzug-Geometrie (normalisiert -1..1, Mitte = Arc-Reactor)
# ------------------------------------------------------------------
HELM = [
    (-0.18, -0.82), (-0.12, -0.92), (0.0, -0.95),
    (0.12, -0.92), (0.18, -0.82),
]
HELM_MID = (-0.15, -0.76), (0.15, -0.76)
HELM_TOP = (-0.12, -0.88), (0.12, -0.88)
VISOR = (-0.20, -0.72), (0.20, -0.72)
JAW = (-0.17, -0.66), (-0.22, -0.62), (0.22, -0.62), (0.17, -0.66)

EYES = {
    "left":  [(-0.13, -0.74), (-0.06, -0.72), (-0.06, -0.70), (-0.13, -0.68)],
    "right": [(0.06, -0.72), (0.13, -0.74), (0.13, -0.68), (0.06, -0.70)],
}

NECK = [
    (-0.11, -0.62), (-0.13, -0.56), (0.13, -0.56), (0.11, -0.62),
]

TORSO = [
    (-0.24, -0.54), (-0.30, -0.46), (-0.34, -0.32),
    (-0.32, -0.14), (-0.22, -0.06), (0.22, -0.06),
    (0.32, -0.14), (0.34, -0.32), (0.30, -0.46), (0.24, -0.54),
]
TORSO_INNER = [
    (-0.18, -0.52), (-0.22, -0.44), (-0.24, -0.32),
    (-0.22, -0.16), (-0.14, -0.10), (0.14, -0.10),
    (0.22, -0.16), (0.24, -0.32), (0.22, -0.44), (0.18, -0.52),
]

PLATE_L = [
    (-0.22, -0.50), (-0.28, -0.42), (-0.30, -0.32),
    (-0.22, -0.28), (-0.16, -0.36), (-0.16, -0.46),
]
PLATE_R = [
    (0.22, -0.50), (0.28, -0.42), (0.30, -0.32),
    (0.22, -0.28), (0.16, -0.36), (0.16, -0.46),
]

ABS_H = [(-0.16, -0.14), (0.16, -0.14)]
ABS_L = [(-0.14, -0.04), (0.14, -0.04)]
ABS_B = [(-0.20, 0.04), (0.20, 0.04)]

HIP = [
    (-0.20, 0.04), (-0.24, 0.12), (-0.18, 0.16),
    (0.18, 0.16), (0.24, 0.12), (0.20, 0.04),
]

ARM_L_U = [(-0.32, -0.46), (-0.38, -0.38), (-0.40, -0.22), (-0.36, -0.16)]
ARM_L_J = (-0.36, -0.16), (-0.42, -0.14)
ARM_L_L = [(-0.42, -0.14), (-0.44, 0.00), (-0.40, 0.14), (-0.34, 0.16)]

ARM_R_U = [(0.32, -0.46), (0.38, -0.38), (0.40, -0.22), (0.36, -0.16)]
ARM_R_J = (0.36, -0.16), (0.42, -0.14)
ARM_R_L = [(0.42, -0.14), (0.44, 0.00), (0.40, 0.14), (0.34, 0.16)]


def _pts(coords, cx, cy, scale):
    return [QPointF(cx + x * scale, cy + y * scale) for x, y in coords]


def _poly(coords, cx, cy, scale):
    return QPolygonF(_pts(coords, cx, cy, scale))


WAKE_SECONDS = 1.2


# ------------------------------------------------------------------
class JarvisHudWidget(QWidget):
    """Iron Man HUD mit Wireframe-Anzug, Arc-Reactor und animierten Ringen."""

    _IDLE_TICK_MS = 200
    _ACTIVE_TICK_MS = 33

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(300, 300)
        self._state = "idle"
        self._t = 0.0
        self._pulse = 0.25
        self._puff = 0.0
        self._ripples: list[float] = []
        self._level = 0.0
        self._level_target = 0.0
        self._sweep = 0.0
        self._last_tick = time.perf_counter()
        self._idle_animation = True
        self._wake_until = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(self._tick_interval())

    def sizeHint(self) -> QSize:
        return QSize(360, 360)

    def _tick_interval(self) -> int:
        if self._state != "idle" or time.perf_counter() < self._wake_until:
            return self._ACTIVE_TICK_MS
        return self._IDLE_TICK_MS

    def _sync_timer(self) -> None:
        running = (self.isVisible()
                   and (self._idle_animation
                        or self._state != "idle"
                        or time.perf_counter() < self._wake_until))
        if not running:
            if self._timer.isActive():
                self._timer.stop()
            return
        interval = self._tick_interval()
        if self._timer.isActive():
            self._timer.setInterval(interval)
        else:
            self._timer.start(interval)

    def set_idle_animation(self, enabled: bool) -> None:
        self._idle_animation = bool(enabled)
        self._sync_timer()

    def set_state(self, state: str) -> None:
        if state not in STATE_STYLES:
            state = "idle"
        if state != self._state:
            self._state = state
            self._puff = 1.0
            self._sync_timer()
            if state in ("thinking", "speaking", "listening"):
                self._ripples = [0.0]

    def state(self) -> str:
        return self._state

    def set_level(self, value: float) -> None:
        self._level_target = max(0.0, min(1.0, float(value) * 6.0))

    def wake_pulse(self) -> None:
        self._wake_until = time.perf_counter() + WAKE_SECONDS
        self._puff = 1.0
        self._ripples = [0.0]
        self._sync_timer()
        self.update()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        if self._timer.isActive():
            self._timer.stop()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._sync_timer()

    # ------------------------------------------------------------------
    def _tick(self) -> None:
        now = time.perf_counter()
        dt = now - self._last_tick
        self._last_tick = now
        if dt <= 0 or dt > 0.25:
            dt = 0.033
        self._t += dt

        target = {"idle": 0.25, "listening": 1.0, "thinking": 0.9,
                  "speaking": 1.15}[self._state]
        self._pulse += (target - self._pulse) * 0.12
        self._puff *= 0.90
        self._level += (self._level_target - self._level) * 0.35
        self._level_target *= 0.90
        self._sweep = (self._sweep + dt * (0.5 + 0.9 * self._pulse)) % math.tau

        spawn = {"idle": 3.5, "listening": 1.8, "thinking": 1.5,
                 "speaking": 1.4}[self._state]
        if not self._ripples or self._ripples[-1] > spawn * 0.55:
            self._ripples.append(0.0)
        for idx, p in enumerate(self._ripples):
            self._ripples[idx] = p + dt * (0.55 + 0.45 * self._pulse)
        self._ripples = [p for p in self._ripples if p < 1.0]
        self.update()
        self._sync_timer()

    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        base_hex, accent_hex, glow_alpha, speed = STATE_STYLES[self._state]
        base = QColor(base_hex)
        accent = QColor(accent_hex)

        w, h = self.width(), self.height()
        cx, cy = w / 2, h / 2
        scale = min(w, h) * 0.48 * (1.0 + 0.06 * self._puff)

        if self._state == "idle":
            breath = 0.5 - 0.5 * math.cos(math.tau * self._t / 1.5)
        else:
            breath = abs(math.sin(self._t * 4.0))
        intensity = min(1.0, self._pulse + breath * 0.35)

        # ---- Gesamter Glow hinter dem Anzug ----
        glow_r = scale * 1.05
        glow = QRadialGradient(cx, cy, glow_r)
        gc = QColor(accent)
        gc.setAlpha(int(glow_alpha * (0.25 + 0.55 * intensity)))
        glow.setColorAt(0.0, gc)
        glow.setColorAt(0.5, QColor(accent.red(), accent.green(), accent.blue(),
                                     int(glow_alpha * 0.12 * intensity)))
        glow.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
        painter.setBrush(glow)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

        # ---- Energie-Pulse ----
        for prog in self._ripples:
            rr = scale * (0.30 + 0.68 * prog)
            a = int(100 * (1.0 - prog) * (0.4 + 0.6 * self._pulse))
            rc = QColor(accent)
            rc.setAlpha(max(0, a))
            painter.setPen(QPen(rc, 1.2 + 1.0 * (1.0 - prog)))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QPointF(cx, cy), rr, rr)

        # ---- Rotierende HUD-Ringe ----
        rings = [
            (0.52, 0.35, 3, 70.0, 2),
            (0.72, 0.85, 4, 46.0, 2),
            (0.92, 1.60, 5, 30.0, 3),
        ]
        painter.setBrush(Qt.NoBrush)
        for rf, sf, segs, arc, lw in rings:
            rr = scale * rf
            rot = math.degrees(self._t * speed * sf * 0.06)
            dir = 1.0 if rf != 0.72 else -1.0
            rc = QColor(accent)
            rc.setAlpha(int(60 + 130 * intensity))
            painter.setPen(QPen(rc, lw))
            rrect = QRectF(cx - rr, cy - rr, rr * 2, rr * 2)
            span = arc * (0.7 + 0.5 * intensity)
            gap = 360.0 / segs - span
            for i in range(segs):
                st = dir * rot + i * (span + gap) + (dir < 0) * 360
                painter.drawArc(rrect, int(st * 16), int(span * 16))

        # ---- Radar-Sweep ----
        sw_r = scale * 0.98
        grad = QConicalGradient(cx, cy, math.degrees(self._sweep))
        la = QColor(accent)
        la.setAlpha(int(60 + 80 * intensity))
        grad.setColorAt(0.0, la)
        la2 = QColor(accent)
        la2.setAlpha(10)
        grad.setColorAt(0.10, la2)
        la3 = QColor(accent)
        la3.setAlpha(0)
        grad.setColorAt(0.35, la3)
        grad.setColorAt(1.0, la3)
        painter.setBrush(grad)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QPointF(cx, cy), sw_r, sw_r)

        # ---- Tick-Marken am aeusseren Ring ----
        tk_pen = QColor(accent)
        tk_pen.setAlpha(int(50 + 60 * intensity))
        painter.setPen(QPen(tk_pen, 2.0))
        tk_r = scale * 0.92
        for i in range(48):
            ang = math.tau * i / 48 + self._t * 0.4
            p1 = QPointF(cx + (tk_r - 4) * math.cos(ang),
                         cy + (tk_r - 4) * math.sin(ang))
            p2 = QPointF(cx + tk_r * math.cos(ang), cy + tk_r * math.sin(ang))
            painter.drawLine(p1, p2)

        # ---- Iron Man Anzug (Wireframe) ----
        self._draw_suit(painter, cx, cy, scale, base, accent, intensity)

        # ---- Arc-Reactor (zentral) ----
        chest_cy = cy - 0.32 * scale
        self._draw_arc_reactor(painter, cx, chest_cy, scale, accent, intensity)

        # ---- Mikrofon-Waveform ----
        if self._state == "listening":
            self._draw_waveform(painter, cx, chest_cy, scale, accent)

        painter.end()

    # ------------------------------------------------------------------
    def _draw_suit(self, painter, cx, cy, scale, base, accent, intensity):
        """Zeichnet den Iron Man Anzug als farbiges Wireframe."""
        suit_alpha = int(130 + 100 * intensity)
        pen_c = QColor(base)
        pen_c.setAlpha(suit_alpha)
        pen = QPen(pen_c)
        pen.setWidthF(1.8)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)

        # Helm
        painter.drawPolyline(_poly(HELM, cx, cy, scale))
        painter.drawPolyline(_poly(HELM_MID, cx, cy, scale))
        painter.drawPolyline(_poly(HELM_TOP, cx, cy, scale))
        painter.drawPolyline(_poly(VISOR, cx, cy, scale))
        painter.drawPolyline(_poly(JAW, cx, cy, scale))

        # Augen (hellen Cyan)
        eye_c = QColor("#70c0d0")
        eye_c.setAlpha(int(160 + 80 * intensity))
        painter.setPen(QPen(eye_c, 2.0))
        for eye_pts in EYES.values():
            painter.drawPolygon(_poly(eye_pts, cx, cy, scale))

        # Hals
        painter.setPen(QPen(pen_c, 1.5))
        painter.drawPolyline(_poly(NECK, cx, cy, scale))

        # Brust
        painter.drawPolyline(_poly(TORSO, cx, cy, scale))
        painter.drawPolyline(_poly(TORSO_INNER, cx, cy, scale))

        # Platten (gedämpfter)
        plate_c = QColor(base)
        plate_c.setAlpha(int(70 + 60 * intensity))
        painter.setPen(QPen(plate_c, 1.2))
        painter.drawPolyline(_poly(PLATE_L, cx, cy, scale))
        painter.drawPolyline(_poly(PLATE_R, cx, cy, scale))

        # Bauch
        painter.setPen(QPen(pen_c, 1.4))
        painter.drawLine(QPointF(cx + ABS_H[0][0] * scale, cy + ABS_H[0][1] * scale),
                         QPointF(cx + ABS_H[1][0] * scale, cy + ABS_H[1][1] * scale))
        painter.drawLine(QPointF(cx + ABS_L[0][0] * scale, cy + ABS_L[0][1] * scale),
                         QPointF(cx + ABS_L[1][0] * scale, cy + ABS_L[1][1] * scale))
        painter.drawLine(QPointF(cx + ABS_B[0][0] * scale, cy + ABS_B[0][1] * scale),
                         QPointF(cx + ABS_B[1][0] * scale, cy + ABS_B[1][1] * scale))

        # Huefte
        painter.drawPolyline(_poly(HIP, cx, cy, scale))

        # Arme
        painter.setPen(QPen(pen_c, 1.5))
        painter.drawPolyline(_poly(ARM_L_U, cx, cy, scale))
        painter.drawPolyline(_poly(ARM_L_L, cx, cy, scale))
        painter.drawPolyline(_poly(ARM_R_U, cx, cy, scale))
        painter.drawPolyline(_poly(ARM_R_L, cx, cy, scale))

        # Ellbogen-Punkte
        elb_c = QColor(accent)
        elb_c.setAlpha(int(100 + 80 * intensity))
        painter.setPen(QPen(elb_c, 2.0))
        lx, ly = ARM_L_J[0]
        rx, ry = ARM_R_J[0]
        painter.drawPoint(QPointF(cx + lx * scale, cy + ly * scale))
        painter.drawPoint(QPointF(cx + rx * scale, cy + ry * scale))

        # Verbindungslinien (Schulter -> Torso)
        conn_c = QColor(base)
        conn_c.setAlpha(int(50 + 50 * intensity))
        painter.setPen(QPen(conn_c, 1.0, Qt.DashLine))
        painter.drawLine(QPointF(cx + TORSO[0][0] * scale, cy + TORSO[0][1] * scale),
                         QPointF(cx + ARM_L_U[0][0] * scale, cy + ARM_L_U[0][1] * scale))
        painter.drawLine(QPointF(cx + TORSO[-1][0] * scale, cy + TORSO[-1][1] * scale),
                         QPointF(cx + ARM_R_U[0][0] * scale, cy + ARM_R_U[0][1] * scale))

    # ------------------------------------------------------------------
    def _draw_arc_reactor(self, painter, cx, cy, scale, accent, intensity):
        """Leuchtender Arc-Reactor in der Brustmitte."""
        core_r = scale * 0.12

        # Aeusserer Glow
        halo_r = core_r * 2.5
        halo = QRadialGradient(cx, cy, halo_r)
        hc = QColor(accent)
        hc.setAlpha(int(35 + 45 * self._pulse))
        halo.setColorAt(0.0, hc)
        hc2 = QColor(accent)
        hc2.setAlpha(0)
        halo.setColorAt(1.0, hc2)
        painter.setBrush(halo)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        # Kern (weiss-cyan)
        core = QRadialGradient(cx, cy, core_r)
        wc = QColor("#e8f4fa")
        wc.setAlpha(int(180 + 60 * intensity))
        core.setColorAt(0.0, wc)
        cc = QColor(accent)
        cc.setAlpha(160)
        core.setColorAt(0.6, cc)
        cc2 = QColor(accent)
        cc2.setAlpha(0)
        core.setColorAt(1.0, cc2)
        painter.setBrush(core)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(QPointF(cx, cy), core_r, core_r)

        # Aeusserer Ring
        rc = QColor(accent)
        rc.setAlpha(int(140 + 80 * intensity))
        painter.setPen(QPen(rc, 2.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), core_r, core_r)

        # Rotierende Innenringe
        inner_c = QColor(accent)
        inner_c.setAlpha(int(100 + 80 * intensity))
        painter.setPen(QPen(inner_c, 1.5))
        ir = core_r * 0.66
        rrect = QRectF(cx - ir, cy - ir, ir * 2, ir * 2)
        rot1 = math.degrees(self._t * 95.0)
        for i in range(3):
            st = rot1 + i * 120
            painter.drawArc(rrect, int(st * 16), int(58 * 16))
        ir2 = core_r * 0.82
        rrect2 = QRectF(cx - ir2, cy - ir2, ir2 * 2, ir2 * 2)
        rot2 = -math.degrees(self._t * 60.0)
        for i in range(2):
            st = rot2 + i * 180
            painter.drawArc(rrect2, int(st * 16), int(80 * 16))

        # Satelliten-Punkte
        sat_c = QColor("#ffffff")
        sat_c.setAlpha(int(180 + 60 * intensity))
        painter.setBrush(sat_c)
        painter.setPen(Qt.NoPen)
        for i in range(4):
            ang = self._t * 1.5 + i * math.tau / 4
            px = cx + core_r * 1.16 * math.cos(ang)
            py = cy + core_r * 1.16 * math.sin(ang)
            painter.drawEllipse(QPointF(px, py), 3.0, 3.0)

    # ------------------------------------------------------------------
    def _draw_waveform(self, painter, cx, cy, scale, accent):
        """Reaktiver Audio-Ring um den Arc-Reactor."""
        level = self._level
        if level <= 0.001:
            return
        r = scale * (0.18 + 0.06 * level)
        steps = 60
        points = []
        for i in range(steps + 1):
            ang = math.tau * i / steps
            wave = math.sin(ang * 8.0 + self._t * 9.0) * (3.0 + 14.0 * level)
            wave += math.sin(ang * 17.0 - self._t * 6.0) * (1.5 + 7.0 * level)
            rr = r + wave + level * 5.0
            points.append(QPointF(cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
        wc = QColor(accent)
        wc.setAlpha(int(100 + 130 * level))
        painter.setPen(QPen(wc, 2.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(QPolygonF(points))