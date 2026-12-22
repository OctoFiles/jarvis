"""Einstiegspunkt der Jarvis-Anwendung."""
from __future__ import annotations

import os
import sys
import threading
import traceback

# Fensterloser Start (pythonw.exe / EXE ohne Konsole): Dort ist
# sys.stdout/sys.stderr None. JEDES print()/stderr.write (auch aus
# Drittbibliotheken) wuerde sonst sofort crashen. Deshalb frueh auf
# devnull umbiegen - VOR allen anderen Imports (Logger bindet stderr).
#
# WICHTIG: Nicht nur auf None pruefen. In einer Konsole-EXE existieren die
# Streams, kodieren aber cp1252. Jarvis schreibt Emojis und Pfeile in die
# Logs; jeder solche Aufruf warf dann UnicodeEncodeError. Und weil logging
# den Fehler nochmal nach stderr meldet - wo er wieder an der Kodierung
# scheitert - entstand eine Endloskaskade, die den PC an die Grenze brachte.
# errors="backslashreplace" verhindert das generell.
try:
    for _name in ("stdout", "stderr"):
        _stream = getattr(sys, _name, None)
        if _stream is None:
            setattr(sys, _name, open(os.devnull, "w"))
        else:
            try:
                _stream.reconfigure(errors="backslashreplace")
            except Exception:
                pass
except Exception:
    pass

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

_HEADLESS = False

from PySide6.QtCore import QLockFile, Qt  # noqa: E402
from PySide6.QtGui import QFont  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from jarvis.gui.theme import DARK_STYLESHEET  # noqa: E402
from jarvis.utils.logger import log  # noqa: E402


def _excepthook(exc_type, exc_value, exc_tb) -> None:
    log.critical("Unbehandelter Fehler", exc_info=(exc_type, exc_value, exc_tb))
    try:
        if _HEADLESS:
            return
        box = QMessageBox()
        box.setIcon(QMessageBox.Critical)
        box.setWindowTitle("Jarvis \u2013 Unerwarteter Fehler")
        box.setText("Es ist ein unerwarteter Fehler aufgetreten. Jarvis l\u00e4uft weiter.")
        detail = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        box.setDetailedText(detail[-4000:])
        box.exec()
    except Exception:
        pass


def _thread_excepthook(args) -> None:
    log.critical(
        "Unbehandelter Fehler in einem Thread",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


sys.excepthook = _excepthook
threading.excepthook = _thread_excepthook


def _acquire_instance_lock(app: QApplication, notify: bool = True):
    """Verhindert eine zweite Jarvis-Instanz auf denselben Daten.

    Zwei parallel gestartete Instanzen wuerden Mikrofon, TTS, Web-Bridge und
    Hintergrunddienste doppelt belegen. Tests und bewusst parallele Laeufe
    koennen die Sperre per Umgebungsvariable umgehen; der Satelliten-Modus
    (``--satellite``) laeuft absichtlich neben einer normalen Instanz.

    Rueckgabe: ``(lock, ok)``. ``lock`` muss am Leben bleiben, solange die
    Anwendung laeuft, sonst gibt Qt die Sperre wieder frei.
    """
    if (os.environ.get("JARVIS_NO_CONFIG_WRITE") == "1"
            or os.environ.get("JARVIS_ALLOW_MULTI") == "1"
            or os.environ.get("JARVIS_SATELLITE") == "1"):
        return None, True
    from jarvis.config.settings import data_dir

    lock = QLockFile(os.path.join(data_dir(), "jarvis.lock"))
    if lock.tryLock(100):
        return lock, True
    log.warning("Jarvis laeuft bereits - zweite Instanz beendet.")
    if notify:
        QMessageBox.information(
            None,
            "Jarvis l\u00e4uft bereits",
            "Jarvis ist schon gestartet. Bitte das vorhandene Fenster bzw. "
            "das Symbol im Infobereich verwenden.",
        )
    return None, False


def _preload_native_modules() -> None:
    """C-Erweiterungen frueh im Hauptthread importieren.

    In der EXE importieren mehrere Hintergrund-Threads gleichzeitig native
    Module: edge_tts/aiohttp im TTS-Thread, scipy.stats im Wake-Word-Thread.
    Dieses Rennen endete reproduzierbar in einem Windows-Access-Violation und
    beendete Jarvis mitten in einer Antwort (Log: web_crash.log). Wer die
    Module vor dem Start der Threads laedt, nimmt dem Rennen die Ursache -
    spaetere Importe sind nur noch Cache-Treffer.
    """
    import importlib

    for name in ("aiohttp", "multidict", "edge_tts", "scipy.stats"):
        try:
            importlib.import_module(name)
        except Exception as exc:  # optionale Pakete duerfen fehlen
            log.debug("Vorladen von %s nicht moeglich: %s", name, exc)


def _ui_font_family() -> str:
    """Schrift der Oberflaeche je Plattform (Windows: Segoe UI, Linux: Noto/Cantarell)."""
    from jarvis.utils import platform_compat

    if platform_compat.IS_WINDOWS:
        return "Segoe UI Variable Text"
    if platform_compat.IS_MAC:
        return "SF Pro Text"
    try:
        from PySide6.QtGui import QFontDatabase

        families = set(QFontDatabase.families())
    except Exception:
        families = set()
    for name in ("Noto Sans", "Cantarell", "Inter", "DejaVu Sans",
                 "Liberation Sans", "Ubuntu"):
        if name in families:
            return name
    return "Sans Serif"


def _set_headless_qt_platform() -> bool:
    """Waehlt offscreen fuer die eigene Qt-Instanz, ohne Kinder zu vergiften.

    Rueckgabe: True, wenn wir ``QT_QPA_PLATFORM`` selbst gesetzt haben. Der
    Aufrufer entfernt den Wert nach dem Aufbau der Oberflaeche wieder, damit
    spaeter gestartete GUI-Programme (xdg-open -> Kate, Dolphin, ...) auf dem
    echten Display erscheinen und nicht als unsichtbare Offscreen-Fenster
    enden. Die Guards in ``MainWindow`` sehen den Wert waehrend des Aufbaus.
    """
    if (os.environ.get("QT_QPA_PLATFORM") or "").strip():
        return False
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    return True


def _clear_headless_qt_platform(was_set: bool) -> None:
    """Entfernt den selbst gesetzten Offscreen-Marker wieder aus der Umgebung."""
    if was_set:
        os.environ.pop("QT_QPA_PLATFORM", None)


def main() -> int:
    global _HEADLESS
    # CLI-Clip (z. B. KDE-Tastaturkuerzel): loest den vorhandenen Recorder aus,
    # ohne die App/Instanzsperre zu starten.
    if "--clip" in sys.argv[1:]:
        from jarvis.tools.clip_tool import cli_main

        return cli_main(sys.argv[1:])
    # Die Tauri-Huelle startet nur den Kern; das sichtbare Fenster ist die
    # WebView. Offscreen verhindert ein zweites Qt-Fenster und blendet die
    # transparenten Desktop-Overlays aus (dafuer gibt es bereits Guards).
    # Der Marker wird nach dem Aufbau der Oberflaeche wieder entfernt, damit
    # er nicht an geoeffnete Dateien/Apps (xdg-open) vererbt wird.
    _preload_native_modules()
    _HEADLESS = (
        any(arg == "--headless" for arg in sys.argv[1:])
        or os.environ.get("JARVIS_HEADLESS") == "1"
    )
    _headless_qt_was_set = False
    if _HEADLESS:
        _headless_qt_was_set = _set_headless_qt_platform()
    # Optionaler Startschalter fuer den Satelliten-Server (Laptop-Client).
    if any(arg in ("--satellite", "-s") for arg in sys.argv[1:]):
        os.environ["JARVIS_SATELLITE"] = "1"
    app = QApplication([sys.argv[0]] if _HEADLESS else sys.argv)
    app.setQuitOnLastWindowClosed(not _HEADLESS)
    app.setApplicationName("Jarvis")
    # Fusion als Basis: einheitliches Zeichnen auf allen Windows-Versionen,
    # das Stylesheet uebernimmt danach die gesamte Optik.
    app.setStyle("Fusion")
    # Segoe UI Variable, falls vorhanden (Windows 11), sonst Segoe UI.
    # Linux: Noto Sans/Cantarell/DejaVu (siehe _ui_font_family).
    # 10pt entspricht dem Layout-Raster aus jarvis.gui.theme.
    app.setFont(QFont(_ui_font_family(), 10))
    app.setStyleSheet(DARK_STYLESHEET)

    _instance_lock, _instance_ok = _acquire_instance_lock(app, notify=not _HEADLESS)
    if not _instance_ok:
        return 0

    from jarvis.gui.main_window import MainWindow

    try:
        window = MainWindow()
    finally:
        # Die eigene Qt-Plattform steht fest; der Offscreen-Marker darf nicht
        # an Kindprozesse (Dateien/Apps oeffnen) weitergegeben werden.
        _clear_headless_qt_platform(_headless_qt_was_set)
    if not _HEADLESS:
        window.show()
    else:
        log.info("Jarvis gestartet (headless, Web-Bridge)")
    # Zeiger im Hintergrund aufwaermen (ydotoold + KWin-Skript), damit die
    # erste Fernsteuerungs-Bewegung nicht auf die Geraeteinitialisierung wartet.
    try:
        import threading

        from jarvis.tools import input_control

        threading.Thread(target=input_control.warmup_pointer, daemon=True,
                         name="jarvis-pointer-warmup").start()
    except Exception:
        pass
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
