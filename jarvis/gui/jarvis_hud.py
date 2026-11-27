"""Transparentes, klick-durch Sci-Fi HUD mit Arc-Reactor + Tactical Stats.

Das Overlay liegt ueber dem Desktop, faengt aber keine Mausklicks ab.
Ein SystemMonitor-QThread liefert CPU/RAM/VRAM/GPU-Temperatur (GPU nur NVIDIA).
"""
from __future__ import annotations

import math
import time
import weakref

import psutil
from PySide6.QtCore import Qt, QTimer, QThread, Signal
from PySide6.QtGui import QPainter, QColor, QPen, QFont, QPainterPath, QGuiApplication
from PySide6.QtWidgets import QWidget, QLabel, QApplication

from jarvis.gui.theme import (
    C_ACCENT,
    C_ACCENT_BRIGHT,
    C_ACCENT_GLOW,
    C_TEXT_MUTED,
    C_WARN,
)
from jarvis.utils.logger import log

TEMP_LIMIT = 83
TEMP_WARN_DEBOUNCE = 60.0
# Overlay-Text: weit gesperrt und gedimmt, damit er sich nicht aufdrängt.
NORMAL_LABEL_STYLE = (
    f"QLabel {{ color: {C_TEXT_MUTED}; font-size: 9pt;"
    " letter-spacing: 1.2px; background: transparent; } }"
)
WARN_LABEL_STYLE = (
    f"QLabel {{ color: {C_WARN}; font-size: 9pt; font-weight: 700;"
    " letter-spacing: 1.2px; background: transparent; } }"
)


def _stop_hud_monitor(ref) -> None:
    hud = ref()
    if hud is not None:
        hud._dispose_monitor()


class SystemMonitor(QThread):
    """Pollt Systemwerte im Hintergrund (1 Hz)."""

    stats_ready = Signal(float, float, float, float)  # cpu%, ram%, vram%, gpu_temp°C
    temp_warning = Signal(str)

    def __init__(self, parent=None, temp_limit: int = TEMP_LIMIT) -> None:
        # Parent setzen: ohne Parent kann der QThread zerstoert werden,
        # waehrend run() noch laeuft -> "QThread: Destroyed while thread is
        # still running" und harter Abort des Prozesses.
        super().__init__(parent)
        self._limit = temp_limit
        self._nv = None
        self._nvml = None
        try:
            import pynvml
            pynvml.nvmlInit()
            self._nv = pynvml.nvmlDeviceGetHandleByIndex(0)
            self._nvml = pynvml
        except Exception as exc:
            self._nv = None  # keine NVIDIA-Karte -> Werte bleiben -1
            log.debug("NVML nicht verfuegbar: %s", exc)

    def stop(self) -> None:
        self.requestInterruption()
        self.quit()
        # 200 ms reichten nicht immer: ein laufender NVML-Aufruf kann
        # haengen. Bei Timeout wuerde der Thread beim Zerstoeren abbrechen.
        if not self.wait(1000):
            log.warning("SystemMonitor-Thread stoppte nicht rechtzeitig")

    def _nvml_reinit(self) -> bool:
        if self._nvml is None:
            return False
        try:
            self._nvml.nvmlInit()
            self._nv = self._nvml.nvmlDeviceGetHandleByIndex(0)
            return True
        except Exception as exc:
            log.warning("NVML-Neustart fehlgeschlagen, GPU-Werte deaktiviert: %s", exc)
            self._nv = None
            self._nvml = None
            return False

    def run(self) -> None:
        while not self.isInterruptionRequested():
            cpu = psutil.cpu_percent()
            ram = psutil.virtual_memory().percent
            vram = gpu_temp = -1.0
            if self._nv:
                try:
                    info = self._nvml.nvmlDeviceGetMemoryInfo(self._nv)
                    vram = 100.0 * info.used / info.total
                    gpu_temp = float(self._nvml.nvmlDeviceGetTemperature(
                        self._nv, self._nvml.NVML_TEMPERATURE_GPU))
                except Exception as exc:
                    log.warning("NVML-Abruf fehlgeschlagen: %s", exc)
                    self._nvml_reinit()
                else:
                    if gpu_temp > self._limit:
                        self.temp_warning.emit(f"Warnung: GPU-Temperatur {gpu_temp:.0f} Grad.")
            self.stats_ready.emit(cpu, ram, vram, gpu_temp)
            for _ in range(10):
                if self.isInterruptionRequested():
                    break
                self.msleep(100)


class JarvisHUD(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.SubWindow
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.availableGeometry())
        else:
            self.setGeometry(0, 0, 1920, 1080)  # ggf. an QScreen.geometry() anpassen

        self._state = "idle"   # idle | listening | thinking | speaking
        self._tick_interval = 200
        self._phase = 0.0
        self._stats = (0.0, 0.0, -1.0, -1.0)
        self._warned = False
        self._warn_until = 0.0

        self._labels = {}
        for corner in ("tl", "tr", "bl", "br"):
            lbl = QLabel(self)
            lbl.setStyleSheet(NORMAL_LABEL_STYLE)
            lbl.setFont(QFont("Segoe UI Variable Text", 9))
            self._labels[corner] = lbl
        self._place_labels()

        # Als Kind des HUD: der Thread stirbt garantiert mit dem Widget.
        self._monitor = SystemMonitor(self)
        self._monitor.stats_ready.connect(self._on_stats)
        self._monitor.temp_warning.connect(self._warn)
        self._monitor.start()

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._dispose_monitor)
        self.destroyed.connect(
            lambda *_a, _w=weakref.ref(self): _stop_hud_monitor(_w))

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._apply_rate()

    # ------------------------------------------------------------------
    def __del__(self) -> None:
        try:
            self._dispose_monitor()
        except Exception:
            pass

    def _stop_monitor(self, *_args) -> None:
        """Halt den Polling-Thread an (hide/close). Signale bleiben
        verbunden, damit showEvent ihn sauber fortsetzen kann - erst
        ``_dispose_monitor`` beim endgueltigen Abbau trennt sie."""
        monitor = getattr(self, "_monitor", None)
        if monitor is None:
            return
        try:
            if monitor.isRunning():
                monitor.stop()
        except Exception as exc:
            log.debug("HUD-Monitor konnte nicht sauber gestoppt werden: %s", exc)

    def _dispose_monitor(self, *_args) -> None:
        """Endgueltiger Abbau: Signale trennen und Thread beenden."""
        monitor = getattr(self, "_monitor", None)
        if monitor is None:
            return
        self._monitor = None
        try:
            # Signale zuerst trennen: sonst emittiert der Thread noch,
            # waehrend das Widget am Zerstrecken ist.
            for sig in (monitor.stats_ready, monitor.temp_warning):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
            if monitor.isRunning():
                monitor.stop()
        except Exception as exc:
            log.debug("HUD-Monitor konnte nicht abgebaut werden: %s", exc)

    def _start_monitor(self) -> None:
        monitor = getattr(self, "_monitor", None)
        if monitor is None:
            self._monitor = SystemMonitor(self)
            self._monitor.stats_ready.connect(self._on_stats)
            self._monitor.temp_warning.connect(self._warn)
            self._monitor.start()
            return
        if monitor.isInterruptionRequested():
            monitor.wait(300)
        if not monitor.isRunning():
            monitor.start()

    def set_state(self, state: str) -> None:
        """Wird aus dem Orb-Status des Hauptfensters gespeist."""
        if state == self._state:
            return
        self._state = state
        self._apply_rate()
        self.update()

    def _apply_rate(self) -> None:
        """Passt die Repaint-Rate an die Aktivitaet an.

        Das Overlay ist ein fullscreen-transparentes Widget ueber dem ganzen
        Desktop. Mit 30 fps repaintet es dauerhaft, auch wenn Jarvis nur im
        Leerlauf steht und sich optisch kaum aendert - das kostet konstant
        CPU und GPU-Bandbreite. Aktiv (Wake/hoeren/denken/sprechen) bleibt es
        fluessig, im Leerlauf wird deutlich heruntergeschaltet.
        """
        active = self._state != "idle"
        self._tick_interval = 33 if active else 200
        self._timer.start(self._tick_interval)

    def _tick(self) -> None:
        # Schritt nach Zeit normieren, damit die Animation bei 33 ms und
        # 200 ms gleich schnell laeuft und nur seltener gezeichnet wird.
        interval = getattr(self, "_tick_interval", 33) or 33
        self._phase += 0.08 * (interval / 33.0)
        self.update()

    def _place_labels(self) -> None:
        w, h = self.width(), self.height()
        self._labels["tl"].move(24, 18)
        self._labels["tr"].move(w - 220, 18)
        self._labels["bl"].move(24, h - 40)
        self._labels["br"].move(w - 220, h - 40)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if getattr(self, "_labels", None):
            self._place_labels()

    def _on_stats(self, cpu, ram, vram, gpu_temp) -> None:
        self._stats = (cpu, ram, vram, gpu_temp)
        c, r, v, t = self._stats
        self._labels["tl"].setText(f"CPU {c:.0f}%   RAM {r:.0f}%")
        self._labels["tr"].setText(f"VRAM {v:.0f}%" if v >= 0 else "VRAM n/a")
        self._labels["br"].setText(f"GPU {t:.0f}°C" if t >= 0 else "GPU n/a")
        if self._warned and (t < 0 or t <= TEMP_LIMIT):
            self._warned = False
        if not self._warned:
            self._set_status_online()

    def _set_status_online(self) -> None:
        lbl = self._labels["bl"]
        if lbl.text() == "JARVIS // ONLINE" and lbl.styleSheet() == NORMAL_LABEL_STYLE:
            return
        lbl.setText("JARVIS // ONLINE")
        lbl.setStyleSheet(NORMAL_LABEL_STYLE)

    def _warn(self, msg: str) -> None:
        now = time.monotonic()
        if now < self._warn_until:
            return
        self._warn_until = now + TEMP_WARN_DEBOUNCE
        self._warned = True
        self._labels["bl"].setText("⚠ " + msg)
        self._labels["bl"].setStyleSheet(WARN_LABEL_STYLE)

    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        # Der Reaktor sitzt leicht ueber der Mitte: unten bleibt Platz fuer
        # die Wellenform, ohne dass sie den Bildschirmrand beruehrt.
        cx = self.width() // 2
        cy = int(self.height() * 0.42)
        colors = {
            "idle": QColor(C_ACCENT), "listening": QColor(C_ACCENT_BRIGHT),
            "thinking": QColor(C_ACCENT_GLOW), "speaking": QColor(C_ACCENT_BRIGHT),
        }
        col = colors.get(self._state, QColor(C_ACCENT))

        # ---- Arc-Reaktor ----
        # Drei gestaffelte Ringe: dick/bright fuer den aktiven Zustand,
        # duenn und gedimmt im Standby. Zusaetzlich ein weicher Glow, der
        # die Kante leicht in den Desktop ausblutet.
        p.setBrush(Qt.NoBrush)
        ring_specs = ((72, 5.0, 0.85), (50, 2.0, 0.45), (88, 1.0, 0.30))
        for index, (radius, width, strength) in enumerate(ring_specs):
            glow = QColor(col)
            glow.setAlpha(int(70 * strength))
            for offset in (3.0, 1.5, 0.0):
                pen = QPen(glow, width + offset, Qt.SolidLine)
                pen.setCapStyle(Qt.RoundCap)
                p.setPen(pen)
                spin = self._phase * (1.0 + index * 0.45)
                if index == 0:
                    p.drawArc(cx - radius, cy - radius, radius * 2, radius * 2,
                              int(spin * 16) % 360, int(280 * 16))
                else:
                    p.drawArc(cx - radius, cy - radius, radius * 2, radius * 2,
                              int(spin * 16) % 360, int(200 * 16))
            core = QColor(col)
            core.setAlpha(int(140 * strength))
            p.setPen(QPen(core, max(1.0, width * 0.6)))
            p.drawArc(cx - radius, cy - radius, radius * 2, radius * 2,
                      int(self._phase * 16) % 360, int(280 * 16))

        # ---- Reaktorkern ----
        core_glow = QColor(C_ACCENT_GLOW)
        core_glow.setAlpha(60)
        p.setPen(Qt.NoPen)
        p.setBrush(core_glow)
        p.drawEllipse(cx - 14, cy - 14, 28, 28)
        core = QColor(C_ACCENT_BRIGHT)
        core.setAlpha(120)
        p.setBrush(core)
        p.drawEllipse(cx - 7, cy - 7, 14, 14)

        # ---- Wellenform (listening/speaking) ----
        if self._state in ("listening", "speaking"):
            p.setBrush(Qt.NoBrush)
            speed = 3 if self._state == "speaking" else 1
            for pass_index, (alpha_scale, thickness) in enumerate(
                    ((0.35, 6.0), (1.0, 2.5))):
                wave = QColor(col)
                wave.setAlpha(int(200 * alpha_scale))
                pen = QPen(wave, thickness)
                pen.setCapStyle(Qt.RoundCap)
                p.setPen(pen)
                path = QPainterPath()
                points = 80
                for i in range(points):
                    x = cx - 210 + i * (420 / (points - 1))
                    y = (cy + 158
                         + 34 * (0.5 + 0.5 * math.sin(i * 0.32
                                                      + self._phase * speed)))
                    if i == 0:
                        path.moveTo(x, y)
                    else:
                        path.lineTo(x, y)
                p.drawPath(path)
        p.end()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._start_monitor()

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self._stop_monitor()

    def closeEvent(self, event) -> None:
        # close() == endgueltig (MainWindow setzt danach self.hud = None),
        # also hier schon die Signale trennen.
        self._dispose_monitor()
        super().closeEvent(event)
