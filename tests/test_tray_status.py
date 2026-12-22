"""Tests fuer den animierten Tray-Punkt und das Aufploppen bei "Hey Jarvis".

Geprueft wird:
* der Punkt selbst (Zustaende, Pegel, Animation an/aus, Tooltip),
* dass der Zustand aus dem Hauptfenster ankommt,
* dass das Mini-Widget beim Wake Word automatisch unten an der Taskleiste
  erscheint und nach der Wartezeit wieder verschwindet.

    venv\\Scripts\\python.exe tests\\test_tray_status.py
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Tests bauen echte MainWindows - die duerfen die echte config.json nicht
# ueberschreiben (Settings.save respektiert diese Variable).
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEventLoop, QTimer, Qt
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.config.settings import Settings
from jarvis.gui.tray_status import TrayIndicator


class _FakeTray:
    def __init__(self) -> None:
        self.icon = None
        self.tooltip = ""

    def setIcon(self, icon) -> None:      # noqa: N802 (Qt-Namen)
        self.icon = icon

    def setToolTip(self, text: str) -> None:  # noqa: N802
        self.tooltip = text


def _alpha_at(indicator: TrayIndicator, x: int, y: int) -> int:
    image = indicator._last_icon.pixmap(64, 64).toImage()
    return image.pixelColor(x, y).alpha()


def test_indicator() -> None:
    tray = _FakeTray()
    indicator = TrayIndicator(tray)

    # Ruhe: Icon gesetzt, keine Animation, halbtransparenter Punkt.
    assert indicator.state == "idle"
    assert not indicator.is_animating()
    assert tray.icon is not None
    assert "bereit" in tray.tooltip, tray.tooltip
    assert _alpha_at(indicator, 32, 32) == 255          # Kern sichtbar
    assert _alpha_at(indicator, 32, 58) < 150           # Rand transparent

    # Zuhoeren: Animation laeuft, Tooltip wechselt.
    indicator.set_state("listening")
    assert indicator.is_animating()
    assert tray.tooltip == "Jarvis \u2013 h\u00f6rt zu"

    # Pegel vergroessert den Punkt: 14 px vom Zentrum ist bei lautem
    # Signal im Kern, bei Stille nur im Schein.
    indicator.set_level(0.0)
    indicator._tick()          # Pegel wird im naechsten Tick gezeichnet
    leise = _alpha_at(indicator, 46, 32)
    indicator.set_level(1.0)
    indicator._tick()
    laut = _alpha_at(indicator, 46, 32)
    assert laut > leise, (leise, laut)
    assert laut == 255

    # Zwei Ticks ergeben ein anderes Bild (Pulsieren).
    vorher = indicator._pixmap().toImage()
    indicator._tick()
    nachher = indicator._pixmap().toImage()
    assert vorher != nachher, "Punkt pulsiert nicht"

    # Denken und Sprechen animieren ebenfalls, danach stoppt Ruhe den Timer.
    for state, wort in (("thinking", "denkt nach"), ("speaking", "spricht")):
        indicator.set_state(state)
        assert indicator.is_animating(), state
        assert wort in tray.tooltip, tray.tooltip
    indicator.set_state("idle")
    assert not indicator.is_animating()
    assert "bereit" in tray.tooltip

    # Unbekannter Zustand faellt auf Ruhe zurueck.
    indicator.set_state("quatsch")
    assert indicator.state == "idle"


def _settle(ms: int = 350) -> None:
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()
    app.processEvents()


def _build_window():
    from jarvis.gui.main_window import MainWindow

    real_load = Settings.load

    def _load():
        loaded = real_load()
        loaded.auto_listen_on_start = False
        loaded.tts_enabled = False
        loaded.wake_word_enabled = False
        loaded.resource_watch_enabled = False
        loaded.widget_mode = True
        return loaded

    Settings.load = staticmethod(_load)
    try:
        window = MainWindow()
    finally:
        Settings.load = real_load
    window.tts.speak = lambda *a, **k: True
    window.sound_player.play_file = lambda path: True
    return window


def test_window_wiring() -> None:
    window = _build_window()
    try:
        assert getattr(window, "tray", None) is not None, "kein Tray erzeugt"
        assert window.tray_indicator is not None

        # Zustand aus dem Orb landet im Tray-Punkt.
        window._orb_flags["listening"] = True
        window._update_orb_state()
        assert window.tray_indicator.state == "listening"
        window._orb_flags["listening"] = False
        window._orb_flags["thinking"] = True
        window._update_orb_state()
        assert window.tray_indicator.state == "thinking"
        window._orb_flags["thinking"] = False
        window._update_orb_state()
        assert window.tray_indicator.state == "idle"

        # Mikrofonpegel kommt an (waehrend des Zuhoerens).
        window.tray_indicator.set_state("listening")
        window._on_level(0.5)
        assert window.tray_indicator._level == 0.5

        # ---- Wake Word bei verstecktem Fenster: Widget ploppt auf -----
        hud = window._ensure_quick_hud()
        hud.setAttribute(Qt.WA_TranslucentBackground, False)
        window.hide()
        app.processEvents()
        assert not window.isVisible()

        window._on_wake_detected()
        _settle(200)
        assert hud.isVisible(), "Widget ist beim Wake Word nicht aufgeploppt"
        assert "Ja?" in hud.status.text(), hud.status.text()
        assert window._hud_autohide_timer.isActive(), "Auto-Ausblenden fehlt"

        # Unten rechts, also dort, wo Tray-Punkt und Taskleiste sind.
        area = window.screen().availableGeometry()
        assert hud.geometry().right() >= area.right() - 40, (hud.geometry(), area)
        assert hud.geometry().bottom() >= area.bottom() - 40, (hud.geometry(), area)
        assert hud.windowOpacity() > 0.0, "Widget blieb unsichtbar (Opacity 0)"

        # Nach der Wartezeit verschwindet es wieder.
        window._hide_auto_hud()
        assert not hud.isVisible()

        # Manuell geoeffnet bleibt es offen (kein Auto-Ausblenden).
        window._toggle_quick_hud()
        assert hud.isVisible()
        assert window._hud_auto is False
        assert not window._hud_autohide_timer.isActive()
        window._toggle_quick_hud()
        assert not hud.isVisible()

        # Sichtbares Hauptfenster: kein zusaetzliches Aufploppen.
        window.show()
        app.processEvents()
        window._on_wake_detected()
        app.processEvents()
        assert not hud.isVisible(), "Widget ploppt auch bei offenem Fenster auf"

        # Der Sprachschalter bleibt an, wenn ein Thread unerwartet endet -
        # nur ein bewusstes Ausschalten hakt ihn ab.
        window._voice_wanted = True
        window._reset_listen_buttons()
        assert window.voice_toggle.isChecked(), \
            "Sprachschalter wurde durch Thread-Ende ausgeschaltet"
        assert not window.mic_button.isChecked()
        timer = getattr(window, "_voice_restart_timer", None)
        if timer is not None:
            timer.stop()
        window._voice_wanted = False
        window._reset_listen_buttons()
        assert not window.voice_toggle.isChecked(), \
            "bewusstes Ausschalten wurde nicht uebernommen"

        # Mikrofonknopf nutzt dieselbe Einzelaufnahme (ohne Dauerbetrieb
        # zu stoppen) und bleibt kein Dauerzustand.
        calls = []
        window.voice.request_once = lambda: calls.append(1)
        window.mic_button.setChecked(True)
        app.processEvents()
        assert calls == [1], "Mikrofonknopf startet keine Einzelaufnahme"
        assert not window.mic_button.isChecked()
    finally:
        try:
            window.voice.stop_listening()
        except Exception:
            pass
        try:
            from jarvis.tools.system_guardian import stop_guardian
            stop_guardian()
        except Exception:
            pass
        window.hide()
        app.processEvents()


def main() -> int:
    test_indicator()
    test_window_wiring()
    print("OK: Tray-Punkt reagiert und Widget ploppt bei Wake Word auf")
    return 0


if __name__ == "__main__":
    ergebnis = main()
    sys.stdout.flush()
    raise SystemExit(ergebnis)
