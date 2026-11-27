"""Regression: Ein Fehler im Schnellpfad darf Jarvis nicht taub machen.

Im Log vom 23.10. stand:

    Preset 'ruhe': 2 Schritte
    [CRITICAL] Unbehandelter Fehler in einem Thread
    TypeError: chat_system(QString,bool) needs 2 argument(s), 1 given!

Der Worker-Thread starb, ``_fastpath_busy`` blieb True - danach nahm Jarvis
keine Eingabe mehr an ("Jarvis verarbeitet noch eine Anfrage") und antwortete
nicht mehr. Dieser Test fuehrt denselben Pfad mit einem echten MainWindow
(offscreen) aus und prueft, dass Meldung + Freigabe ankommen.

    venv\\Scripts\\python.exe tests\\test_fastpath_recovery.py
"""
from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Tests bauen echte MainWindows - die duerfen die echte config.json nicht
# ueberschreiben (Settings.save respektiert diese Variable).
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.config.settings import Settings
from jarvis.tools import presets as preset_store


class _FakeRegistry:
    """Registry, die jeden Aufruf mit einem Fehler quittiert."""

    def get(self, name):
        return object()          # Tool "existiert"

    def execute(self, name, args):
        raise RuntimeError("kaputt")


def _build_window():
    from jarvis.gui.main_window import MainWindow

    real_load = Settings.load

    def _load():
        loaded = real_load()
        loaded.auto_listen_on_start = False
        loaded.tts_enabled = False
        loaded.wake_word_enabled = False
        return loaded

    Settings.load = staticmethod(_load)
    try:
        window = MainWindow()
    finally:
        Settings.load = real_load
    window.tts.speak = lambda *a, **k: True
    return window


def _wait_for(window, app, seconds=6.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if not window._fastpath_busy:
            return True
        time.sleep(0.05)
    return False


def main() -> int:
    window = _build_window()
    try:
        msgs = []
        window.chat_system.connect(lambda text, err: msgs.append((text, err)))

        # ---- Fall 1: unbekanntes Tool im Preset (genau der Log-Fall) ------
        gespeichert = (preset_store.get_steps, preset_store.preset_names)
        preset_store.get_steps = lambda name: [{"tool": "", "args": {}}]
        preset_store.preset_names = lambda: ["test"]
        try:
            window._fastpath_busy = True
            window._run_preset_fastpath("test")
            freigegeben = _wait_for(window, app)
            assert freigegeben, "Preset-Worker hat den Fastpath nicht freigegeben"
            assert msgs, "keine Meldung im Chat"
            assert msgs[0][1] is False, f"erwartet error=False, war {msgs[0][1]!r}"
            assert "uebersprungen" in msgs[0][0], msgs[0][0]
        finally:
            preset_store.get_steps, preset_store.preset_names = gespeichert

        # ---- Fall 2: Tool wirft eine Ausnahme ----------------------------
        msgs.clear()
        window.registry = _FakeRegistry()
        preset_store.get_steps = lambda name: [{"tool": "egal", "args": {}}]
        preset_store.preset_names = lambda: ["test"]
        try:
            window._fastpath_busy = True
            window._run_preset_fastpath("test")
            freigegeben = _wait_for(window, app)
            assert freigegeben, "nach Tool-Fehler bleibt Jarvis blockiert"
            assert msgs and msgs[0][1] is False, msgs
            assert "Fehler" in msgs[0][0], msgs[0][0]
        finally:
            preset_store.get_steps, preset_store.preset_names = gespeichert
    finally:
        try:
            window.voice.stop_listening()
        except Exception:
            pass
        # hide() statt close(): closeEvent ruft _quit_app() mit os._exit(0)
        # und wuerde den Test still beenden.
        window.hide()
        app.processEvents()

    print("OK: Schnellpfad gibt Jarvis nach Fehlern wieder frei")
    return 0


if __name__ == "__main__":
    # Qt-/Guardian-Threads sauber abschneiden, sonst endet der Prozess beim
    # Herunterfahren mit einem kryptischen Code (127).
    ergebnis = main()
    sys.stdout.flush()
    os._exit(ergebnis)
