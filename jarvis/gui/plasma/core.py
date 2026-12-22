"""Der zentrale Plasmakern.

Zeichnet eine warme, atmende Kugel mit Ringen, Strahlen und Partikeln.
Damit die Animation flüssig bleibt und die CPU nicht frisst:

* Alle Verläufe werden **einmal** in QPixmaps vorgerendert und pro Frame nur
  skaliert gezeichnet - keine QRadialGradient-Erzeugung im 30-fps-Takt.
* Der Timer läuft nur, solange das Widget sichtbar ist.
* Im Leerlauf wird die Bildrate an die langsame Bewegung angepasst
  (10 fps mit Fokus, 2 fps im Hintergrund). Aktive Zustände laufen mit
  30 fps. Der Kern zeichnet undurchsichtig, damit nicht bei jedem Frame
  das ganze Fenster neu gezeichnet werden muss.
* Wird ein Frame teuer (schwache GPU/CPU), vergrößert sich das Intervall
  automatisch - die Animation wird ruhiger statt ruckelig.

Zustände und Tempo (laut Vorgabe):
    idle       0,45 Hz, Helligkeit/Größe +-3,5 % (ganz sanft)
    listening  Ruhe, bis Sprache kommt; Tempo und Größe folgen dem Sprachpegel
    thinking   schnelle Rotation, unruhige Ringe
    speaking   3 Hz, Helligkeit +-20 %, Aura folgt dem Audiopegel
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from jarvis.gui.plasma.palette import (
    C_AMBER,
    C_AMBER_DEEP,
    C_AMBER_HOT,
    C_AMBER_MID,
    C_BG,
)

# (Frequenz in Hz, Amplitude als Anteil des Radius)
_STATE_TEMPO = {
    "idle": (0.45, 0.035),
    "listening": (0.45, 0.03),   # Ruhe; die Stimme hebt Tempo und Amplitude an
    "thinking": (1.6, 0.08),
    "speaking": (3.0, 0.20),
}
# Ab diesem Anteil des Mikrofonpegels gilt es als Sprache (Pegelemitter liefert
# unterhalb der Sprachschwelle 0, dadurch bleibt der Kern bei Rauschen ruhig).
_LEVEL_GAIN = 7.0


class PlasmaCore(QWidget):
    """Animierter Kern; API-kompatibel zum bisherigen Orb."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Undurchsichtig zeichnen statt mit WA_TranslucentBackground.
        # Ein halbtransparentes Kind zwingt Qt, bei JEDEM Animationsframe
        # das komplette Fenster (Buehne, Denkprozess, Beschriftungen)
        # darunter neu zu zeichnen - gemessen rund zwei Drittel der
        # Leerlauf-CPU. Der Kern malt stattdessen den Buehnenhintergrund
        # unter sich selbst (siehe _paint_backdrop), das Ergebnis sieht
        # identisch aus.
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setAutoFillBackground(False)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("Klick öffnet das Schnellmenü")

        self._state = "idle"
        self._level = 0.0
        # Geglaetteter Pegel: schnelle Reaktion auf Sprache, langsames
        # Zurueckfallen, damit die Bewegung nicht springt.
        self._level_disp = 0.0
        self._phase = 0.0
        self._rotation = 0.0
        self._last_tick = time.perf_counter()
        self._wake = 0.0
        self._idle_animation = True
        self._frame_cost = 0.0

        # Vorgerenderte Strahlen: pro Farbe/Deckkraft ein Sprite.
        self._sprite_glow = self._make_glow(512)
        self._sprite_core = self._make_core(512)
        self._sprite_spark = self._make_spark(24)

        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.CoarseTimer)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------------
    # Sprites
    @staticmethod
    def _make_glow(size: int) -> QPixmap:
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing, True)
        center = QPointF(size / 2.0, size / 2.0)
        gradient = QRadialGradient(center, size / 2.0)
        gradient.setColorAt(0.00, QColor(255, 214, 160, 150))
        gradient.setColorAt(0.18, QColor(255, 154, 46, 120))
        gradient.setColorAt(0.42, QColor(232, 118, 26, 58))
        gradient.setColorAt(0.70, QColor(138, 61, 5, 18))
        gradient.setColorAt(1.00, QColor(0, 0, 0, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(gradient)
        painter.drawEllipse(QRectF(0, 0, size, size))
        painter.end()
        return pm

    @staticmethod
    def _make_core(size: int) -> QPixmap:
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing, True)
        center = QPointF(size / 2.0, size / 2.0)
        gradient = QRadialGradient(center, size / 2.0)
        gradient.setColorAt(0.00, QColor(255, 250, 235, 255))
        gradient.setColorAt(0.10, QColor(255, 233, 194, 245))
        gradient.setColorAt(0.22, QColor(255, 154, 46, 210))
        gradient.setColorAt(0.46, QColor(200, 90, 15, 150))
        gradient.setColorAt(0.72, QColor(110, 45, 5, 70))
        gradient.setColorAt(1.00, QColor(40, 12, 0, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(gradient)
        painter.drawEllipse(QRectF(0, 0, size, size))
        painter.end()
        return pm

    @staticmethod
    def _make_spark(size: int) -> QPixmap:
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing, True)
        center = QPointF(size / 2.0, size / 2.0)
        gradient = QRadialGradient(center, size / 2.0)
        gradient.setColorAt(0.0, QColor(255, 244, 214, 255))
        gradient.setColorAt(0.4, QColor(255, 165, 60, 170))
        gradient.setColorAt(1.0, QColor(255, 120, 20, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(gradient)
        painter.drawEllipse(QRectF(0, 0, size, size))
        painter.end()
        return pm

    # ------------------------------------------------------------------
    # Öffentliche API (kompatibel zum bisherigen Orb)
    def set_state(self, state: str) -> None:
        if state not in _STATE_TEMPO:
            state = "idle"
        if state == self._state:
            return
        self._state = state
        self._sync_timer()
        self.update()

    def state(self) -> str:
        return self._state

    def set_level(self, value: float) -> None:
        try:
            self._level = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            self._level = 0.0

    def set_idle_animation(self, enabled: bool) -> None:
        self._idle_animation = bool(enabled)
        self._sync_timer()
        self.update()

    def wake_pulse(self) -> None:
        self._wake = 1.0
        self._sync_timer()
        self.update()

    def sizeHint(self):  # noqa: N802 - Qt-Namensschema
        from PySide6.QtCore import QSize

        return QSize(420, 420)

    # ------------------------------------------------------------------
    # Animation
    def _paint_backdrop(self, painter: QPainter) -> None:
        """Malt den Buehnenhintergrund unter den Kern.

        Der Kern ist undurchsichtig (WA_OpaquePaintEvent), damit Qt beim
        Animieren nicht das ganze Fenster neu zeichnen muss. Die Buehne
        haelt ihren Hintergrund als fertiges QPixmap in ``_bg`` - hier wird
        nur der passende Ausschnitt kopiert. Ist (noch) kein Hintergrund
        vorhanden, wird mit der Grundfarbe gefuellt.
        """
        width, height = self.width(), self.height()
        full = QRectF(0, 0, width, height)
        parent = self.parentWidget()
        pm = getattr(parent, "_bg", None) if parent is not None else None
        if isinstance(pm, QPixmap) and not pm.isNull():
            dpr = pm.devicePixelRatio() or 1.0
            pos = self.pos()
            # Sichtbarer Ausschnitt des Elternhintergrunds in Elternlogik.
            left = max(0.0, float(pos.x()))
            top = max(0.0, float(pos.y()))
            right = min(pm.width() / dpr, pos.x() + width)
            bottom = min(pm.height() / dpr, pos.y() + height)
            if right > left and bottom > top:
                if (left, top) != (float(pos.x()), float(pos.y())) or \
                        (right - left, bottom - top) != (width, height):
                    painter.fillRect(full, QColor(C_BG))
                painter.drawPixmap(
                    QRectF(left - pos.x(), top - pos.y(), right - left, bottom - top),
                    pm,
                    QRectF(left * dpr, top * dpr,
                           (right - left) * dpr, (bottom - top) * dpr),
                )
                return
        painter.fillRect(full, QColor(C_BG))

    def _interval(self) -> int:
        # Im Leerlauf ist die Bewegung langsam (Atmen mit 0,5 Hz, sanfte
        # Drehung). 30 fps dafuer kosteten gemessen ~14 % eines Kerns.
        # Deshalb:
        #   * 10 fps, solange Jarvis den Fokus hat (Bewegung bleibt ruhig)
        #   *  2 fps, wenn ein anderes Programm im Vordergrund ist
        #   * 30 fps nur bei aktiven Zustaenden (Zuhoeren/Denken/Sprechen)
        if self._state == "idle":
            if not self._idle_animation:
                return 0
            window = self.window()
            if window is not None and not window.isActiveWindow():
                return 500
            return 100
        # Aktive Zustaende: 30 fps, 20 fps nur bei nachweislich teuren Frames.
        # Die Rueckkehr auf 30 fps hat eine Hysterese (0,011 s statt 0,016 s),
        # sonst wuerde die Animation zwischen beiden Intervallen pendeln.
        limit = 0.016 if self._timer.interval() <= 33 else 0.011
        return 50 if self._frame_cost > limit else 33

    def _sync_timer(self) -> None:
        interval = self._interval()
        if interval <= 0:
            self._timer.stop()
        elif not self._timer.isActive():
            self._timer.start(interval)
        else:
            self._timer.setInterval(interval)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._last_tick = time.perf_counter()
        self._sync_timer()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._timer.stop()

    def changeEvent(self, event) -> None:  # noqa: N802
        """Aktivierung des Fensters sofort uebernehmen.

        Ohne das wartet die Drosselung nach einem Fokuswechsel bis zum
        naechsten Tick - im Hintergrund also bis zu 0,5 s.
        """
        super().changeEvent(event)
        if event.type() in (QEvent.ActivationChange, QEvent.WindowStateChange):
            self._sync_timer()

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(0.1, now - self._last_tick)
        self._last_tick = now
        freq, _amp = _STATE_TEMPO.get(self._state, _STATE_TEMPO["idle"])
        active = self._state in ("listening", "speaking")
        target = self._level if active else 0.0
        rate = 0.45 if target > self._level_disp else 0.10
        self._level_disp += (target - self._level_disp) * rate
        if self._state == "listening":
            # Ohne Sprache nur ganz sanftes Atmen; erst die Stimme macht die
            # Bewegung lebhaft. Vorher pulsierte der Kern im Dauerbetrieb.
            freq = 0.4 + 1.5 * min(1.0, self._level_disp * _LEVEL_GAIN)
        self._phase = (self._phase + dt * freq * 2.0 * math.pi) % (2.0 * math.pi)
        speed = 0.55 if self._state != "thinking" else 1.5
        self._rotation = (self._rotation + dt * speed * 26.0) % 360.0
        if self._wake > 0.0:
            self._wake = max(0.0, self._wake - dt * 1.6)
        # Frame-Kosten aus dem letzten paintEvent: nach einer kurzen teuren
        # Phase wieder auf 30 fps zurueckkehren, statt bis zum naechsten
        # Statuswechsel bei 20 fps zu bleiben.
        desired = self._interval()
        if desired > 0 and self._timer.interval() != desired:
            self._timer.setInterval(desired)
        self.update()

    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
            # Ereignis annehmen: sonst wandert der Klick zur Buehne, die
            # gerade geoeffnete Menue sofort wieder schliesst.
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        started = time.perf_counter()
        painter = QPainter(self)
        # Zuerst der Buehnenausschnitt: der Kern ist undurchsichtig.
        self._paint_backdrop(painter)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        w, h = self.width(), self.height()
        center = QPointF(w / 2.0, h / 2.0)
        # Das Widget ist absichtlich groesser als die sichtbare Kugel: der
        # weiche Schein braucht Rand, sonst schneidet die Widgetkante ihn ab
        # und das Plasma sitzt sichtbar in einem Rechteck.
        base = min(w, h) / 2.0 * 0.55
        if base <= 2:
            painter.end()
            return

        _freq, amp = _STATE_TEMPO.get(self._state, _STATE_TEMPO["idle"])
        breath = math.sin(self._phase)
        wake = self._wake * 0.35
        # Mikrofonpegel: beim Zuhoeren und (Barge-In) beim Sprechen reagiert
        # der Kern sichtbar auf die Stimme. RMS ist klein -> verstaerken.
        level = 0.0
        if self._state == "listening":
            level = min(1.0, self._level_disp * _LEVEL_GAIN)
            # Nur die Stimme hebt die Bewegung an - ohne Sprache bleibt der
            # Kern bei der sanften Ruhe-Amplitude.
            amp = 0.02 + 0.16 * level
        elif self._state == "speaking":
            level = min(1.0, self._level_disp * 4.0)
        scale = 1.0 + amp * breath + wake + level * 0.18

        glow_size = base * 3.1 * (1.0 + amp * 1.1 * breath + wake * 1.4)
        core_size = base * 2.0 * scale
        painter.setOpacity(0.55 + amp * 2.0 * breath + level * 0.25 + wake)
        painter.drawPixmap(
            QRectF(center.x() - glow_size / 2, center.y() - glow_size / 2,
                   glow_size, glow_size),
            self._sprite_glow,
            QRectF(0, 0, self._sprite_glow.width(), self._sprite_glow.height()),
        )
        painter.setOpacity(1.0)

        # --- Ringe (rotierend, unterschiedlich schnell) -------------------
        self._paint_rings(painter, center, base, breath, level)

        # --- Kern -------------------------------------------------------
        painter.drawPixmap(
            QRectF(center.x() - core_size / 2, center.y() - core_size / 2,
                   core_size, core_size),
            self._sprite_core,
            QRectF(0, 0, self._sprite_core.width(), self._sprite_core.height()),
        )

        # --- Strahlen (Sonnenkorona) und Lichtfahne ---------------------
        self._paint_rays(painter, center, base, breath)
        self._paint_flare(painter, center, base, breath)

        # --- Partikel / Sternenkranz ------------------------------------
        self._paint_particles(painter, center, base, level)

        # --- Sprech-Aura: Ringe, die nach außen laufen ------------------
        if self._state == "speaking" and level > 0.02:
            self._paint_aura(painter, center, base, level)

        painter.end()
        cost = time.perf_counter() - started
        self._frame_cost = self._frame_cost * 0.85 + cost * 0.15

    # ------------------------------------------------------------------
    def _paint_rings(self, painter: QPainter, center: QPointF, base: float,
                     breath: float, level: float) -> None:
        painter.save()
        painter.translate(center)
        for index, (factor, span, alpha, width) in enumerate((
            (0.62, 120.0, 190, 1.6),
            (0.79, 90.0, 130, 1.2),
            (0.94, 150.0, 90, 1.0),
        )):
            radius = base * factor * (1.0 + 0.02 * breath + level * 0.05)
            painter.save()
            direction = 1.0 if index % 2 == 0 else -1.0
            painter.rotate(self._rotation * (1.0 + index * 0.45) * direction)
            color = QColor(C_AMBER)
            color.setAlpha(alpha)
            pen = QPen(color, width)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            rect = QRectF(-radius, -radius, radius * 2, radius * 2)
            painter.drawArc(rect, 0, int(span * 16))
            painter.drawArc(rect, int((span + 70) * 16), int(span * 0.45 * 16))
            painter.restore()

        # Feiner, fast geschlossener Innenring - der "Rand" der Kugel.
        radius = base * 0.55
        edge = QColor(C_AMBER_HOT)
        edge.setAlpha(60 + int(30 * abs(breath)))
        painter.setPen(QPen(edge, 1.0))
        painter.drawEllipse(QPointF(0, 0), radius, radius)
        painter.restore()

    def _paint_rays(self, painter: QPainter, center: QPointF, base: float,
                    breath: float) -> None:
        painter.save()
        painter.translate(center)
        painter.rotate(self._rotation * 0.25)
        count = 18
        for index in range(count):
            angle = (360.0 / count) * index
            wobble = 0.65 + 0.35 * math.sin(self._phase * 2.0 + index * 0.9)
            inner = base * 0.98
            outer = base * (1.05 + 0.30 * wobble + 0.05 * breath)
            color = QColor(C_AMBER)
            color.setAlpha(int(30 + 60 * wobble))
            painter.setPen(QPen(color, 1.0))
            painter.save()
            painter.rotate(angle)
            painter.drawLine(QPointF(inner, 0), QPointF(outer, 0))
            painter.restore()
        painter.restore()

    def _paint_flare(self, painter: QPainter, center: QPointF, base: float,
                     breath: float) -> None:
        """Dünne Lichtfahne waagerecht/senkrecht - der Lens-Flare des Kerns."""
        painter.save()
        painter.translate(center)
        length = base * (2.15 + 0.10 * breath)
        for angle, peak, width in ((0.0, 78, 1.7), (90.0, 42, 1.2)):
            gradient = QLinearGradient(-length, 0.0, length, 0.0)
            gradient.setColorAt(0.00, QColor(255, 235, 200, 0))
            gradient.setColorAt(0.35, QColor(255, 210, 150, int(peak * 0.5)))
            gradient.setColorAt(0.50, QColor(255, 245, 225, peak))
            gradient.setColorAt(0.65, QColor(255, 210, 150, int(peak * 0.5)))
            gradient.setColorAt(1.00, QColor(255, 235, 200, 0))
            painter.save()
            painter.rotate(angle)
            painter.setPen(QPen(gradient, width))
            painter.drawLine(QPointF(-length, 0), QPointF(length, 0))
            painter.restore()
        painter.restore()

    def _paint_particles(self, painter: QPainter, center: QPointF, base: float,
                         level: float) -> None:
        painter.save()
        painter.translate(center)
        phase = self._phase * 0.5
        for index in range(26):
            angle = (index * 137.5) % 360.0 + self._rotation * 0.4
            radius = base * (0.60 + ((index * 17) % 55) / 100.0)
            radius *= 1.0 + 0.03 * math.sin(phase + index)
            rad = math.radians(angle)
            x = math.cos(rad) * radius
            y = math.sin(rad) * radius
            size = 3.0 + (index % 4) * 1.6 + level * 2.0
            painter.setOpacity(0.25 + 0.55 * abs(math.sin(phase * 2 + index)))
            fade = max(0.5, min(1.6, abs(math.sin(phase * 2 + index)) + 0.2))
            painter.drawPixmap(
                QRectF(x - size * fade / 2, y - size * fade / 2,
                       size * fade, size * fade),
                self._sprite_spark,
                QRectF(0, 0, self._sprite_spark.width(),
                       self._sprite_spark.height()),
            )
        painter.setOpacity(1.0)
        painter.restore()

    def _paint_aura(self, painter: QPainter, center: QPointF, base: float,
                    level: float) -> None:
        painter.save()
        painter.translate(center)
        for index in range(3):
            spread = (self._phase / (2 * math.pi) + index / 3.0) % 1.0
            radius = base * (0.75 + spread * 0.95)
            color = QColor(C_AMBER_MID)
            color.setAlpha(int(120 * (1.0 - spread) * (0.4 + level)))
            painter.setPen(QPen(color, 1.4))
            painter.drawEllipse(QPointF(0, 0), radius, radius)
        painter.restore()
