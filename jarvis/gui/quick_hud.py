"""Kleines Taskbar-HUD fuer Jarvis.

Erscheint beim Klick auf das Tray-Symbol: Status, eine Zeile fuer schnelle
Texteingaben und ein Sprechen-Knopf. Das Hauptfenster bleibt dabei im
Hintergrund - das Widget ist bewusst klein und schliessbar (Esc).
"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from jarvis.gui.theme import C_ACCENT, C_ACCENT_DEEP, C_BASE, C_LINE_STRONG, C_SURFACE, C_TEXT, C_TEXT_MUTED

_WIDGET_STYLE = f"""
QWidget#quickHudBody {{ background: transparent; }}
QLabel#quickHudTitle {{
    color: {C_ACCENT}; font-size: 9pt; font-weight: 700; letter-spacing: 3px;
}}
QLabel#quickHudStatus {{ color: {C_TEXT_MUTED}; font-size: 9pt; }}
QLineEdit#quickHudInput {{
    background: {C_BASE}; color: {C_TEXT};
    border: 1px solid {C_LINE_STRONG}; border-radius: 8px;
    padding: 7px 10px; font-size: 10pt;
}}
QLineEdit#quickHudInput:focus {{ border-color: {C_ACCENT}; }}
QPushButton#quickHudMic {{
    background: {C_ACCENT_DEEP}; color: {C_TEXT};
    border: 1px solid {C_ACCENT}; border-radius: 8px;
    padding: 7px 14px; font-size: 10pt; font-weight: 600;
}}
QPushButton#quickHudMic:hover {{ background: {C_ACCENT}; color: {C_BASE}; }}
QPushButton#quickHudMic[listening="true"] {{
    background: {C_ACCENT}; color: {C_BASE};
}}
QPushButton#quickHudFlat {{
    background: transparent; color: {C_TEXT_MUTED};
    border: none; padding: 5px 8px; font-size: 9pt;
}}
QPushButton#quickHudFlat:hover {{ color: {C_ACCENT}; }}
"""


class QuickHud(QWidget):
    """Frameless Mini-Fenster: Status + Spracheingabe + Schnellbefehl."""

    listen_toggled = Signal()
    text_submitted = Signal(str)
    open_main_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.Tool
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(400, 156)
        self.setStyleSheet(_WIDGET_STYLE)
        self._drag_offset = None
        self._listening = False

        body = QWidget(self)
        body.setObjectName("quickHudBody")
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.addWidget(body)

        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(9)

        head = QHBoxLayout()
        head.setSpacing(8)
        self.title = QLabel("JARVIS")
        self.title.setObjectName("quickHudTitle")
        self.status = QLabel("Bereit")
        self.status.setObjectName("quickHudStatus")
        self.close_btn = QPushButton("\u00d7")
        self.close_btn.setObjectName("quickHudFlat")
        self.close_btn.setFixedWidth(26)
        self.close_btn.setToolTip("Schliessen (Esc)")
        self.close_btn.clicked.connect(self.hide)
        head.addWidget(self.title)
        head.addWidget(self.status, 1)
        head.addWidget(self.close_btn)
        layout.addLayout(head)

        self.input = QLineEdit()
        self.input.setObjectName("quickHudInput")
        self.input.setPlaceholderText("Befehl eingeben \u2026")
        self.input.returnPressed.connect(self._submit)
        layout.addWidget(self.input)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.mic_btn = QPushButton("Sprechen")
        self.mic_btn.setObjectName("quickHudMic")
        self.mic_btn.setProperty("listening", "false")
        self.mic_btn.setToolTip("Sprachaufnahme starten/stoppen")
        self.mic_btn.clicked.connect(self.listen_toggled.emit)
        open_btn = QPushButton("Hauptfenster")
        open_btn.setObjectName("quickHudFlat")
        open_btn.clicked.connect(self.open_main_requested.emit)
        row.addWidget(self.mic_btn, 1)
        row.addWidget(open_btn)
        layout.addLayout(row)

    # ------------------------------------------------------------------
    def set_status(self, text: str) -> None:
        if text:
            self.status.setText(text)

    def set_listening(self, listening: bool) -> None:
        self._listening = bool(listening)
        self.mic_btn.setText("Stopp" if listening else "Sprechen")
        self.mic_btn.setProperty("listening", "true" if listening else "false")
        # Eigenschaft geaendert -> Stylesheet neu anwenden.
        self.mic_btn.style().unpolish(self.mic_btn)
        self.mic_btn.style().polish(self.mic_btn)

    def is_listening(self) -> bool:
        return self._listening

    def _submit(self) -> None:
        text = self.input.text().strip()
        if not text:
            return
        self.input.clear()
        self.text_submitted.emit(text)

    # ------------------------------------------------------------------
    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.input.setFocus()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 14, 14)
        painter.fillPath(path, QColor(C_SURFACE))
        painter.setPen(QPen(QColor(C_LINE_STRONG), 1))
        painter.drawPath(path)
        # Feine Akzentlinie oben: macht das Fenster als Jarvis-Element lesbar.
        accent = QPainterPath()
        accent.moveTo(rect.left() + 16, rect.top() + 1)
        accent.lineTo(QPointF(rect.right() - 16, rect.top() + 1))
        painter.setPen(QPen(QColor(C_ACCENT), 2))
        painter.drawPath(accent)
