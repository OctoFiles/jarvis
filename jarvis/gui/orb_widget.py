"""J.A.R.V.I.S.-Core: leuchtender Orb mit drei holografischen Ringen.

- Idle: sanftes Cyan-Pulsieren (~1,5 s), Ringe rotieren langsam.
- Listening: Violett/Cyan, Ringe beschleunigen.
- Thinking: Gelb/Orange, schnelle Rotation + Energie-Pulse nach aussen.
- Speaking: Helles Cyan, Wellen-Pulse im Takt.

Zustandswechsel erzeugen einen 'Puff'-Effekt (Orb expandiert kurz).
"""
from __future__ import annotations

import math
import random
import time

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, QSize
from PySide6.QtGui import QColor, QConicalGradient, QPainter, QPen, QPolygonF, QRadialGradient
from PySide6.QtWidgets import QWidget

# state -> (Basisfarbe, Akzentfarbe, Glueh-Alpha, Rotationsgeschwindigkeit)
# Palette "J.A.R.V.I.S.": Stahlblau-Hologramm (importiert aus dem echten HUD).
STATE_STYLES = {
    "idle": ("#2080b0", "#70c0d0", 110, 26.0),
    "listening": ("#40b0d0", "#b8e4f0", 210, 60.0),
    "thinking": ("#70c0d0", "#40b0d0", 230, 64.0),
    "speaking": ("#40b0d0", "#b8e4f0", 240, 78.0),
}

RING_LAYERS = (
    # (radius_faktor, geschwindigkeits_faktor, segmente, bogen_grad, breite)
    (0.52, 0.35, 3, 70.0, 2),
    (0.72, 0.85, 4, 46.0, 2),
    (0.92, 1.60, 5, 30.0, 3),
)

IDLE_PULSE_SECONDS = 1.5
WAKE_SECONDS = 1.2


class OrbWidget(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(360, 360)
        self._state = "idle"
        self._t = 0.0                      # globale Zeit (Sekunden)
        self._pulse = 0.25                 # Kernaktivitaet (geglättet)
        self._puff = 0.0                   # Expansions-Impuls bei Zustandswechsel
        self._ripples: list[float] = []    # Energie-Pulse (0..1 Radius)
        self._filaments = [
            {"phase": random.uniform(0, math.tau), "speed": random.uniform(0.6, 1.4)}
            for _ in range(8)
        ]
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
        # Erlaubt dem Orb, im Vollbild-Modus ueber den Layout-Stretch zu wachsen.
        return QSize(360, 360)

    # Im Idle genuegt eine niedrige Rate (spart CPU/GPU); bei Aktivitaet volle 30 fps.
    _IDLE_TICK_MS = 200
    _ACTIVE_TICK_MS = 33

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
        """Schaltet die Standby-Animation aus (0 CPU-Last) oder wieder ein."""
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
        """Mikrofon-Pegel (0..1) fuer die Waveform waehrend des Zuhörens."""
        lv = max(0.0, min(1.0, float(value) * 6.0))
        self._level_target = lv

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
            dt = 0.033  # Ausreisser/erster Tick abfangen
        self._t += dt
        target = {"idle": 0.25, "listening": 1.0, "thinking": 0.9, "speaking": 1.15}[self._state]
        self._pulse += (target - self._pulse) * 0.12
        self._puff *= 0.90
        # Mikrofon-Pegel glaetten + langsam abklingen, wenn keine neuen Werte kommen.
        self._level += (self._level_target - self._level) * 0.35
        self._level_target *= 0.90
        # Radar-Sweep: langsam im Idle, etwas schneller bei Aktivitaet.
        sweep_speed = 0.5 + 0.9 * self._pulse
        self._sweep = (self._sweep + dt * sweep_speed) % math.tau

        # Energie-Pulse ausbreiten
        spawn_interval = {"idle": 3.5, "listening": 1.8, "thinking": 1.5, "speaking": 1.4}[self._state]
        if not self._ripples or self._ripples[-1] > spawn_interval * 0.55:
            self._ripples.append(0.0)
        for index, progress in enumerate(self._ripples):
            self._ripples[index] = progress + dt * (0.55 + 0.45 * self._pulse)
        self._ripples = [p for p in self._ripples if p < 1.0]

        self.update()
        # Tick-Rate an den Zustand anpassen (Idle = wenig Aufwand).
        self._sync_timer()

    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        base_hex, accent_hex, glow_alpha, speed = STATE_STYLES[self._state]
        base = QColor(base_hex)
        accent = QColor(accent_hex)
        center = QPointF(self.width() / 2, self.height() / 2)
        max_radius = min(self.width(), self.height()) / 2 - 8

        # Idle: sanftes Pulsieren alle 1,5 s; aktiv: heller, schneller Atem.
        if self._state == "idle":
            breath = 0.5 - 0.5 * math.cos(math.tau * self._t / IDLE_PULSE_SECONDS)
        else:
            breath = abs(math.sin(self._t * 4.0))
        intensity = min(1.0, self._pulse + breath * 0.35)

        scale = 1.0 + 0.10 * self._puff + 0.02 * breath

        # ---- Aeusserer Glow ----
        glow = QRadialGradient(center, max_radius)
        glow_color = QColor(base)
        glow_color.setAlpha(int(glow_alpha * (0.35 + 0.65 * intensity)))
        glow.setColorAt(0.0, glow_color)
        mid = QColor(accent)
        mid.setAlpha(int(40 * intensity))
        glow.setColorAt(0.65, mid)
        fade = QColor(base)
        fade.setAlpha(0)
        glow.setColorAt(1.0, fade)
        painter.setBrush(glow)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(center, max_radius, max_radius)

        # ---- Energie-Pulse (Ripples nach aussen) ----
        for progress in self._ripples:
            radius = max_radius * (0.30 + 0.68 * progress)
            alpha = int(120 * (1.0 - progress) * (0.4 + 0.6 * self._pulse))
            ripple_pen = QPen(QColor(accent))
            ripple_pen.setWidthF(1.6 + 1.4 * (1.0 - progress))
            ripple_color = QColor(accent)
            ripple_color.setAlpha(max(0, alpha))
            ripple_pen.setColor(ripple_color)
            painter.setPen(ripple_pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(center, radius * scale, radius * scale)

        # ---- Drei holografische Ringe (innen langsam -> aussen schnell) ----
        painter.setBrush(Qt.NoBrush)
        for radius_factor, speed_factor, segments, arc_degrees, width in RING_LAYERS:
            ring_radius = max_radius * radius_factor * scale
            rotation = math.degrees(self._t * speed * speed_factor * 0.06)
            direction = 1.0 if radius_factor != 0.72 else -1.0  # Mittelring gegenläufig
            pen = QPen(QColor(base))
            pen.setWidth(width)
            ring_alpha = int(70 + 130 * intensity)
            tint = QColor(accent)
            tint.setAlpha(ring_alpha)
            pen.setColor(tint)
            painter.setPen(pen)
            rect = QRectF(center.x() - ring_radius, center.y() - ring_radius,
                          ring_radius * 2, ring_radius * 2)
            span = arc_degrees * (0.7 + 0.5 * intensity)
            gap = 360.0 / segments - span
            for index in range(segments):
                start = direction * rotation + index * (span + gap) + (direction < 0) * 360
                painter.drawArc(rect, int(start * 16), int(span * 16))

        # ---- Radar-Sweep (rotierender Aufhell-Sektor) ----
        self._draw_sweep(painter, center, max_radius, base, accent, intensity)

        # ---- Wavy (welliger, animierter Orb-Rand) ----
        self._draw_wavy(painter, center, max_radius, accent, intensity)

        # ---- Mikrofon-Waveform (nur waehrend des Zuhörens) ----
        if self._state == "listening":
            self._draw_waveform(painter, center, max_radius)

        # ---- Filament-Linien am Rand (neonartige Bewegung) ----
        edge_radius = max_radius * 0.985 * scale
        for filament in self._filaments:
            angle = filament["phase"] + self._t * filament["speed"] * (0.4 + speed / 300.0)
            sweep = 14.0 + 10.0 * intensity
            start_deg = math.degrees(angle)
            filament_pen = QPen(QColor(base))
            filament_pen.setWidthF(1.0)
            filament_color = QColor("#ffffff")
            filament_color.setAlpha(int(28 + 50 * intensity))
            filament_pen.setColor(filament_color)
            painter.setPen(filament_pen)
            rect = QRectF(center.x() - edge_radius, center.y() - edge_radius,
                          edge_radius * 2, edge_radius * 2)
            painter.drawArc(rect, int(start_deg * 16), int(sweep * 16))

        # ---- Kristall-Kern (zentrales Modell) ----
        self._draw_core(painter, center, max_radius, base, accent, intensity, breath)
        painter.end()

    # ------------------------------------------------------------------
    def _draw_sweep(self, painter, center, max_radius, base, accent, intensity) -> None:
        """Radar-artiger, rotierender Aufhell-Sektor ueber dem Orb."""
        grad = QConicalGradient(center, math.degrees(self._sweep))
        a_col = QColor(accent)
        lead = int(70 + 90 * intensity)
        grad.setColorAt(0.0, QColor(a_col.red(), a_col.green(), a_col.blue(), lead))
        grad.setColorAt(0.10, QColor(a_col.red(), a_col.green(), a_col.blue(), 12))
        grad.setColorAt(0.35, QColor(a_col.red(), a_col.green(), a_col.blue(), 0))
        grad.setColorAt(1.0, QColor(a_col.red(), a_col.green(), a_col.blue(), 0))
        painter.setBrush(grad)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(center, max_radius * 0.97, max_radius * 0.97)

    # ------------------------------------------------------------------
    def _draw_core(self, painter, center, max_radius, base, accent, intensity, breath) -> None:
        """Zentrales Modell: groesser, mittig, mit eigener Animation
        (Atem-Halo, rotierende Innenringe, umlaufende Satelliten)."""
        pulse = self._pulse
        core_r = max_radius * (0.46 + 0.07 * self._puff + 0.05 * intensity * breath)

        # Atem-Halo hinter dem Kern
        halo_r = core_r * 1.7
        a = QColor(accent)
        halo = QRadialGradient(center, halo_r)
        halo.setColorAt(0.0, QColor(a.red(), a.green(), a.blue(), int(45 + 55 * pulse)))
        halo.setColorAt(0.6, QColor(a.red(), a.green(), a.blue(), int(15 + 22 * pulse)))
        halo.setColorAt(1.0, QColor(a.red(), a.green(), a.blue(), 0))
        painter.setBrush(halo)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(center, halo_r, halo_r)

        # Kernkoerper (Radial-Verlauf)
        core = QRadialGradient(center, core_r)
        white_core = QColor("#eaf6ff")
        white_core.setAlpha(int(160 + 70 * intensity))
        core.setColorAt(0.0, white_core)
        inner_glow = QColor(base)
        inner_glow.setAlpha(190)
        core.setColorAt(0.55, inner_glow)
        violet_edge = QColor(accent)
        violet_edge.setAlpha(90)
        core.setColorAt(0.85, violet_edge)
        transparent = QColor(base)
        transparent.setAlpha(0)
        core.setColorAt(1.0, transparent)
        painter.setBrush(core)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(center, core_r, core_r)

        # Rotierende Innenringe (zeigen Bewegung im Kern)
        accent_col = QColor(accent)
        # innerer Ring, mitlaufend
        self._draw_spin_ring(painter, center, core_r * 0.66, accent_col,
                             math.degrees(self._t * 95.0), 3, 58.0, int(120 + 90 * intensity))
        # aeusserer Innenring, gegenlaeufig
        self._draw_spin_ring(painter, center, core_r * 0.82, accent_col,
                             -math.degrees(self._t * 60.0), 2, 80.0, int(90 + 70 * intensity))

        # Umlaufende Satelliten-Punkte
        sat_n = 4
        sat_r = core_r * 1.16
        sat_base = QColor("#ffffff")
        for i in range(sat_n):
            ang = self._t * 1.5 + i * (math.tau / sat_n)
            p = QPointF(center.x() + sat_r * math.cos(ang),
                        center.y() + sat_r * math.sin(ang))
            col = QColor(sat_base)
            col.setAlpha(int(190 + 60 * intensity))
            painter.setBrush(col)
            painter.setPen(Qt.NoPen)
            painter.drawEllipse(p, 3.4, 3.4)

        # Glanz-Aufhellung
        hx = center.x() - core_r * 0.30
        hy = center.y() - core_r * 0.32
        hp = QPointF(hx, hy)
        highlight = QRadialGradient(hp, core_r * 0.6)
        hc = QColor("#ffffff")
        hc.setAlpha(int(150 + 60 * intensity))
        highlight.setColorAt(0.0, hc)
        highlight.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setBrush(highlight)
        painter.setPen(Qt.NoPen)
        painter.drawEllipse(hp, core_r * 0.6, core_r * 0.6)

        # Leuchtender Rand
        rim = QPen(QColor(accent))
        rim.setColor(QColor(a.red(), a.green(), a.blue(), int(150 + 80 * intensity)))
        rim.setWidthF(2.0)
        painter.setPen(rim)
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(center, core_r, core_r)

    def _draw_spin_ring(self, painter, center, radius, color, rotation,
                        segments, span, alpha) -> None:
        """Hilfsmethode: gestrichelter, rotierender Ring im Kern."""
        pen = QPen(QColor(color))
        pen.setWidthF(2.5)
        c = QColor(color)
        c.setAlpha(alpha)
        pen.setColor(c)
        painter.setPen(pen)
        rect = QRectF(center.x() - radius, center.y() - radius, radius * 2, radius * 2)
        gap = 360.0 / segments - span
        for i in range(segments):
            start = rotation + i * (span + gap)
            painter.drawArc(rect, int(start * 16), int(span * 16))

    # ------------------------------------------------------------------
    def _draw_wavy(self, painter, center, max_radius, accent, intensity) -> None:
        """Welliger, animierter Aussenrand des Orbs."""
        steps = 140
        base_r = max_radius * 0.88
        amp = min(7.0 + 6.0 * intensity + 5.0 * self._level, max_radius * 0.08)
        pts = []
        for i in range(steps + 1):
            a = math.tau * i / steps
            wave = (math.sin(a * 5.0 + self._t * 2.6) * amp
                    + math.sin(a * 9.0 - self._t * 1.7) * amp * 0.5)
            r = base_r + wave
            pts.append(QPointF(center.x() + r * math.cos(a),
                               center.y() + r * math.sin(a)))
        col = QColor(accent)
        col.setAlpha(int(110 + 110 * intensity))
        pen = QPen(col)
        pen.setWidthF(2.2)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(QPolygonF(pts))

    # ------------------------------------------------------------------
    def _draw_waveform(self, painter, center, max_radius) -> None:
        """Reaktiver Audio-Ring um den Kern, moduliert vom Mikrofon-Pegel."""
        level = self._level
        if level <= 0.001:
            return
        base_r = max_radius * (0.40 + 0.05 * level)
        steps = 80
        points = []
        for i in range(steps + 1):
            ang = math.tau * i / steps
            wave = math.sin(ang * 8.0 + self._t * 9.0) * (4.0 + 16.0 * level)
            wave += math.sin(ang * 17.0 - self._t * 6.0) * (2.0 + 8.0 * level)
            r = base_r + wave + level * 6.0
            x = center.x() + r * math.cos(ang)
            y = center.y() + r * math.sin(ang)
            points.append(QPointF(x, y))
        pen = QPen(QColor(140, 190, 220, int(110 + 130 * level)))  # HUD-Blau
        pen.setWidthF(2.0)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPolygon(QPolygonF(points))
