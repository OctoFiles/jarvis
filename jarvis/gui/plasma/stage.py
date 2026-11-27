"""Bühne der neuen Oberfläche: Kern, Äste, Schnellmenü, Eingabe, Verlauf.

Die Bühne ist das einzige Zentralwidget. Sie enthält keine Fachlogik - sie
zeigt Zustand an und reicht Bedienwünsche über die normalen Qt-Signale der
eingebetteten Knöpfe weiter. Dadurch bleibt die Anbindung im MainWindow
unverändert schlank.
"""
from __future__ import annotations

import os
import time

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from jarvis.gui import icons
from jarvis.gui.chat_widget import ChatWidget
from jarvis.gui.plasma.core import PlasmaCore
from jarvis.gui.plasma.mindmap import MindMap
from jarvis.gui.plasma.palette import (
    BOTTOM_BAR_HEIGHT,
    BOTTOM_BAR_MARGIN,
    C_AMBER,
    C_AMBER_DEEP,
    C_AMBER_DIM,
    C_AMBER_FAINT,
    C_AMBER_HOT,
    C_AMBER_MID,
    C_BG,
    C_BG_GLOW,
    C_ERR,
    C_OK,
    C_PANEL,
    C_TEXT,
    C_TEXT_DIM,
    C_TEXT_MUTED,
    C_WARN,
    DRAWER_WIDTH,
    GAP_MD,
    GAP_SM,
    MINDMAP_AUTO_COLLAPSE_MS,
    RADIUS_MD,
    rgba,
)
from jarvis.gui.plasma.radial import RadialMenu
from jarvis.gui.plasma.thoughts import THOUGHT_WIDTH, ThoughtTrace
from jarvis.utils.logger import log

_STATUS_COLORS = {
    "idle": C_TEXT_MUTED,
    "listening": C_AMBER_HOT,
    "thinking": C_WARN,
    "speaking": C_OK,
}

_CSS = f"""
QWidget#plasmaStage {{ background: {C_BG}; }}
QLabel#heroStatus {{
    color: {C_TEXT_MUTED};
    font-size: 8.6pt;
    letter-spacing: 2.4px;
    background: transparent;
}}
QLabel#connDot {{ background: transparent; font-size: 10pt; }}
QLabel#connText {{
    color: {C_TEXT_MUTED};
    font-size: 8pt;
    letter-spacing: 0.8px;
    background: transparent;
}}
QLabel#chipCaption {{
    color: {C_AMBER_FAINT};
    font-size: 6.9pt;
    letter-spacing: 1.3px;
    background: transparent;
}}
QLabel#chipValue {{
    color: {C_AMBER};
    font-size: 8.4pt;
    background: transparent;
}}
QFrame#inputShell {{
    background: {rgba('#0c0906', 232)};
    border: 1px solid {rgba(C_AMBER, 70)};
    border-radius: 26px;
}}
QFrame#inputShell[focused="true"] {{
    border: 1px solid {rgba(C_AMBER, 190)};
    background: {rgba('#110b06', 246)};
}}
QLineEdit#inputField {{
    background: transparent;
    border: none;
    color: {C_TEXT};
    font-size: 10.5pt;
    padding: 0px 4px;
    selection-background-color: {rgba(C_AMBER, 120)};
    selection-color: {C_BG};
}}
QPushButton#micButton, QPushButton#sendButton, QPushButton#historyButton {{
    background: {rgba(C_AMBER, 16)};
    border: 1px solid {rgba(C_AMBER, 120)};
    border-radius: 19px;
    color: {C_AMBER};
    font-family: "Segoe UI Symbol", "Segoe UI";
    font-size: 11pt;
    padding: 0px;
}}
QPushButton#micButton:hover, QPushButton#sendButton:hover,
QPushButton#historyButton:hover {{
    background: {rgba(C_AMBER, 55)};
    color: {C_AMBER_HOT};
}}
QPushButton#micButton:checked, QPushButton#historyButton:checked {{
    background: {rgba(C_AMBER, 85)};
    border-color: {C_AMBER_HOT};
    color: {C_AMBER_HOT};
}}
QPushButton#micButton:disabled {{ color: {C_AMBER_FAINT}; border-color: {C_AMBER_FAINT}; }}
QFrame#chatDrawer {{
    background: {rgba('#0a0705', 244)};
    border: 1px solid {rgba(C_AMBER, 70)};
    border-radius: 18px;
}}
QLabel#drawerTitle {{
    color: {C_AMBER};
    font-size: 8.4pt;
    letter-spacing: 2.6px;
}}
QPushButton#drawerClose {{
    background: transparent;
    border: none;
    color: {C_AMBER_DIM};
    font-size: 11pt;
    padding: 0px;
}}
QPushButton#drawerClose:hover {{ color: {C_AMBER_HOT}; }}
QPlainTextEdit#thoughtPanel {{
    background: {rgba('#0e0a06', 235)};
    border: 1px solid {rgba(C_AMBER, 50)};
    border-radius: 10px;
    color: {C_AMBER_DIM};
    font-size: 8.6pt;
    padding: 6px;
}}
QLabel#thoughtLabel {{ color: {C_AMBER_FAINT}; font-size: 7.6pt;
    letter-spacing: 1.4px; }}
QLabel#zenHint {{ color: {C_AMBER_DIM}; font-size: 9pt;
    letter-spacing: 1.2px; background: transparent; }}
QLabel#bubbleName {{ color: {C_AMBER_DIM}; }}
QLabel#bubbleTime {{ color: {C_AMBER_FAINT}; }}
QLabel#bubbleTextUser {{ color: #fff1de; }}
QLabel#bubbleTextJarvis {{ color: {C_TEXT}; }}
QPushButton#copyButton {{ color: {C_AMBER_FAINT}; }}
QPushButton#copyButton:hover {{ color: {C_AMBER}; }}
"""


class _InfoChip(QFrame):
    """Kleiner Kennwert oben rechts; ``value_label`` für bestehenden Code."""

    def __init__(self, caption: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("QFrame { background: transparent; border: none; }")
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(1)
        top = QLabel(caption)
        top.setObjectName("chipCaption")
        top.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.value_label = QLabel("\u2026")
        self.value_label.setObjectName("chipValue")
        self.value_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.value_label.setMaximumWidth(200)
        box.addWidget(top)
        box.addWidget(self.value_label)


class JarvisStage(QWidget):
    """Die komplette Oberfläche in einem Widget."""

    settings_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("plasmaStage")
        self.setStyleSheet(_CSS)
        self.setMinimumSize(760, 600)
        self.setMouseTracking(True)

        self._zen = False
        self._chat_open = False
        self._bg: QPixmap | None = None
        self._bg_size = QSize(0, 0)
        self._model_name = ""
        self._core_d = 360
        self._workspace = os.getcwd()
        self._system_nodes: list[tuple[str, str]] = []
        self._stats_primed = False
        self._started = time.time()
        self._drawer_anim: QPropertyAnimation | None = None

        # ---- Kern und Overlays -----------------------------------------
        self.core = PlasmaCore(self)
        self.mindmap = MindMap(self)
        # Der Denkprozess liegt zwischen Bühne und Menü: sichtbar über dem
        # Hintergrund, aber unter dem Radialmenü.
        self.thought_trace = ThoughtTrace(self)
        self.radial = RadialMenu(self)

        # ---- Kopfzeile: Status mittig, Verbindung links, Kennwerte rechts
        self.hero_status = QLabel("STATUS \u00b7 BEREIT", self)
        self.hero_status.setObjectName("heroStatus")
        self.hero_status.setAlignment(Qt.AlignCenter)
        self.hero_status.setAttribute(Qt.WA_TransparentForMouseEvents, True)

        self.conn_dot = QLabel("\u25cf", self)
        self.conn_dot.setObjectName("connDot")
        self.conn_text = QLabel("Pr\u00fcfe Verbindung \u2026", self)
        self.conn_text.setObjectName("connText")

        self.chip_lm = _InfoChip("VERBINDUNG", self)
        self.chip_model = _InfoChip("MODELL", self)

        # ---- Schnellmenü-Knöpfe (bleiben die alten QPushButtons) --------
        self.voice_toggle = self._make_menu_button(
            "mic",
            "Sprachsteuerung starten \u2013 dauerhaft zuh\u00f6ren",
            checkable=True,
        )
        self.tts_toggle = self._make_menu_button(
            "volume", "Vorlesen", checkable=True)
        self.data_toggle = self._make_menu_button(
            "chart", "System-Ast auf- oder zuklappen", checkable=True)
        self.zen_btn = self._make_menu_button(
            "moon", "Ruhemodus \u2013 nur der Kern bleibt", checkable=True)
        self.settings_btn = self._make_menu_button(
            "gear", "Einstellungen")
        self.settings_btn.clicked.connect(self.settings_requested)
        for button in (self.voice_toggle, self.tts_toggle, self.data_toggle,
                       self.zen_btn, self.settings_btn):
            self.radial.add_button(button)

        # ---- Eingabeleiste ---------------------------------------------
        self.input_shell = QFrame(self)
        self.input_shell.setObjectName("inputShell")
        bar = QHBoxLayout(self.input_shell)
        bar.setContentsMargins(10, 6, 10, 6)
        bar.setSpacing(GAP_SM)

        self.mic_button = QPushButton()
        self.mic_button.setObjectName("micButton")
        self.mic_button.setCheckable(True)
        self.mic_button.setFixedSize(38, 38)
        self.mic_button.setCursor(Qt.PointingHandCursor)
        icons.apply(self.mic_button, "mic", 17)
        self.mic_button.setToolTip(
            "Einmalig sprechen \u2013 stoppt automatisch nach dem Sprechen")

        self.input_field = QLineEdit()
        self.input_field.setObjectName("inputField")
        self.input_field.setPlaceholderText(
            "Sag oder schreibe etwas \u2026   \u201e\u00d6ffne Chrome\u201c  \u00b7  "
            "\u201eWie ist der CPU-Status?\u201c")
        self.input_field.setMinimumHeight(36)
        self.input_field.setFrame(False)

        self.send_button = QPushButton()
        self.send_button.setObjectName("sendButton")
        self.send_button.setFixedSize(38, 38)
        self.send_button.setCursor(Qt.PointingHandCursor)
        icons.apply(self.send_button, "send", 17)
        self.send_button.setToolTip("Senden")

        self.chat_toggle = QPushButton()
        self.chat_toggle.setObjectName("historyButton")
        self.chat_toggle.setCheckable(True)
        self.chat_toggle.setFixedSize(38, 38)
        self.chat_toggle.setCursor(Qt.PointingHandCursor)
        icons.apply(self.chat_toggle, "up", 15)
        self.chat_toggle.setToolTip("Chat-Verlauf ein- oder ausklappen")

        bar.addWidget(self.mic_button)
        bar.addWidget(self.input_field, 1)
        bar.addWidget(self.send_button)
        bar.addWidget(self.chat_toggle)

        # ---- Chat-Verlauf als Schublade --------------------------------
        self.drawer = QFrame(self)
        self.drawer.setObjectName("chatDrawer")
        drawer_box = QVBoxLayout(self.drawer)
        drawer_box.setContentsMargins(12, 10, 12, 12)
        drawer_box.setSpacing(GAP_SM)

        drawer_head = QHBoxLayout()
        drawer_head.setContentsMargins(2, 0, 2, 0)
        title = QLabel("CHAT-HISTORIE")
        title.setObjectName("drawerTitle")
        close_btn = QPushButton()
        close_btn.setObjectName("drawerClose")
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setFixedSize(22, 22)
        icons.apply(close_btn, "close", 12)
        close_btn.setToolTip("Verlauf einklappen")
        close_btn.clicked.connect(self._close_drawer_clicked)
        drawer_head.addWidget(title)
        drawer_head.addStretch(1)
        drawer_head.addWidget(close_btn)
        drawer_box.addLayout(drawer_head)

        self.chat = ChatWidget()
        self.chat.setStyleSheet("QWidget { background: transparent; }")
        drawer_box.addWidget(self.chat, 1)

        self.thought_bar = QFrame()
        thought_row = QHBoxLayout(self.thought_bar)
        thought_row.setContentsMargins(0, 0, 0, 0)
        thought_row.setSpacing(GAP_SM)
        self.thought_toggle = QPushButton()
        self.thought_toggle.setObjectName("drawerClose")
        self.thought_toggle.setCheckable(True)
        self.thought_toggle.setCursor(Qt.PointingHandCursor)
        self.thought_toggle.setFixedSize(22, 22)
        icons.apply(self.thought_toggle, "info", 12)
        self.thought_toggle.setToolTip("Denkprozess anzeigen/ausblenden")
        self.thought_label = QLabel("DENKPROZESS")
        self.thought_label.setObjectName("thoughtLabel")
        thought_row.addWidget(self.thought_toggle)
        thought_row.addWidget(self.thought_label)
        thought_row.addStretch(1)
        drawer_box.addWidget(self.thought_bar)

        self.thought_panel = QPlainTextEdit()
        self.thought_panel.setObjectName("thoughtPanel")
        self.thought_panel.setReadOnly(True)
        self.thought_panel.setPlaceholderText("Noch kein Denkprozess.")
        self.thought_panel.setFixedHeight(96)
        self.thought_panel.setVisible(False)
        drawer_box.addWidget(self.thought_panel)

        self.content_widget = self.drawer
        self.drawer.hide()

        # ---- Zen-Hinweis ----------------------------------------------
        self.zen_hint = QLabel("Klick irgendwo beendet den Ruhemodus", self)
        self.zen_hint.setObjectName("zenHint")
        self.zen_hint.setAlignment(Qt.AlignCenter)
        self.zen_hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.zen_hint.hide()

        # ---- Verdrahtung ----------------------------------------------
        self.core.clicked.connect(self.toggle_menu)
        self.chat_toggle.toggled.connect(self.set_chat_open)
        self.zen_btn.toggled.connect(self.set_zen)
        self.data_toggle.toggled.connect(self._on_data_toggled)

        self._stats_timer = QTimer(self)
        self._stats_timer.timeout.connect(self._refresh_stats)
        self._stats_timer.start(2000)
        self._refresh_stats()

        self._zen_hint_timer = QTimer(self)
        self._zen_hint_timer.setSingleShot(True)
        self._zen_hint_timer.timeout.connect(self.zen_hint.hide)

    # ------------------------------------------------------------------
    # Aufbau-Helfer
    def _make_menu_button(self, icon_name: str, tooltip: str,
                          checkable: bool = False) -> QPushButton:
        """Runder Menüknopf mit Icon (kein Text - die Form spricht)."""
        button = QPushButton()
        button.setCheckable(checkable)
        button.setToolTip(tooltip)
        icons.apply(button, icon_name, 19)
        return button

    def add_menu_button(self, button: QPushButton) -> None:
        """Weitere Schnellaktion (z. B. Stopp) ins Radialmenü hängen."""
        self.radial.add_button(button)

    # ------------------------------------------------------------------
    # Öffentliche API für das MainWindow
    def set_status(self, text: str) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        self.hero_status.setText(f"STATUS \u00b7 {clean.upper()}")

    def set_status_color(self, state: str) -> None:
        color = _STATUS_COLORS.get(state, C_TEXT_MUTED)
        self.hero_status.setStyleSheet(
            f"QLabel {{ color: {color}; font-size: 8.6pt;"
            " letter-spacing: 2.4px; background: transparent; }"
        )

    def set_connection(self, state: str, text: str) -> None:
        color = {"pending": C_WARN, "online": C_OK, "offline": C_ERR}.get(
            state, C_TEXT_MUTED)
        self.conn_dot.setStyleSheet(
            f"QLabel {{ color: {color}; font-size: 10pt; background: transparent; }}"
        )
        self.conn_text.setText(text)
        self.conn_text.setToolTip(text)

    def set_model_name(self, name: str) -> None:
        self._model_name = name or ""
        short = self._model_name.split("/")[-1]
        if len(short) > 26:
            short = short[:25] + "\u2026"
        self.chip_model.value_label.setText(short or "\u2013")
        self.chip_model.value_label.setToolTip(self._model_name)

    def set_workspace(self, path: str) -> None:
        if path:
            self._workspace = path

    def core_center(self) -> QPoint:
        geo = self.core.geometry()
        return geo.center()

    def _radial_radius(self) -> int:
        """Abstand der Menüknöpfe vom Kern (immer relativ zur Kugelgröße).

        Knapp außerhalb des sichtbaren Balls: die Knöpfe sollen den Kern
        umschließen, aber nicht in die Mindmap-Karten hineinragen.
        """
        return int(self._core_d * 0.50 + 44)

    # ------------------------------------------------------------------
    # Schnellmenü
    def toggle_menu(self) -> None:
        if self.radial.is_open():
            self.radial.close_menu()
            return
        log.info("Schnellmenue geoeffnet (%d Aktionen)", len(self.radial.buttons))
        self.radial.open_at(self.core_center(), self._radial_radius())

    def close_menu(self) -> None:
        self.radial.close_menu()

    # ------------------------------------------------------------------
    # Denkprozess (verblassende Liste links)
    def begin_thoughts(self) -> None:
        """Neue Anfrage: Denkprozess-Liste leeren und einblenden."""
        if self._zen:
            return
        self.thought_trace.begin()

    def push_thought(self, text: str) -> None:
        """Einen Denkschritt an die Liste anhängen."""
        if self._zen:
            return
        self.thought_trace.push(text)

    def note_thought(self, text: str) -> None:
        """Arbeitsschritt (Status/Werkzeug) leise in das Denkprozess-Fach."""
        if self._zen:
            return
        self.thought_trace.note(text)

    def end_thoughts(self) -> None:
        """Antwort fertig: Liste tritt leise in den Hintergrund."""
        self.thought_trace.end()

    def clear_thoughts(self) -> None:
        self.thought_trace.clear()

    # ------------------------------------------------------------------
    # Chat-Schublade
    def set_chat_open(self, open_: bool) -> None:
        open_ = bool(open_)
        if open_ == self._chat_open:
            return
        self._chat_open = open_
        self.chat_toggle.setChecked(open_)
        icons.apply(self.chat_toggle, "down" if open_ else "up", 15)
        self._relayout()
        if open_:
            # Der Verlauf kann schon gefuellt sein, waehrend die Schublade zu
            # war; dann sitzen die Blasen auf einer veralteten Breite.
            self.chat.retune()
        target_x = 24 if open_ else -self.drawer.width() - 20
        if not self.drawer.isVisible():
            self.drawer.show()
            start_x = -self.drawer.width() - 20
        else:
            start_x = self.drawer.x()
        anim = QPropertyAnimation(self.drawer, b"pos", self)
        anim.setDuration(280)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.setStartValue(QPoint(start_x, self.drawer.y()))
        anim.setEndValue(QPoint(target_x, self.drawer.y()))
        if not open_:
            anim.finished.connect(self.drawer.hide)
        anim.start()
        self._drawer_anim = anim

    def _close_drawer_clicked(self) -> None:
        self.set_chat_open(False)

    # ------------------------------------------------------------------
    # Ruhemodus
    def set_zen(self, zen: bool) -> None:
        zen = bool(zen)
        self._zen = zen
        self.zen_btn.blockSignals(True)
        self.zen_btn.setChecked(zen)
        self.zen_btn.blockSignals(False)
        for widget in (self.hero_status, self.conn_dot, self.conn_text,
                       self.chip_lm, self.chip_model, self.input_shell):
            widget.setVisible(not zen)
        if zen:
            self.radial.close_menu()
            self.set_chat_open(False)
            self.thought_trace.hide()
            self.zen_hint.show()
            self.position_zen_hint()
            self.zen_hint.raise_()
            self._zen_hint_timer.start(2600)
        else:
            self.zen_hint.hide()
            self.thought_trace.restore()
        self._relayout()

    @property
    def zen_active(self) -> bool:
        return self._zen

    def position_zen_hint(self) -> None:
        self.zen_hint.move(
            (self.width() - self.zen_hint.width()) // 2,
            self.height() - 110,
        )

    # ------------------------------------------------------------------
    # Datenast
    def _system_nodes_now(self) -> list[tuple[str, str]]:
        return list(self._system_nodes) or [("STATUS", "wird gelesen \u2026")]

    def _on_data_toggled(self, checked: bool) -> None:
        if checked:
            self.mindmap.show_branch("system", "System & Status",
                                     self._system_nodes_now(),
                                     side=1, ttl_ms=MINDMAP_AUTO_COLLAPSE_MS)
        else:
            self.mindmap.collapse("system")

    def collapse_all(self) -> None:
        """Alle Aeste zurueckziehen (z. B. vor einem neuen Thema)."""
        self.mindmap.collapse_all()

    def toggle_system_branch(self) -> None:
        self.data_toggle.setChecked(
            self.mindmap.toggle("system", "System & Status",
                                self._system_nodes_now())
        )

    def _refresh_stats(self) -> None:
        """Haelt den Systemast aktuell - immer die ganze Hardware, nicht nur CPU."""
        nodes: list[tuple[str, str]] = []
        try:
            import psutil

            # Der erste Aufruf von cpu_percent(interval=None) liefert immer
            # 0 % (kein Referenzwert). Frueher wurde hier 200 ms blockierend
            # gemessen - mitten im GUI-Aufbau. Jetzt wird der echte Wert
            # kurz danach per Timer nachgeliefert, ohne den Start zu blockieren.
            if not self._stats_primed:
                self._stats_primed = True
                QTimer.singleShot(250, self._refresh_stats)
                cpu = psutil.cpu_percent(interval=None)
            else:
                cpu = psutil.cpu_percent(interval=None)
            nodes.append(("CPU", f"{cpu:.0f} %"))
            nodes.append(("RAM", f"{psutil.virtual_memory().percent:.0f} %"))
        except Exception as exc:  # pragma: no cover - System ohne psutil
            log.warning("Systemwerte nicht lesbar: %s", exc)
            nodes.extend([("CPU", "\u2013"), ("RAM", "\u2013")])
        try:
            from jarvis.tools import hardware

            cards = hardware.gpus()
            if cards:
                card = cards[0]
                if card.util is not None:
                    value = f"{card.util} %"
                    if card.temp_c is not None:
                        value += f" \u00b7 {card.temp_c}\u00b0"
                    nodes.append(("GPU", value))
                if card.mem_used_mb and card.mem_total_mb:
                    nodes.append(("VRAM", f"{card.mem_used_mb / 1024:.1f} / "
                                          f"{card.mem_total_mb / 1024:.0f} GB"))
            free = sum(free for _d, _u, free, _t in hardware.drives())
            if free:
                nodes.append(("PLATTE", f"{free / 1024:.1f} TB frei" if free >= 1024
                              else f"{free:.0f} GB frei"))
        except Exception as exc:  # pragma: no cover - Hardware nicht lesbar
            log.warning("Hardwarewerte nicht lesbar: %s", exc)
        uptime = int(time.time() - self._started)
        nodes.append(("SITZUNG", f"{uptime // 3600:02d}:{uptime % 3600 // 60:02d}"))
        nodes.append(("MODELL", self._model_name.split("/")[-1] or "\u2013"))
        nodes.append(("UHRZEIT", time.strftime("%H:%M")))
        self._system_nodes = nodes
        self.mindmap.update_branch("system", nodes)

    # ------------------------------------------------------------------
    # Intent-Erkennung: welcher Ast darf aufgehen?
    _INTENTS: tuple[tuple[tuple[str, ...], str], ...] = (
        (("cpu", "ram", "auslastung", "temperatur", "akku", "systemstatus",
          "system-status", "speicher"), "system"),
        (("datei", "ordner", "verzeichnis", "analys", "workspace"), "files"),
        (("gedaechtnis", "ged\u00e4chtnis", "erinner", "gemerkt"), "memory"),
        (("recherche", "such", "wetter", "wikipedia", "news"), "research"),
        (("musik", "song", "spiel ", "spotify", "youtube"), "media"),
    )

    def reveal_for_text(self, text: str) -> None:
        """Klappt bei passenden Stichworten den zugehörigen Ast auf."""
        low = (text or "").lower()
        if not low.strip():
            return
        for keywords, key in self._INTENTS:
            if any(word in low for word in keywords):
                self._show_key(key)
                return

    def _show_key(self, key: str) -> None:
        if key == "system":
            self.data_toggle.blockSignals(True)
            self.data_toggle.setChecked(True)
            self.data_toggle.blockSignals(False)
            self.mindmap.show_branch("system", "System & Status",
                                     self._system_nodes_now(), side=1)
        elif key == "files":
            self.mindmap.show_branch("files", "Dateien & Analyse",
                                     self._file_nodes(), side=-1)
        elif key == "memory":
            self.mindmap.show_branch("memory", "Ged\u00e4chtnis", [
                ("STATUS", "aktiv"),
                ("SPEICHER", "lokale Datei"),
                ("ABRUF", "bei jeder Frage"),
            ], side=1)
        elif key == "research":
            self.mindmap.show_branch("research", "Recherche", [
                ("QUELLE", "Web-Suche"),
                ("MODUS", "live"),
            ], side=-1)
        elif key == "media":
            self.mindmap.show_branch("media", "Medien", [
                ("AUSGABE", "Standardger\u00e4t"),
                ("STEUERUNG", "l\u00e4uft \u00fcber Sprache"),
            ], side=1)

    def _file_nodes(self) -> list[tuple[str, str]]:
        try:
            entries = [e for e in sorted(os.listdir(self._workspace))
                       if not e.startswith(".")][:3]
        except Exception:
            entries = []
        nodes: list[tuple[str, str]] = [("PFAD", os.path.basename(self._workspace) or "workspace")]
        for entry in entries:
            nodes.append(("EINTRAG", entry[:22]))
        return nodes

    _TOOL_BRANCHES: tuple[tuple[tuple[str, ...], str], ...] = (
        (("file", "folder", "read_", "write_", "append_", "list_", "move_",
          "delete_", "create_"), "files"),
        (("system", "battery", "volume", "radio", "brightness", "window",
          "clock", "monitor"), "system"),
        (("memory", "note"), "memory"),
        (("music", "media", "play", "browser", "url", "search"), "media"),
        (("research", "weather", "wiki"), "research"),
    )

    def reveal_tool(self, name: str, ok: bool, detail: str = "") -> None:
        """Zeigt den zum Werkzeug passenden Ast (nach dem Ausführen)."""
        low = (name or "").lower()
        key = None
        for prefixes, branch_key in self._TOOL_BRANCHES:
            if any(prefix in low for prefix in prefixes):
                key = branch_key
                break
        title = {
            "files": "Dateien & Analyse",
            "system": "System & Status",
            "memory": "Ged\u00e4chtnis",
            "media": "Medien",
            "research": "Recherche",
        }.get(key or "", "Aktion")
        nodes = [
            ("WERKZEUG", name),
            ("ERGEBNIS", "erledigt" if ok else "Fehler"),
        ]
        short = " ".join((detail or "").split())
        if short:
            nodes.append(("DETAIL", short[:38]))
        self.mindmap.show_branch(key or "aktion", title, nodes,
                                 ttl_ms=MINDMAP_AUTO_COLLAPSE_MS)

    # ------------------------------------------------------------------
    # Geometrie
    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._relayout()

    def _relayout(self) -> None:
        w, h = max(1, self.width()), max(1, self.height())

        core_d = int(max(220, min(w, h) * 0.50))
        self._core_d = core_d
        cx, cy = w // 2, int(h * 0.46)
        # Das Kern-Widget ist groesser als der sichtbare Ball: der weiche
        # Schein braucht Rand, sonst entsteht ein sichtbares Rechteck.
        span = int(core_d * 1.9)
        self.core.setGeometry(cx - span // 2, cy - span // 2, span, span)

        self.mindmap.setGeometry(0, 0, w, h)
        self.mindmap.set_geometry_hint(QPointF(cx, cy), core_d / 2.0)

        # Denkprozess: schmale Spalte am linken Rand, oberhalb der Karten des
        # linken Astes, unter der Kopfzeile und über der Chat-Schublade.
        bar_h = BOTTOM_BAR_HEIGHT
        drawer_h = min(int(h * 0.60), 560)
        drawer_y = max(70, h - BOTTOM_BAR_MARGIN - bar_h - 16 - drawer_h)
        trace_w = min(THOUGHT_WIDTH, max(220, int(w * 0.27)))
        trace_top = 66
        trace_bottom = max(trace_top + 80,
                           min(int(h * 0.62), cy - int(core_d * 0.30),
                               drawer_y - 12))
        self.thought_trace.setGeometry(22, trace_top, trace_w,
                                       trace_bottom - trace_top)

        self.radial.setGeometry(0, 0, w, h)
        self.radial.reposition(QPoint(cx, cy), self._radial_radius())

        status_w = min(820, w - 120)
        self.hero_status.setGeometry((w - status_w) // 2, 16, status_w, 22)

        self.conn_dot.setGeometry(24, 18, 12, 14)
        self.conn_text.setGeometry(40, 18, 310, 14)

        chip_w = 240
        self.chip_lm.setGeometry(w - chip_w - 24, 10, chip_w, 32)
        self.chip_model.setGeometry(w - chip_w - 24, 44, chip_w, 32)

        bar_w = min(780, max(360, w - 100))
        self.input_shell.setGeometry((w - bar_w) // 2,
                                     h - BOTTOM_BAR_MARGIN - bar_h,
                                     bar_w, bar_h)

        drawer_w = min(DRAWER_WIDTH, max(320, w - 60))
        if self._chat_open:
            self.drawer.setGeometry(24, drawer_y, drawer_w, drawer_h)
        elif not self.drawer.isVisible():
            self.drawer.setGeometry(-drawer_w - 20, drawer_y, drawer_w, drawer_h)

        self.zen_hint.setFixedSize(340, 26)
        if self._zen:
            self.position_zen_hint()

    # ------------------------------------------------------------------
    # Hintergrund
    def _build_background(self) -> None:
        w, h = max(1, self.width()), max(1, self.height())
        dpr = self.devicePixelRatioF() or 1.0
        pm = QPixmap(int(w * dpr), int(h * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(QColor(C_BG))
        painter = QPainter(pm)
        painter.setRenderHint(QPainter.Antialiasing, True)

        # Warmer Schein hinter dem Kern.
        center = QPointF(w / 2.0, h * 0.46)
        glow = QRadialGradient(center, max(w, h) * 0.55)
        glow.setColorAt(0.0, QColor(90, 42, 8, 120))
        glow.setColorAt(0.28, QColor(48, 22, 4, 70))
        glow.setColorAt(0.62, QColor(16, 8, 2, 30))
        glow.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawRect(0, 0, w, h)

        # Feines Raster konzentrischer Ringe.
        ring = QColor(C_AMBER_MID)
        ring.setAlpha(16)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(ring, 1.0))
        for index in range(1, 6):
            radius = min(w, h) * (0.16 * index)
            painter.drawEllipse(center, radius, radius)

        # Waagerechte Horizontlinie mit Verlauf (wie im Referenzbild).
        line = QLinearGradient(0, 0, w, 0)
        line.setColorAt(0.0, QColor(0, 0, 0, 0))
        line.setColorAt(0.5, QColor(255, 154, 46, 34))
        line.setColorAt(1.0, QColor(0, 0, 0, 0))
        painter.setPen(QPen(line, 1.0))
        painter.drawLine(QPointF(0, h * 0.82), QPointF(w, h * 0.82))

        # Sternenstaub.
        spark = QColor(C_AMBER_HOT)
        for index in range(70):
            x = (index * 977) % max(1, w)
            y = (index * 613) % max(1, h)
            spark.setAlpha(20 + (index * 13) % 60)
            painter.setPen(Qt.NoPen)
            painter.setBrush(spark)
            painter.drawEllipse(QPointF(x, y), 0.6 + (index % 3) * 0.4,
                                0.6 + (index % 3) * 0.4)

        painter.end()
        self._bg = pm
        self._bg_size = QSize(w, h)

    def paintEvent(self, event) -> None:  # noqa: N802
        if self._bg is None or self._bg_size != self.size():
            self._build_background()
        painter = QPainter(self)
        if self._bg is not None:
            painter.drawPixmap(0, 0, self._bg)
        painter.end()

    # ------------------------------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._zen:
            self.set_zen(False)
            event.accept()
            return
        # Klick auf freie Flaeche schliesst das Menue; ein Klick auf den
        # Kern selbst hat es gerade geoeffnet und darf es nicht zumachen.
        if self.radial.is_open() and not self.core.geometry().contains(
                event.position().toPoint()):
            self.radial.close_menu()
        super().mousePressEvent(event)
