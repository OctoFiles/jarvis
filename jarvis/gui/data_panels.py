"""Live-Daten-Panels (SYSTEM / STATUS) im Glas-Look.

Statt nackter Label-Paaren zeigt jedes Panel eine Kopfzeile mit Akzentstrich
und kompakte Kennwert-Zeilen: Label links, Wert rechtsbündig. Werte, die
Aufmerksamkeit brauchen (CPU/RAM ueber 90 %), werden farblich angehoben.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QGridLayout, QLabel, QSizePolicy, QVBoxLayout

from jarvis.gui.jarvis_style import HudFrame
from jarvis.gui.theme import (
    C_ACCENT,
    C_ACCENT_BRIGHT,
    C_SURFACE,
    C_TEXT,
    C_TEXT_DIM,
    C_TEXT_MUTED,
    GAP_SM,
    RADIUS_MD,
)
from jarvis.utils.logger import log

PANEL_CSS = f"""
QFrame#dataPanel {{ background-color: transparent; }}
QFrame#dataPanel QLabel {{ background: transparent; }}
QLabel#panelTitle {{
    color: {C_TEXT};
    font-size: 9pt;
    font-weight: 700;
    letter-spacing: 2.4px;
}}
QLabel#panelRow  {{ color: {C_TEXT_MUTED}; font-size: 8.5pt; letter-spacing: 0.4px; }}
QLabel#panelValue{{ color: {C_TEXT_DIM}; font-size: 9pt; font-weight: 600; }}
"""


class DataPanel(HudFrame):
    """Ein Panel mit Titel und beliebig vielen Kennwert-Zeilen."""

    def __init__(self, title: str, rows: list[str], parent=None) -> None:
        super().__init__(parent, accent=C_ACCENT, frame_alpha=80,
                         corner_alpha=170, fill=C_SURFACE, radius=RADIUS_MD)
        self.setObjectName("dataPanel")
        self.setStyleSheet(PANEL_CSS)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(GAP_SM)

        # Kopfzeile: Titel + kurzer Akzentstrich darunter.
        head = QLabel(title)
        head.setObjectName("panelTitle")
        layout.addWidget(head)

        rule = QLabel()
        rule.setFixedHeight(1)
        rule.setStyleSheet(f"background-color: {C_ACCENT};")
        rule.setMaximumWidth(28)
        head_row = QVBoxLayout()
        head_row.setSpacing(6)
        head_row.addWidget(head)
        head_row.addWidget(rule)
        layout.addLayout(head_row)

        grid = QGridLayout()
        grid.setContentsMargins(0, 6, 0, 0)
        grid.setHorizontalSpacing(GAP_SM)
        grid.setVerticalSpacing(9)
        grid.setColumnStretch(0, 1)
        self._values: dict[str, QLabel] = {}
        for row_index, row in enumerate(rows):
            label = QLabel(row)
            label.setObjectName("panelRow")
            value = QLabel("\u2013")
            value.setObjectName("panelValue")
            value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            grid.addWidget(label, row_index, 0)
            grid.addWidget(value, row_index, 1)
            self._values[row] = value
        layout.addLayout(grid)

    def set_value(self, row: str, text: str, alert: bool = False) -> None:
        """Setzt einen Wert; ``alert`` hebt ihn farblich hervor."""
        label = self._values.get(row)
        if label is None:
            return
        label.setText(text)
        color = C_ACCENT_BRIGHT if alert else C_TEXT_DIM
        label.setStyleSheet(
            f"QLabel {{ color: {color}; font-size: 9pt; font-weight: 600;"
            " background: transparent; } }"
        )


class StatsController(QObject):
    """Aktualisiert SYSTEM- und STATUS-Panels alle 2 Sekunden."""

    def __init__(self, system_panel: DataPanel, status_panel: DataPanel, parent=None) -> None:
        super().__init__(parent)
        self._system = system_panel
        self._status = status_panel
        self._start_time = time.time()
        self._settings_cache = None
        self._settings_loaded = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.refresh)
        self._timer.start(2000)
        self.refresh()

    def _cached_settings(self):
        """Settings nur gelegentlich neu vom Datenträger lesen.

        Vorher wurde alle 2 s eine JSON-Datei geparst - Dauer-Datei-I/O im
        GUI-Thread. Änderungen aus dem Settings-Dialog brauchen maximal
        30 s, bis sie hier erscheinen.
        """
        now = time.monotonic()
        if self._settings_cache is None or now - self._settings_loaded > 30.0:
            from jarvis.config.settings import Settings
            self._settings_cache = Settings.load()
            self._settings_loaded = now
        return self._settings_cache

    def refresh(self) -> None:
        cpu_text, ram_text = "\u2013", "\u2013"
        cpu_alert = ram_alert = False
        try:
            import psutil

            cpu = psutil.cpu_percent(interval=None)
            ram = psutil.virtual_memory().percent
            cpu_text, cpu_alert = f"{cpu:.0f} %", cpu >= 90
            ram_text, ram_alert = f"{ram:.0f} %", ram >= 90
        except Exception as exc:
            log.warning("Systemwerte konnten nicht gelesen werden: %s", exc)
        self._system.set_value("CPU", cpu_text, cpu_alert)
        self._system.set_value("RAM", ram_text, ram_alert)
        uptime_seconds = int(time.time() - self._start_time)
        hours, remainder = divmod(uptime_seconds, 3600)
        minutes, _seconds = divmod(remainder, 60)
        self._system.set_value("Uptime", f"{hours:02d}:{minutes:02d}")

        try:
            settings = self._cached_settings()
            self._status.set_value("Modell", settings.model_name or "\u2013")
            self._status.set_value("Sprache", (settings.stt_language or "de").upper())
        except Exception as exc:
            log.warning("Status-Panel-Settings konnten nicht gelesen werden: %s", exc)
        self._status.set_value("Zeit", time.strftime("%H:%M"))
