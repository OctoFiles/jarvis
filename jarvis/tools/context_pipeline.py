"""Smart Clipboard & Screen Context Pipeline.

Liest Clipboard oder aktives Fenster und schlaegt proaktiv passende
Aktionen vor (Bugfix, YouTube-Zusammenfassung, Textzusammenfassung).
"""
from __future__ import annotations

import re
import threading
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from PySide6.QtCore import QObject, QThread, Signal
from PySide6.QtWidgets import QApplication

from jarvis.utils import platform_compat
from jarvis.utils.logger import log

_URL_RE = re.compile(r"https?://[^\s]+")
_ERROR_RE = re.compile(r"(traceback|error|exception|failed|cannot|undefined|null reference)", re.I)

_KNOWN_TOOLS = frozenset({
    "open_url",
    "wiki_summary",
    "research",
    "web_search",
    "read_file",
    "bild_analysieren",
    "read_screen",
    "look_at_screen",
    "copy_text",
})

_GUI_TIMEOUT = 3.0


class _Call:
    __slots__ = ("fn", "event", "result")

    def __init__(self, fn: Callable[[], Any]) -> None:
        self.fn = fn
        self.event = threading.Event()
        self.result: Any = None


class _GuiRunner(QObject):
    _dispatch = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self._dispatch.connect(self._execute)

    def _execute(self, call: Any) -> None:
        try:
            call.result = call.fn()
        except Exception:
            log.exception("context_pipeline: Aufruf im GUI-Thread fehlgeschlagen")
            call.result = None
        finally:
            call.event.set()


_runner: Optional[_GuiRunner] = None
_runner_lock = threading.Lock()


def _gui_runner(app: QApplication) -> _GuiRunner:
    global _runner
    with _runner_lock:
        if _runner is None:
            runner = _GuiRunner()
            try:
                runner.moveToThread(app.thread())
            except Exception:
                log.exception("context_pipeline: GUI-Runner nicht verschiebbar")
            _runner = runner
        return _runner


def _run_in_gui(fn: Callable[[], Any], timeout: float = _GUI_TIMEOUT) -> Any:
    app = QApplication.instance()
    if app is None:
        return None
    if QThread.currentThread() is app.thread():
        return fn()
    call = _Call(fn)
    try:
        _gui_runner(app)._dispatch.emit(call)
    except RuntimeError:
        log.exception("context_pipeline: GUI-Dispatch fehlgeschlagen")
        return None
    if not call.event.wait(timeout):
        log.warning("context_pipeline: GUI-Aufruf hat %0.1f s ueberschritten", timeout)
        return None
    return call.result


def _clipboard_text() -> str:
    app = QApplication.instance()

    def read() -> str:
        return QApplication.clipboard().text() or ""

    if app is None:
        return ""
    # Clipboard nur im GUI-Thread sicher auslesbar
    result = _run_in_gui(read)
    return result or ""


def _active_window_text() -> str:
    if not platform_compat.IS_WINDOWS:
        # uiautomation ist Windows-only. Unter Linux wenigstens den Fenstertitel
        # liefern, statt immer "Kontext ist leer" zurueckzugeben.
        try:
            from jarvis.tools import screen_tools
            ok, title = screen_tools.active_window_title()
            if ok and title and title != "(unbekanntes Fenster)":
                return title
        except Exception:
            log.debug("context_pipeline: Fenstertitel nicht lesbar", exc_info=True)
        return ""
    try:
        import uiautomation as auto  # optional: pip install uiautomation
        ctrl = auto.GetForegroundControl()
    except ImportError:
        log.debug("context_pipeline: uiautomation nicht installiert")
        return ""
    except Exception:
        log.exception("context_pipeline: aktives Fenster nicht lesbar")
        return ""
    if ctrl is None:
        return ""
    parts = []
    try:
        name = ctrl.Name
        if name:
            parts.append(str(name))
    except Exception:
        log.exception("context_pipeline: Fenstertitel nicht lesbar")
    try:
        pattern = ctrl.GetValuePattern()
        value = getattr(pattern, "Value", None)
        if value is not None:
            parts.append(str(value))
    except Exception:
        log.exception("context_pipeline: Fensterinhalt nicht lesbar")
    return "\n".join(p for p in parts if p)


def _safe_tool(name: str) -> str:
    return name if name in _KNOWN_TOOLS else "research"


def analyze_context(source: str = "active_window") -> tuple:
    """Analysiert Kontext und liefert (bool, strukturierter_Text).

    source: 'active_window' | 'clipboard'
    """
    text = _active_window_text() if source == "active_window" else _clipboard_text()
    text = (text or "").strip()
    if not text:
        return (True, "Kontext ist leer.")

    suggestions = []
    ctype = "short_text"
    url_match = _URL_RE.search(text)
    if url_match:
        # Satzzeichen hinter der URL abschneiden ("...siehe https://x.de.").
        url = url_match.group(0).rstrip(".,;:!?)]}>\"'")
        if "youtube" in urlparse(url).netloc:
            suggestions.append({"tool": _safe_tool("research"),
                                "hinweis": "YouTube-Video zusammenfassen", "notiz": url})
        else:
            suggestions.append({"tool": _safe_tool("open_url"), "hinweis": "URL oeffnen", "notiz": url})
        ctype = "url"
    elif _ERROR_RE.search(text) and ("    " in text or "\n" in text):
        suggestions.append({"tool": _safe_tool("research"),
                            "hinweis": "Fehlermeldung recherchieren / Bugfix vorschlagen",
                            "notiz": "Fehlermeldung erkannt"})
        ctype = "code_error"
    elif len(text) > 40:
        suggestions.append({"tool": _safe_tool("wiki_summary"), "hinweis": "Text zusammenfassen / erklaeren"})
        ctype = "text"

    lines = [f"Typ: {ctype}", f"Inhalt (Auszug): {text[:200]}"]
    for s in suggestions:
        lines.append(f"Aktion: {s['tool']} -> {s['hinweis']}")
    return (True, "\n".join(lines))
