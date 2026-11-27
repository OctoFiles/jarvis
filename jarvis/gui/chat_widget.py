"""Chat-Bereich mit Avataren und Sprechblasen.

Gestaltung: ruhige Glas-Bubbles, klar getrennte Rollen, gemeinsame
Ankerkante (Avatare immer aussen) und eine dezente Akzentkante, die
zeigt, wer spricht. Kein lautes HUD-Getoene, damit lange Antworten
angenehm zu lesen sind.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime
from html import escape

from PySide6.QtCore import (
    Qt,
    QByteArray,
    QObject,
    QPropertyAnimation,
    QEasingCurve,
    QTimer,
    QAbstractAnimation,
    Property,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from jarvis.config.settings import data_dir
from jarvis.gui import icons
from jarvis.gui.jarvis_style import HudFrame
from jarvis.gui.plasma.palette import C_AMBER, C_AMBER_HOT
from jarvis.gui.theme import (
    GAP_MD,
    GAP_SM,
    RADIUS_MD,
)
from jarvis.utils.logger import log

MIN_BUBBLE_WIDTH = 180
MAX_BUBBLE_RATIO = 0.78   # Anteil an der Chatbreite
MAX_CHAT_ROWS = 150
# Begruessung beim Start. Sie wird nicht protokolliert und beim Laden des
# Verlaufs uebersprungen - sonst stapelt sich nach mehreren Starts eine
# Kette identischer "Jarvis ist bereit"-Blasen im Verlauf.
GREETING_PREFIX = "Jarvis ist bereit."
# Obergrenze fuer maximumHeight. Qt bietet dafuer keinen exportierten
# Namen (QWIDGETSIZE_MAX), der Wert entspricht dem Standard.
SIZE_MAX = 16777215

# Marker vor Systemzeilen. Ein Textzeichen statt eines Punkt-Widgets,
# damit er bei mehrzeiligem Text auf der ersten Zeile bleibt.
SYSTEM_MARKER = "\u2022 "


def _reset_copy_btn(btn) -> None:
    try:
        btn.setText("kopieren")
    except RuntimeError:
        pass


class _HeightProxy(QObject):
    """Trag Flaeche fuer die Hoehen-Animation.

    QPropertyAnimation braucht ein QObject mit einer Property; ein
    QSpacerItem ist keins, und ein eigenes Signal am Widget waere
    aufwendiger. Der Wert wird nur durchgelesen und im valueChanged
    weitergegeben.
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._value = 0.0

    def _get(self) -> float:
        return self._value

    def _set(self, value: float) -> None:
        self._value = value

    value = Property(float, _get, _set)


class ChatWidget(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        # Vollstaendiges Protokoll: alles Gesagte landet mit Zeitstempel
        # in data/chat_verlauf/JJJJ-MM-TT.txt (eine Datei pro Tag).
        self._hist_lock = threading.Lock()
        try:
            self._hist_dir = os.path.join(data_dir(), "chat_verlauf")
            os.makedirs(self._hist_dir, exist_ok=True)
        except Exception:
            log.exception("Chat-Verlaufverzeichnis konnte nicht angelegt werden")
            self._hist_dir = None

        self._container = QWidget()
        self._container.setObjectName("chatContainer")
        self._layout = QVBoxLayout(self._container)
        self._layout.setAlignment(Qt.AlignTop)
        self._layout.setSpacing(GAP_MD)
        self._layout.setContentsMargins(GAP_MD, GAP_MD, GAP_MD, GAP_MD)

        self._scroll.setWidget(self._container)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._scroll)

        # Gespeicherten Verlauf des heutigen Tages zurueckladen,
        # damit der Chat nach einem Neustart nicht leer ist.
        self._loading_history = False
        self._anims = []          # Refs, damit GC laufende Animationen nicht killt
        self._follow_ticks = 0    # Restliche Nachzieh-Schritte
        # Zeile, in die weitere Systemzeilen einsortiert werden. Wird bei
        # jeder Sprechblase zurückgesetzt, damit das Zusammenfassen nur
        # wirklich aufeinanderfolgende Meldungen betrifft.
        self._last_system_row = None
        self._load_history()
        self._retune_bubbles()

    # ------------------------------------------------------------------
    def _load_history(self, max_entries: int = 60) -> None:
        """Zeigt den heutigen Protokoll-Verlauf wieder im Chat an."""
        if not self._hist_dir:
            return
        filename = os.path.join(self._hist_dir, f"{datetime.now():%Y-%m-%d}.txt")
        if not os.path.exists(filename):
            return
        try:
            with open(filename, encoding="utf-8") as fh:
                raw_lines = fh.read().splitlines()
        except Exception:
            log.exception("Chat-Verlauf konnte nicht gelesen werden")
            return

        import re as _re
        header_re = _re.compile(r"^\[(\d\d:\d\d:\d\d)\] (DU|JARVIS|SYSTEM): (.*)$")
        eintraege: list[tuple[str, list[str]]] = []
        for line in raw_lines:
            m = header_re.match(line)
            if m:
                eintraege.append((m.group(2), [m.group(3)]))
            elif line.strip() and eintraege:
                eintraege[-1][1].append(line)
        if not eintraege:
            return

        self._loading_history = True
        try:
            for who, zeilen in eintraege[-max_entries:]:
                text = "\n".join(zeilen)
                if who == "DU":
                    self.add_user_message(text)
                elif who == "JARVIS":
                    if text.startswith(GREETING_PREFIX):
                        continue
                    self.add_jarvis_message(text)
                else:
                    self.add_system_message(text)
        finally:
            self._loading_history = False

    # ------------------------------------------------------------------
    def _log_history(self, who: str, text: str) -> None:
        """Haengt eine Nachricht an das taegliche Protokoll an."""
        if self._loading_history:
            return
        if not self._hist_dir:
            return
        clean = str(text or "").strip()
        if not clean:
            return
        try:
            now = datetime.now()
            filename = os.path.join(self._hist_dir, f"{now:%Y-%m-%d}.txt")
            line = f"[{now:%H:%M:%S}] {who}: {clean}\n"
            with self._hist_lock:
                with open(filename, "a", encoding="utf-8") as fh:
                    fh.write(line)
        except Exception:
            log.exception("Chat-Protokoll konnte nicht geschrieben werden")

    # ------------------------------------------------------------------
    def add_user_message(self, text: str) -> None:
        self._log_history("DU", text)
        html = escape(text).replace("\n", "<br>")
        # Icon-Schrift statt Emoji: das Avatar folgt damit der Amber-Farbe.
        self._add_bubble(html, "user", icons.glyph("person"), "avatarUser",
                         "bubbleTextUser", align_right=True,
                         header="DU", raw_text=text)

    def add_jarvis_message(self, text: str, log_to_history: bool = True) -> None:
        if log_to_history:
            self._log_history("JARVIS", text)
        html = escape(text).replace("\n", "<br>")
        self._add_bubble(html, "jarvis", icons.glyph("activity"), "avatarJarvis",
                         "bubbleTextJarvis", align_right=False,
                         header="JARVIS", raw_text=text)

    def add_system_message(self, text: str, error: bool = False) -> None:
        """Hinweise/Zustandsmeldungen als dezente Zeile, nicht als Bubble.

        Aufeinanderfolgende Systemzeilen landen in derselben Kapsel – sonst
        entstehen bei mehreren Meldungen (z.B. beim Start) mehrere Zeilen
        untereinander, die lauter wirken als der eigentliche Chat.
        """
        self._log_history("SYSTEM", text)
        cleaned = str(text or "").strip()
        row = None
        if (not error
                and cleaned
                and self._last_system_row is not None):
            row = self._last_system_row
            if row.property("error") or row.property("merged"):
                row = None
        if row is None:
            row = self._make_system_row(error)
            self._layout.addWidget(row)
            self._last_system_row = row if not error else None
        else:
            row.setProperty("merged", True)

        label = row.findChild(QLabel, "systemText")
        if label is not None:
            # Marker steht schon im Text; hinten anhaengen.
            label.setText(label.text() + "  ·  " + escape(cleaned))
        self._trim_rows()
        self._schedule_scroll()

    def _make_system_row(self, error: bool) -> QWidget:
        row = QWidget()
        # Kein eigenes Stylesheet auf dem Container: Qt gibt ein am Widget
        # gesetztes Stylesheet an die Kinder weiter und wuerde so das Aussehen
        # der Kapsel darunter ueberschreiben. Die globale QWidget-Regel
        # liefert bereits den transparenten Hintergrund.
        row.setProperty("error", error)
        row.setProperty("merged", False)
        row.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)

        pill = QFrame(row)
        pill.setObjectName("errorPill" if error else "systemPill")
        pill.setMaximumWidth(self._max_bubble_width())
        pill_layout = QHBoxLayout(pill)
        pill_layout.setContentsMargins(12, 5, 12, 5)
        pill_layout.setSpacing(GAP_SM)

        # Ein einziges Label: der Marker steckt im Text, dadurch sitzt er
        # immer auf der ersten Zeile – unabhaengig davon, wie hoch der Text
        # durch den Umbruch wird.
        label = QLabel(pill)
        # Objektname "systemText" ist der Marker, ueber den spaetere
        # Systemzeilen das Label zum Zusammenfassen wiederfinden.
        label.setObjectName("systemText")
        label.setProperty("isError", error)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setText(SYSTEM_MARKER)
        pill_layout.addWidget(label, 1)

        box = QHBoxLayout(row)
        box.setContentsMargins(0, 0, 0, 0)
        box.addStretch(1)
        box.addWidget(pill, 0)
        box.addStretch(1)
        return row

    def add_tool_line(self, name: str, ok: bool, detail: str) -> None:
        """Wird standardmaessig nicht mehr im Chat angezeigt (Hintergrund)."""
        return

    # ------------------------------------------------------------------
    # Token-Streaming: eine Blase, die waehrend der Generierung waechst.
    # ------------------------------------------------------------------
    def begin_stream_bubble(self):
        """Erzeugt eine leere Jarvis-Blase fuer Token-Streaming.

        Rueckgabe ist ein Handle (das Text-Label), das an
        ``update_stream_bubble``/``finish_stream_bubble``/``drop_stream_bubble``
        weitergereicht wird.
        """
        return self._add_bubble(
            html="", kind="jarvis", avatar_char=icons.glyph("activity"),
            avatar_object="avatarJarvis", text_object="bubbleTextJarvis",
            align_right=False, header="JARVIS", raw_text="",
        )

    def update_stream_bubble(self, label, text: str) -> None:
        """Aktualisiert den Text einer Streaming-Blase (ersetzt den Inhalt)."""
        if label is None:
            return
        html = escape(text or "").replace("\n", "<br>")
        try:
            label.setText(html)
            label.setMinimumWidth(self._ideal_text_width(text or ""))
            bubble = label.parentWidget()
            if bubble is not None:
                bubble.setProperty("rawText", text or "")
        except RuntimeError:
            return
        self._schedule_scroll()

    def finish_stream_bubble(self, label, text: str) -> None:
        """Schliesst das Streaming ab und protokolliert die finale Antwort."""
        self.update_stream_bubble(label, text)
        self._log_history("JARVIS", text)

    def drop_stream_bubble(self, label) -> None:
        """Entfernt eine Streaming-Blase wieder (z.B. wenn sich der gestreamte
        Text als Tool-Aufruf statt als Antwort herausstellt)."""
        try:
            bubble = label.parentWidget()
            row = bubble.parentWidget() if bubble is not None else None
            if row is not None:
                self._layout.removeWidget(row)
                row.setParent(None)
                row.deleteLater()
        except RuntimeError:
            pass

    def clear_chat(self) -> None:
        for anim in self._anims:
            try:
                anim.stop()
            except RuntimeError:
                pass
        self._anims.clear()
        while self._layout.count():
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._last_system_row = None

    def _trim_rows(self) -> None:
        while self._layout.count() > MAX_CHAT_ROWS:
            item = self._layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    # ------------------------------------------------------------------
    def _max_bubble_width(self) -> int:
        """Bubbles duerfen nie breiter als ein Anteil der Chatbreite werden."""
        avail = max(MIN_BUBBLE_WIDTH, self._container.width())
        return int(avail * MAX_BUBBLE_RATIO)

    def _retune_bubbles(self) -> None:
        """Haelt bestehende Bubbles beim Fenstergroessenwechsel im Rahmen.

        Auch die Mindestbreite wird neu gemessen, sonst bleiben Blasen nach
        einer Verbreiterung des Fensters zu schmal.
        """
        width = self._max_bubble_width()
        for bubble in self._container.findChildren(HudFrame):
            if bubble.objectName() != "bubble":
                continue
            bubble.setMaximumWidth(width)
            raw = str(bubble.property("rawText") or "")
            for label in bubble.findChildren(QLabel):
                if label.property("bubbleBody"):
                    label.setMinimumWidth(self._ideal_text_width(raw))
                    break

    # Innenabstand links/rechts der Blase: muss zu inner.setContentsMargins
    # passen, sonst rechnet die Messung zu breit.
    BUBBLE_PADDING = 30   # Summe aus linkem und rechtem Innenabstand
    BUBBLE_TEXT_PT = 11

    def _ideal_text_width(self, text: str) -> int:
        """Breite, die der Text wirklich braucht (begrenzt auf die Blase).

        Ziel: kurze Nachrichten bekommen eine schmale Blase, lange
        umbrechen sauber an der Maximalbreite. Qt kann das bei
        wordWrap-Labels nicht selbst, deshalb messen wir mit den
        Font-Metriken des Bubble-Styles (11pt).
        """
        from PySide6.QtGui import QFont, QFontMetrics

        available = self._max_bubble_width() - self.BUBBLE_PADDING
        plain = (text or "").replace("\n", " ")
        if not plain:
            return 0
        font = QFont(QApplication.font())
        font.setPointSize(self.BUBBLE_TEXT_PT)
        metrics = QFontMetrics(font)
        # Hoechstens die laengste sinnvolle Zeile nutzen, damit ein einzelnes
        # sehr langes Wort die Blase nicht aufblaeht.
        return min(metrics.horizontalAdvance(plain), available)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._retune_bubbles()

    def retune(self) -> None:
        """Blasen neu messen, ohne dass sich die Chatbreite geaendert hat.

        Noetig, wenn der Verlauf im Hintergrund (Schublade zu) aufgebaut
        wurde: Qt meldet dann kein resize, die Blasen bleiben aber auf der
        Breite des alten, breiteren Containers stehen und der Text wird
        abgeschnitten.
        """
        self._retune_bubbles()

    def _add_bubble(self, html: str, kind: str, avatar_char: str, avatar_object: str,
                    text_object: str, align_right: bool,
                    header: str, raw_text: str = ""):
        # Ohne eigenes Stylesheet am Container: sonst gibt Qt es an die
        # Kinder weiter und das QSS der Blase (Glas, Ecken) verliert Wirkung.
        row = QWidget()
        box = QHBoxLayout(row)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(GAP_SM)

        avatar = QLabel(avatar_char)
        avatar.setObjectName(avatar_object)
        avatar.setFont(icons.font(17))
        avatar.setFixedSize(34, 34)
        avatar.setAlignment(Qt.AlignCenter)
        avatar.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

        if kind == "user":
            # Nutzer: warmes Amber-Panel, heller Text = klarer Kontrast.
            frame = HudFrame(accent=C_AMBER_HOT, frame_alpha=70,
                             corner_alpha=200, fill="#3a2008", radius=RADIUS_MD)
        else:
            # Jarvis: zurueckhaltendes Glas, Text traegt die Aufmerksamkeit.
            frame = HudFrame(accent=C_AMBER, frame_alpha=80,
                             corner_alpha=180, fill="#120c07", radius=RADIUS_MD)
        bubble = frame
        bubble.setObjectName("bubble")
        bubble.setMinimumWidth(MIN_BUBBLE_WIDTH)
        bubble.setMaximumWidth(self._max_bubble_width())
        bubble.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        # Rohtext merken: _retune_bubbles braucht ihn zum Neumessen.
        bubble.setProperty("rawText", raw_text or "")

        # Innenabstand: schmal an der Anzeigekante, breit zum Text hin.
        # Nutzer und Jarvis spiegeln sich dadurch an der Aussenkante.
        inner = QVBoxLayout(bubble)
        inner.setSpacing(6)
        if align_right:
            inner.setContentsMargins(16, 11, 12, 12)
        else:
            inner.setContentsMargins(12, 11, 16, 12)

        # Kopfzeile: Name und Uhrzeit. Beim Nutzer gespiegelt, damit die
        # Blase an der Aussenkante ausgerichtet bleibt.
        meta = QHBoxLayout()
        meta.setContentsMargins(0, 0, 0, 0)
        meta.setSpacing(GAP_SM)
        name_label = QLabel(header)
        name_label.setObjectName("bubbleName")
        time_label = QLabel(datetime.now().strftime("%H:%M"))
        time_label.setObjectName("bubbleTime")
        if align_right:
            meta.addStretch(1)
            meta.addWidget(time_label)
            meta.addWidget(name_label)
        else:
            meta.addWidget(name_label)
            meta.addWidget(time_label)
            meta.addStretch(1)
        inner.addLayout(meta)

        label = QLabel(html)
        # Objektname "bubbleTextUser"/"bubbleTextJarvis" steuert die Optik;
        # "bubbleBody" ist der Marker, ueber den _retune_bubbles das Label
        # beim Fenstergroessenwechsel wiederfindet.
        label.setObjectName(text_object)
        label.setProperty("bubbleBody", True)
        label.setTextFormat(Qt.RichText)
        label.setWordWrap(True)
        label.setOpenExternalLinks(False)
        # Qt liefert fuer wordWrap-Labels keine brauchbare Breite: ohne
        # Mindestbreite schrumpft die Blase auf eine einzige Zeile. Deshalb
        # den Text selbst messen und die Blase daran binden.
        label.setMinimumWidth(self._ideal_text_width(raw_text or html))
        # Text markier- und kopierbar machen (Strg+C / Kontextmenue).
        label.setTextInteractionFlags(
            Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        inner.addWidget(label)

        if not align_right and raw_text:
            # Kopieren-Button unter Jarvis' Antwort.
            copy_row = QHBoxLayout()
            copy_row.setContentsMargins(0, 0, 0, 0)
            copy_row.addStretch(1)
            btn = QPushButton("kopieren")
            btn.setObjectName("copyButton")
            icons.apply(btn, "copy", 12)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setFixedHeight(21)

            def _copy_to_clipboard(checked=False, _btn=btn, _raw=raw_text):
                QApplication.clipboard().setText(_raw)
                _btn.setText("\u2713 kopiert")
                QTimer.singleShot(1600, lambda: _reset_copy_btn(_btn))

            btn.clicked.connect(_copy_to_clipboard)
            copy_row.addWidget(btn)
            inner.addLayout(copy_row)

        if align_right:
            # Nutzer: rechtsbuendig, Avatar aussen rechts.
            box.addStretch(1)
            box.addWidget(bubble, 0, Qt.AlignTop)
            box.addWidget(avatar, 0, Qt.AlignTop)
        else:
            # Jarvis: linksbuendig, Avatar aussen links – gleiche Ankerkante
            # fuer beide Rollen, das haelt den Verlauf ruhig.
            box.addWidget(avatar, 0, Qt.AlignTop)
            box.addWidget(bubble, 0, Qt.AlignTop)
            box.addStretch(1)

        self._layout.addWidget(row)
        # Eine Sprechblase trennt Systemzeilen: die naechste Meldung
        # bekommt wieder eine eigene Kapsel.
        self._last_system_row = None
        self._trim_rows()
        self._schedule_scroll()
        self._animate_in(row)
        return label

    def _schedule_scroll(self) -> None:
        """Haelt den Verlauf am Ende, waehrend die neue Zeile aufwaechst.

        Die Zeile waechst erst ueber maximumHeight auf; ein einzelner
        Scroll wuerde zu frueh greifen. Deshalb in kurzen Abstaenden
        nachziehen, bis das Wachstum durch ist. Das Verhalten entspricht
        Chat-Programmen: folgen, solange man selbst nicht nach oben scrollt.
        """
        self._follow_ticks = 8
        self._tick_follow()

    def _tick_follow(self) -> None:
        if self._follow_ticks <= 0:
            return
        self._scroll_to_bottom()
        self._follow_ticks -= 1
        QTimer.singleShot(50, self._tick_follow)

    # ------------------------------------------------------------------
    def _prune_anims(self) -> None:
        self._anims = [anim for anim in self._anims
                       if anim.state() == QAbstractAnimation.Running]

    def _animate_in(self, widget: QWidget) -> None:
        """Sanftes Ein- und Aufblenden der Bubble.

        Wichtig: Die Bewegung laeuft ueber ``maximumHeight``, nicht ueber
        ``move()``/``pos``. Eine Positions-Animation arbeitet gegen das
        Layout und laesst Bubbles ueberlappen; die Hoehen-Animation greift
        dagegen in die Groessen-Vorschlaege ein, die das Layout auswertet.
        """
        self._prune_anims()
        effect = QGraphicsOpacityEffect(widget)
        effect.setOpacity(0.0)
        widget.setGraphicsEffect(effect)

        op_anim = QPropertyAnimation(effect, QByteArray(b"opacity"), self)
        op_anim.setDuration(280)
        op_anim.setStartValue(0.0)
        op_anim.setEndValue(1.0)
        op_anim.setEasingCurve(QEasingCurve.OutCubic)

        def _fade_done() -> None:
            try:
                widget.setGraphicsEffect(None)
            except RuntimeError:
                pass
            try:
                self._anims.remove(op_anim)
            except ValueError:
                pass

        op_anim.finished.connect(_fade_done)
        # Referenz halten: Ohne Refs loescht der GC die Animation evtl.
        # vor dem Ende -> Opacity bleibt 0 -> Bubble fuer immer unsichtbar.
        self._anims.append(op_anim)
        op_anim.start()

        # Aufblenden ueber maximumHeight (siehe Docstring).
        try:
            full = widget.sizeHint().height()
        except RuntimeError:
            return
        if full <= 0:
            return
        widget.setMaximumHeight(0)

        def _grow(value) -> None:
            try:
                widget.setMaximumHeight(int(value))
            except RuntimeError:
                pass

        grow = QPropertyAnimation(_HeightProxy(self), b"value", self)
        grow.setDuration(240)
        grow.setStartValue(0)
        grow.setEndValue(full)
        grow.setEasingCurve(QEasingCurve.OutCubic)
        grow.valueChanged.connect(_grow)

        def _grow_done() -> None:
            try:
                widget.setMaximumHeight(SIZE_MAX)
            except RuntimeError:
                pass
            try:
                self._anims.remove(grow)
            except ValueError:
                pass

        grow.finished.connect(_grow_done)
        self._anims.append(grow)
        grow.start()

    def _scroll_to_bottom(self) -> None:
        bar = self._scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
