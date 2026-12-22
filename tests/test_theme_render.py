"""Optischer Smoke-Test: startet die GUI offscreen und macht Screenshots.

Kein LM Studio, kein Mikrofon, kein Netz noetig - die Oberflaeche wird nur
aufgebaut und gerendert. Dient dazu, Layout- und Theme-Aenderungen zu
pruefen, ohne die echte App starten zu muessen.

Aufruf:
    python -m tests.test_theme_render
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Tests bauen echte MainWindows - die duerfen die echte config.json nicht
# ueberschreiben (Settings.save respektiert diese Variable).
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
# Offscreen laeuft ohne Font-Config; ohne diesen Hinweis kommen alle
# Buchstaben als leere Kaesten heraus.
if os.name == "nt" and os.path.isdir(r"C:\Windows\Fonts"):
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea  # noqa: E402

from jarvis.gui.theme import DARK_STYLESHEET  # noqa: E402
from jarvis.utils.logger import log  # noqa: E402

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_shots")


def _build() -> QApplication:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(DARK_STYLESHEET)
    return app


def _settle(app: QApplication, ms: int = 700) -> None:
    """Laesst Animationen und Layout fertig werden, bevor gegriffen wird."""
    from PySide6.QtCore import QEventLoop

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    app.processEvents()


def _shot(widget, name: str) -> str:
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, f"{name}.png")
    widget.grab().save(path)
    return path


def main() -> int:
    app = _build()

    from jarvis.config.settings import Settings
    from jarvis.gui.main_window import MainWindow

    # MainWindow laedt die Einstellungen selbst. Damit der Test nicht
    # ungefragt mitlauscht, schalten wir das nur fuer die Laufzeit ab -
    # die Datei auf der Platte bleibt unberuehrt.
    _real_load = Settings.load

    def _load_without_listening():
        loaded = _real_load()
        loaded.auto_listen_on_start = False
        return loaded

    Settings.load = staticmethod(_load_without_listening)
    try:
        window = MainWindow()
    finally:
        Settings.load = _real_load
    window.resize(1180, 820)
    window.show()
    _settle(app)

    # Inhalt einruecken, damit die Panels nicht leer wirken.
    window.chat.add_jarvis_message(
        "Guten Abend. Ich bin bereit \u2013 sag mir einfach, was ich tun soll.")
    window.chat.add_user_message("\u00d6ffne Chrome und spiele etwas von Linkin Park.")
    window.chat.add_jarvis_message(
        "Chrome ist bereits ge\u00f6ffnet. Ich starte \u201eSpitals\u201c in Spotify.")
    window.chat.add_system_message("Werte aus dem Chat-Verlauf geladen.")
    window.chat.add_system_message("LM Studio wurde nicht gefunden.", error=True)
    _settle(app)

    shots = []
    shots.append(_shot(window, "01_main"))

    # Ruhemodus
    window.zen_btn.setChecked(True)
    window._toggle_zen()
    _settle(app)
    shots.append(_shot(window, "02_zen"))
    window.zen_btn.setChecked(False)
    window._toggle_zen()
    _settle(app)

    # Denkprozess offen
    window.thought_toggle.setChecked(True)
    window._on_thought_toggled(True)
    window._on_thought_ready(
        "1. Absicht erkennen: Nutzer will Musik.\n"
        "2. Tool waehlen: play_music.\n"
        "3. Spotify-Token pruefen, sonst YouTube-Autoplay.")
    _settle(app)
    shots.append(_shot(window, "03_thought"))
    window.thought_toggle.setChecked(False)
    window._on_thought_toggled(False)
    _settle(app)

    # Daten-Spalte weg
    window.data_toggle.setChecked(False)
    window._toggle_data()
    _settle(app)
    shots.append(_shot(window, "04_no_data"))
    window.data_toggle.setChecked(True)
    window._toggle_data()

    # Einstellungen
    from jarvis.gui.settings_dialog import SettingsDialog

    dialog = SettingsDialog(window.settings, window)
    dialog.resize(880, 740)
    dialog.show()
    _settle(app)
    shots.append(_shot(dialog, "05_settings"))

    # Durch die restlichen Gruppen scrollen: so sieht man, ob STT, TTS
    # und Allgemein ebenfalls passen.
    bar = dialog.findChild(QScrollArea).verticalScrollBar()
    for index, name in enumerate(
            ("06_settings_mid", "07_settings_bottom"), start=1):
        bar.setValue(int(bar.maximum() * index / 2))
        _settle(app, 350)
        shots.append(_shot(dialog, name))
    dialog.close()

    # Tray-/Sonderroutinen nicht ausfuehren: der Test endet hier.
    for path in shots:
        print("SHOT", path)
    log.info("Theme-Smoke-Test fertig (%d Screenshots)", len(shots))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


