"""Toast-Benachrichtigungen (Job 6.1 / AP 6.1).

Einheitlicher, wiederverwendbarer Toast-Mechanismus fuer Jarvis.

- Kern ist der QObject-basierte :class:`ToastManager`, der im GUI-Thread
  lebt. Toasts werden AUSSCHLIESSLICH ueber das Signal ``toastRequested``
  eingestellt - damit sind Emissionspfade aus Agent-/Worker-Threads ueber
  Qt-Queued-Connections in den Empfaenger-Thread (GUI-Thread) gemarshallt;
  Qt-Widgets werden nie direkt von aussen angefasst.
- Anzeige: pro Toast ein QWidget (Titel + Text), positioniert relativ zum
  Container (Hauptfenster bzw. Bildschirm, Standard: oben rechts).
- Auto-Close: SingleShot-QTimer pro Toast; Ablauf schliesst die Toast-ID.
- Mehrfachbenachrichtigungen: maximal ``MAX_VISIBLE_TOASTS`` Toasts gleichzeitig;
  bei Ueberlastung wird der aelteste geschlossen.
- Content: Titel/Text werden ueber ``jarvis.tools.safety.clean_text`` begrenzt
  (Steuerzeichen entfernt, Maximalaequenzen). Passwoerter, Tokens und interne
  Fehlerdetails werden nicht ausgegeben.
- Nicht blockierend: Signal-Emission und Qt-Objektoperationen laufen im GUI-Thread
  ohne I/O bzw. Blocking-Aufrufe.
- Teardown: Widgets/Timer werden ueber ``deleteLater`` freigegeben; Toasts und
  Timer werden ueber die Toast-ID verwaltet.
"""
from __future__ import annotations

from typing import List, Optional

from PySide6.QtCore import QObject, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from jarvis.tools.safety import clean_text

TOAST_DURATION_MS = 6000
MAX_VISIBLE_TOASTS = 3
TITLE_MAX_LEN = 120
TEXT_MAX_LEN = 400
POSITION_MARGIN_PX = 16


class ToastManager(QObject):
    """Qt-basierter, wiederverwendbarer Toast (Job 6.1).

    Laeuft im GUI-Thread. Externe Aufrufe (Agent/Worker) erfolgen nur ueber
    ``toastRequested`` - der Slot ``_on_toast_requested`` setzt dann im
    Empfaenger-Thread den Toast ein.
    """

    toastRequested = Signal(str, str)

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._container: Optional[QWidget] = None
        self._toasts: List[dict] = []
        self._next_id: int = 1
        self.toastRequested.connect(self._on_toast_requested)

    # ------------------------------------------------------------------
    # Oeffentliche API
    # ------------------------------------------------------------------
    @property
    def container(self) -> Optional[QWidget]:
        return self._container

    def set_container(self, container: Optional[QWidget]) -> None:
        """Container fuer Positionierung setzen (Hauptfenster bzw. None)."""
        self._container = container

    def show(self, title: str, text: str, app_id: str = "") -> str:
        """Ein Toast einblenden; laeuft im Empfaenger-Thread (GUI-Thread).

        Gibt die Toast-ID zurueck oder ``""``, wenn nichts angezeigt wurde.
        """
        t_title = clean_text(str(title or ""), TITLE_MAX_LEN).strip()
        t_text = clean_text(str(text or ""), TEXT_MAX_LEN).strip()
        if not t_title and not t_text:
            return ""
        if len(self._toasts) >= MAX_VISIBLE_TOASTS and self._toasts:
            # Ueberlastung: aeltesten Toast schliessen, damit keine Flut entsteht.
            self.close(self._toasts[0]["id"])
        toast_id = str(self._next_id)
        self._next_id += 1
        widget, timer = self._build_toast(toast_id, t_title, t_text)
        self._toasts.append({"id": toast_id, "widget": widget, "timer": timer})
        self._position_toast(widget)
        if self._container is not None:
            widget.setParent(self._container)
            widget.show()
        else:
            from PySide6.QtCore import Qt

            widget.setWindowFlags(Qt.Window)
            widget.setParent(None)
            widget.show()
        return toast_id

    def close(self, toast_id: str) -> bool:
        """Toast per ID schliessen (Timer stoppen, Widget freigeben)."""
        for index, entry in enumerate(self._toasts):
            if str(entry.get("id")) == str(toast_id):
                widget = entry.get("widget")
                timer = entry.get("timer")
                if timer is not None:
                    try:
                        timer.stop()
                    except Exception:
                        pass
                if widget is not None:
                    try:
                        widget.hide()
                    except Exception:
                        pass
                    widget.deleteLater()
                del self._toasts[index]
                return True
        return False

    def close_all(self) -> None:
        """Alle aktiven Toasts schliessen (z.B. bei Shutdown)."""
        for entry in list(self._toasts):
            try:
                self.close(str(entry.get("id")))
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Interne Mechanik (GUI-Thread)
    # ------------------------------------------------------------------
    @Slot(str, str)
    def _on_toast_requested(self, title: str, text: str) -> None:
        self.show(title, text)

    @Slot(str)
    def _on_toast_timeout(self, toast_id: str) -> None:
        self.close(toast_id)

    def _build_toast(self, toast_id: str, title: str, text: str):
        from PySide6.QtCore import Qt

        if self._container is not None:
            widget = QWidget(self._container)
        else:
            widget = QWidget()
            widget.setWindowFlags(Qt.Window)
        widget.setObjectName(f"jarvis-toast-{toast_id}")
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(4)
        title_label = QLabel(title)
        title_label.setObjectName("jarvis-toast-title")
        text_label = QLabel(text)
        text_label.setObjectName("jarvis-toast-text")
        text_label.setWordWrap(True)
        layout.addWidget(title_label)
        if text:
            layout.addWidget(text_label)
        widget.setLayout(layout)
        widget.adjustSize()
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(lambda: self._on_toast_timeout(toast_id))
        timer.start(TOAST_DURATION_MS)
        return widget, timer

    def _position_toast(self, widget) -> None:
        """Positioniert den Toast (oben rechts innerhalb des Containers)."""
        try:
            container = self._container
            if container is not None:
                geo = container.geometry()
                x = int(geo.right() - widget.width() - POSITION_MARGIN_PX)
                y = int(geo.top() + POSITION_MARGIN_PX)
            else:
                app = QApplication.instance()
                screen = app.primaryScreen() if app is not None else None
                if screen is None:
                    widget.move(POSITION_MARGIN_PX, POSITION_MARGIN_PX)
                    return
                avail = screen.availableGeometry()
                x = int(avail.right() - widget.width() - POSITION_MARGIN_PX)
                y = int(avail.top() + POSITION_MARGIN_PX)
            widget.move(max(0, x), max(0, y))
        except Exception:
            # Positionierung darf einen Toast nie blockieren oder verwerfen.
            pass
