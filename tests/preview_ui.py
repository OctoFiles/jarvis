"""Startet die Oberflaeche im Vorschaumodus.

Prueft die Darstellung, ohne Modell-Dienst, Mikrofon oder Netz zu
brauchen. Nuetzlich nach Layout-Aenderungen: das Fenster erscheint, die
Panels zeigen Testwerte, und beim Schliessen wird sauber beendet.

    venv\Scripts\python.exe -m tests.preview_ui
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from jarvis.gui.theme import DARK_STYLESHEET  # noqa: E402


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(DARK_STYLESHEET)

    from jarvis.config.settings import Settings
    from jarvis.gui.main_window import MainWindow

    # Kein Zuhoeren im Vorschau-Modus: der Test soll nichts aufnehmen.
    _real_load = Settings.load

    def _quiet_load():
        loaded = _real_load()
        loaded.auto_listen_on_start = False
        return loaded

    Settings.load = staticmethod(_quiet_load)
    try:
        window = MainWindow()
    finally:
        Settings.load = _real_load
    window.settings.auto_listen_on_start = False

    window.resize(1180, 820)
    window.show()

    window.chat.add_jarvis_message(
        "Vorschaumodus. Fenster, Chat und Panels werden dargestellt \u2013 "
        "Sprache und Modell antworten nicht.")
    window.chat.add_user_message("Oeffne Chrome und spiele Musik von Linkin Park.")
    window.chat.add_jarvis_message(
        "So wuerde eine Antwort aussehen. Die Blasen passen sich ihrer "
        "Textmenge an und bleiben auch bei langen Antworten im Rahmen.")
    window.chat.add_system_message("Einstellungen aus %APPDATA%\\Jarvis geladen.")

    print("Vorschau laeuft - Fenster schliessen zum Beenden.")
    # Offscreen gibt es kein Fenster zum Schliessen: zeitlich beenden.
    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        QTimer.singleShot(2500, app.quit)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
