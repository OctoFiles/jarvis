"""Tests fuer das Taskbar-Mini-Widget und die neuen Einstellungen.

Prueft:
* das Widget selbst (Status, Sprechen-Knopf, Textfeld, Esc),
* die Verdrahtung im Hauptfenster (Toggle, Befehl abschicken, Warnung),
* dass die Einstellungen (widget_mode, Waechter-Grenzen) gespeichert werden,
* dass das X im Widget-Modus nur ins Tray geht.

    venv\\Scripts\\python.exe tests\\test_quick_hud.py
"""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Tests bauen echte MainWindows - die duerfen die echte config.json nicht
# ueberschreiben (Settings.save respektiert diese Variable).
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.config.settings import Settings
from jarvis.gui.quick_hud import QuickHud


def _showable(hud: QuickHud) -> QuickHud:
    """Macht das Widget fuer den offscreen-Test zeigbar.

    Qt stuerzt auf der offscreen-Plattform beim Prozessende ab, sobald ein
    Fenster mit WA_TranslucentBackground sichtbar war (nur dort - unter
    Windows ist die Transparenz genau das, was die runden Ecken erzeugt).
    Fuer den Test schalten wir nur diese eine Eigenschaft ab; Layout,
    Signale und Texte bleiben unveraendert.
    """
    hud.setAttribute(Qt.WA_TranslucentBackground, False)
    return hud


def test_widget_alone() -> None:
    hud = QuickHud()
    assert hud.width() == 400 and hud.height() == 156

    hud.set_status("Standby \u2013 sag \u201eHey Jarvis\u201c.")
    assert "Standby" in hud.status.text()

    assert not hud.is_listening()
    hud.set_listening(True)
    assert hud.is_listening() and hud.mic_btn.text() == "Stopp"
    hud.set_listening(False)
    assert hud.mic_btn.text() == "Sprechen"

    # Textfeld: leere Eingabe wird ignoriert, echte abgeschickt und geleert.
    gesendet: list[str] = []
    hud.text_submitted.connect(gesendet.append)
    hud.input.setText("   ")
    hud.input.returnPressed.emit()
    assert gesendet == []
    hud.input.setText("oeffne chrome")
    hud.input.returnPressed.emit()
    assert gesendet == ["oeffne chrome"]
    assert hud.input.text() == ""

    angeklickt: list[bool] = []
    hud.listen_toggled.connect(lambda: angeklickt.append(True))
    hud.mic_btn.click()
    assert angeklickt == [True]

    # Das echte Widget ist transparent (runde Ecken) - vor dem Zeigen pruefen,
    # dann fuer offscreen abschalten.
    assert hud.testAttribute(Qt.WA_TranslucentBackground)
    _showable(hud)
    hud.show()
    app.processEvents()
    assert hud.isVisible()
    # Kein deleteLater(): ein gezeigtes Top-Level-Widget zu loeschen bringt
    # die offscreen-Plattform beim Prozessende zum Absturz (SIGSEGV, obwohl
    # alle Pruefungen durch sind). Der Prozess endet hier ohnehin sofort.
    hud.hide()
    app.processEvents()


def _build_window():
    from jarvis.gui.main_window import MainWindow

    real_load = Settings.load

    def _load():
        loaded = real_load()
        loaded.auto_listen_on_start = False
        loaded.tts_enabled = False
        loaded.wake_word_enabled = False
        loaded.widget_mode = True
        # Kein Waechter im Test: sonst kann waehrend der Messungen eine echte
        # RAM-Warnung in den Chat rutschen und die Zaehlung verfaelschen.
        loaded.resource_watch_enabled = False
        return loaded

    Settings.load = staticmethod(_load)
    try:
        window = MainWindow()
    finally:
        Settings.load = real_load
    window.tts.speak = lambda *a, **k: True
    return window


def test_main_window() -> int:
    window = _build_window()
    try:
        # Befehl und Spracheingabe abfangen, bevor das Widget verdrahtet wird.
        befehle: list[str] = []
        gestartet: list[bool] = []
        window.submit_user_text = lambda text: befehle.append(text)
        window.voice.request_once = lambda: gestartet.append(True)
        window.voice.is_listening = lambda: False

        # ---- Toggle --------------------------------------------------
        _showable(window._ensure_quick_hud())
        window._toggle_quick_hud()
        hud = window._quick_hud
        assert hud.isVisible(), "Widget wurde nicht angezeigt"
        window._toggle_quick_hud()
        assert not hud.isVisible(), "Widget blieb beim zweiten Klick offen"

        # ---- Befehl aus dem Widget ----------------------------------
        hud.input.setText("mach das licht an")
        hud.input.returnPressed.emit()
        assert befehle == ["mach das licht an"], befehle

        # ---- Sprechen-Knopf -----------------------------------------
        hud.mic_btn.click()
        assert gestartet == [True], gestartet

        # ---- Status wird uebernommen --------------------------------
        window._set_status("Denke nach ...")
        assert "Denke nach" in hud.status.text(), hud.status.text()

        # ---- Warnung landet im Chat --------------------------------
        seen: list[tuple[str, bool]] = []
        echt = window.chat.add_system_message
        window.chat.add_system_message = (
            lambda text, error=False: (seen.append((text, error)), echt(text, error)))
        window._on_resource_warning("Warnung: Arbeitsspeicher bei 95 Prozent.")
        assert seen and seen[0][1] is True, seen
        assert "95" in seen[0][0]
        window.chat.add_system_message = echt

        # ---- X verhaelt sich je nach widget_mode ---------------------
        # Offscreen gibt es kein Tray; fuer die Entscheidung wird ein Tray
        # nur vorgetaeuscht. closeEvent selbst wird NICHT aufgerufen, wenn
        # die Antwort "beenden" waere - das ruft os._exit.
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QSystemTrayIcon

        assert window._should_minimize_to_tray() is False, "ohne Tray kein Minimieren"

        echt_tray_ok = QSystemTrayIcon.isSystemTrayAvailable
        QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: True)
        echt_tray = getattr(window, "tray", None)
        echt_icon = getattr(window, "tray_icon", None)
        try:
            window.tray = object()
            window.tray_icon = QIcon()
            assert window._should_minimize_to_tray() is False, "leeres Icon"
            from PySide6.QtGui import QPixmap
            window.tray_icon = QIcon(QPixmap(8, 8))
            assert window._should_minimize_to_tray() is True, "Widget-Modus + Tray"
            window.settings.widget_mode = False
            assert window._should_minimize_to_tray() is False, "X muss beenden"
            window.settings.widget_mode = True
        finally:
            QSystemTrayIcon.isSystemTrayAvailable = echt_tray_ok
            window.tray = echt_tray
            window.tray_icon = echt_icon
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
    return 0


def test_dialog_fields() -> None:
    from jarvis.gui.settings_dialog import SettingsDialog

    s = Settings()
    s.widget_mode = False
    s.resource_watch_enabled = False
    s.ram_warn_percent = 93
    s.gpu_warn_temp = 87
    s.resource_watch_interval = 45

    dialog = SettingsDialog(s)
    assert dialog.widget_mode_check.isChecked() is False
    assert dialog.resource_watch_check.isChecked() is False
    assert dialog.ram_warn_spin.value() == 93
    assert dialog.gpu_warn_spin.value() == 87
    assert dialog.resource_interval_spin.value() == 45

    # Zurueck auf die anderen Werte stellen und speichern.
    dialog.widget_mode_check.setChecked(True)
    dialog.resource_watch_check.setChecked(True)
    dialog.ram_warn_spin.setValue(80)
    dialog.gpu_warn_spin.setValue(79)
    dialog.resource_interval_spin.setValue(30)
    dialog._on_accept()
    result = dialog.result_settings
    assert result.widget_mode is True
    assert result.resource_watch_enabled is True
    assert result.ram_warn_percent == 80
    assert result.gpu_warn_temp == 79
    assert result.resource_watch_interval == 30
    dialog.deleteLater()
    app.processEvents()



def main() -> int:
    test_widget_alone()
    test_dialog_fields()
    test_main_window()
    print("OK: Mini-Widget, Tray-Verhalten und Waechter-Einstellungen")
    return 0


if __name__ == "__main__":
    ergebnis = main()
    sys.stdout.flush()
    # Hier KEIN os._exit(): in Kombination mit dem Tray/Guardian endet der
    # Prozess dann sporadisch per SIGSEGV (139), obwohl alle Pruefungen
    # gruen sind. Der normale Ausstieg lief in jeder Messung sauber durch.
    raise SystemExit(ergebnis)
