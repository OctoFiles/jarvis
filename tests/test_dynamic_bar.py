"""Tests fuer die Dynamic Bar.

Prueft:
* Ereignis-/Zustandslogik (Basis- und Kurzzustaende, Ablauf),
* die Abbildung echter Jarvis-Signale auf Bar-Zustaende,
* die echte Systemlautstaerke-Auswertung (mit gepatchtem pycaw-Leser),
* die Musik-Anbindung (nur echte Metadaten),
* Zeichnung aller zehn Zustaende offscreen,
* die Verdrahtung im Hauptfenster.

    venv\\Scripts\\python.exe tests\\test_dynamic_bar.py

Hinweis: Auf der offscreen-Plattform wird kein transparentes Top-Level-Fenster
im Hauptfenster erzeugt (bekannter Qt-Absturz beim Teardown). Der Controller
wird dort ohne Fenster geprueft; das Bar-Widget selbst wird mit abgeschalteter
Transparenz gezeichnet, wie in ``tests/test_quick_hud.py`` beschrieben.
"""
from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.config.settings import Settings
from jarvis.gui.dynamic_bar import (
    BarEvent,
    BarState,
    BarStateMachine,
    BarView,
    EventKind,
    state_for,
)
from jarvis.gui.dynamic_bar.controller import DynamicBarController
from jarvis.gui.dynamic_bar.state import DEFAULT_TTL_MS


def _drain(milliseconds: int = 120) -> None:
    loop = QEventLoop()
    QTimer.singleShot(milliseconds, loop.quit)
    loop.exec()


# ---------------------------------------------------------------------------
# 1) Zustandsmaschine: Basis, Kurzzustand, Ablauf
# ---------------------------------------------------------------------------
machine = BarStateMachine()
assert machine.current().state == BarState.IDLE

machine.set_base(BarView(BarState.LISTENING, title="Höre zu"))
assert machine.current().state == BarState.LISTENING

machine.flash(BarView(BarState.VOLUME, title="Systemlautstärke", value=42.0))
assert machine.current().state == BarState.VOLUME
assert machine.current().value == 42.0
assert machine.transient_active() is True
assert machine.expire() is False
expired_at = time.monotonic() + DEFAULT_TTL_MS[BarState.VOLUME] / 1000.0 + 0.1
assert machine.expire(now=expired_at) is True
assert machine.current().state == BarState.LISTENING

# Basis-Zustand ist kein Kurzzustand und umgekehrt.
try:
    machine.flash(BarView(BarState.SPEAKING))
    raise AssertionError("Basis-Zustand darf nicht als Kurzzustand gelten")
except ValueError:
    pass
try:
    machine.set_base(BarView(BarState.VOLUME))
    raise AssertionError("Kurzzustand darf nicht Basis werden")
except ValueError:
    pass

assert state_for(EventKind.VOLUME) == BarState.VOLUME
assert BarEvent.volume(55, muted=True).muted is True
assert BarEvent.app_launch("chrome").meta["app"] == "chrome"

# ---------------------------------------------------------------------------
# 2) Prioritaet der Gespraechszustaende im Controller
# ---------------------------------------------------------------------------
settings = Settings()
controller = DynamicBarController(bar=None, settings=settings)
controller.set_listening(True)
assert controller.state == BarState.LISTENING
controller.set_processing(True)
assert controller.state == BarState.PROCESSING
controller.set_speaking(True)
assert controller.state == BarState.SPEAKING
controller.set_speaking(False)
assert controller.state == BarState.PROCESSING
controller.set_processing(False)
assert controller.state == BarState.LISTENING
controller.set_listening(False)
assert controller.state == BarState.IDLE

controller.on_voice_state("listening")
assert controller.state == BarState.LISTENING
controller.on_voice_state("transcribing")
assert controller.state == BarState.PROCESSING

# Erkanntes Gesprochenes wird im Verarbeitungszustand lesbar angezeigt.
controller.on_user_transcript("Mach bitte die Musik lauter")
assert controller.state == BarState.PROCESSING
assert "Musik lauter" in controller.view.detail
controller.on_voice_state("standby")
assert controller.state == BarState.IDLE

# Ereignis-Eingang ueber den Bus (queued, wie aus Worker-Threads).
controller.post(BarEvent.notification("Erinnerung", "Kaffee um 15 Uhr"))
_drain(120)
assert controller.state == BarState.NOTIFICATION
assert controller.view.title == "Erinnerung"
assert controller.view.detail == "Kaffee um 15 Uhr"

# ---------------------------------------------------------------------------
# 3) Werkzeug-Signale: App-Start, Erfolg und Fehler
# ---------------------------------------------------------------------------
controller.on_tool_started("open_app", {"name": "notepad"})
assert controller.state == BarState.APP_LAUNCH
assert controller.view.title == "notepad"
assert "Wird gestartet" in controller.view.detail

controller.on_tool_finished("open_app", True, "notepad wurde gestartet.")
assert controller.state == BarState.APP_LAUNCH
assert "gestartet" in controller.view.detail

controller.on_tool_started("open_app", {"name": "gibtsnicht"})
controller.on_tool_finished("open_app", False, "Programm nicht gefunden.")
assert controller.state == BarState.ERROR
assert "nicht gefunden" in controller.view.detail

assert controller.state != BarState.SUCCESS
controller.on_tool_finished("screenshot", True, "Screenshot gespeichert.")
assert controller.state == BarState.SUCCESS
assert controller.view.title == "Screenshot gespeichert"

# Lesende Werkzeuge erzeugen keine laute Erfolgsmeldung.
controller.reset()
controller.on_tool_finished("get_clock", True, "Es ist 12 Uhr.")
assert controller.state == BarState.IDLE

controller.on_agent_error("Modell nicht erreichbar")
assert controller.state == BarState.ERROR
assert "nicht erreichbar" in controller.view.detail

# notify-Werkzeug -> Benachrichtigung mit den echten Argumenten
controller.reset()
controller.on_tool_started("notify", {"title": "Hinweis", "text": "Akku schwach"})
controller.on_tool_finished("notify", True, "angezeigt")
assert controller.state == BarState.NOTIFICATION
assert controller.view.title == "Hinweis"
assert controller.view.detail == "Akku schwach"

# ---------------------------------------------------------------------------
# 4) Lautstaerke: Wert wird aus der echten Systemabfrage gelesen
# ---------------------------------------------------------------------------
import jarvis.tools.app_control_extra as audio

real_get_volume = audio.get_system_volume
try:
    audio.get_system_volume = lambda: (True, "System-Lautstaerke: 63% [stumm].")
    controller._volume_seq = 0
    controller._read_system_volume(0)
    _drain(120)
finally:
    audio.get_system_volume = real_get_volume

assert controller.state == BarState.VOLUME
assert int(controller.view.value) == 63, controller.view.value
assert controller.view.muted is True

# Ueberwachung: erste Messung ist nur Vergleichswert, Aenderung wird gezeigt.
controller.reset()
controller._known_volume = None
try:
    audio.get_system_volume = lambda: (True, "System-Lautstaerke: 50%.")
    controller._volume_seq = 2
    controller._read_system_volume(2, watch=True)
    _drain(120)
    assert controller.state == BarState.IDLE
    audio.get_system_volume = lambda: (True, "System-Lautstaerke: 71%.")
    controller._volume_seq = 3
    controller._read_system_volume(3, watch=True)
    _drain(120)
finally:
    audio.get_system_volume = real_get_volume
assert controller.state == BarState.VOLUME
assert int(controller.view.value) == 71, controller.view.value

try:
    audio.get_system_volume = lambda: (False, "kein Audio-Geraet")
    controller._volume_seq = 1
    controller._read_system_volume(1)
    _drain(120)
finally:
    audio.get_system_volume = real_get_volume

assert controller.state == BarState.NOTIFICATION
assert "nicht gelesen" in controller.view.detail

# Erfolgreicher Lautstaerke-Tool-Aufruf fordert eine echte Messung an.
requested: list[bool] = []
controller._request_system_volume = lambda: requested.append(True)
controller.on_tool_finished("set_system_volume", True, "Lautstaerke gesetzt.")
assert requested == [True]

# ---------------------------------------------------------------------------
# 5) Musik: nur echte Player-Metadaten, kein MUSIC ohne Titel
# ---------------------------------------------------------------------------
controller.reset()
controller.on_track_changed("Testtitel", "Testinterpret", 200000)
assert controller.state == BarState.MUSIC
assert controller.view.title == "Testtitel"
assert controller.view.detail == "Testinterpret"
controller.on_position_changed(50000, 200000)
assert abs(controller.view.progress - 0.25) < 0.01, controller.view.progress
controller.on_playback_state("paused")
assert controller.state == BarState.MUSIC
assert controller.view.meta["playing"] is False
controller.on_playback_state("stopped")
assert controller.state == BarState.IDLE
assert controller.view.state == BarState.IDLE

# ---------------------------------------------------------------------------
# 6) Darstellung: alle zehn Zustaende offscreen zeichnen
# ---------------------------------------------------------------------------
from jarvis.gui.dynamic_bar.bar import GLOW, SIZE_BY_STATE, DynamicBar

bar = DynamicBar()
# Offscreen stuerzt ein sichtbares, transparentes Top-Level-Fenster beim
# Prozessende ab - fuer den Zeichentest dieselbe Ausnahme wie beim Mini-Widget.
bar.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
views = [
    BarView(BarState.IDLE, title="Jarvis"),
    BarView(BarState.LISTENING, title="Höre zu", detail="Ich bin ganz Ohr"),
    BarView(BarState.PROCESSING, title="Verarbeite …", detail="Denke nach"),
    BarView(BarState.SPEAKING, title="Jarvis spricht"),
    BarView(BarState.VOLUME, title="Systemlautstärke", value=63.0, muted=True),
    BarView(BarState.APP_LAUNCH, title="notepad", detail="Gestartet",
            meta={"app": "notepad"}),
    BarView(BarState.MUSIC, title="Testtitel", detail="Testinterpret",
            progress=0.4, meta={"playing": True, "position_ms": 80000,
                                "duration_ms": 200000}),
    BarView(BarState.SUCCESS, title="Erledigt", detail="Screenshot gespeichert."),
    BarView(BarState.ERROR, title="Fehlgeschlagen",
            detail="Programm wurde nicht gefunden."),
    BarView(BarState.NOTIFICATION, title="Hinweis",
            detail="Der Akku ist fast leer."),
]
assert set(SIZE_BY_STATE) == set(BarState), "Jeder Zustand braucht eine Groesse"

bar.show_idle()
bar.set_input_level(0.08)
bar.set_output_level(0.05)
app.processEvents()
assert bar.isVisible()

for view in views:
    bar.apply(view)
    bar._scale = 1.0
    bar._tick()
    app.processEvents()
    width, height = bar.target_size()
    expected_w = SIZE_BY_STATE[view.state][0] + 2 * GLOW
    expected_h = SIZE_BY_STATE[view.state][1] + 2 * GLOW
    assert (width, height) == (expected_w, expected_h), (view.state, width, height)
    pixmap = bar.grab()
    assert not pixmap.isNull(), view.state
    assert pixmap.width() > 0 and pixmap.height() > 0

# Ruhezustand: nach dem eingestellten Timeout ausblenden, bei Aktion wieder da.
bar.set_hide_when_idle(True)
bar.set_idle_timeout_seconds(1)
bar.apply(BarView(BarState.IDLE, title="Jarvis"))
_drain(1800)
assert not bar.isVisible(), "Bar muss nach dem Idle-Timeout verschwinden"
bar.apply(BarView(BarState.LISTENING, title="Höre zu"))
_drain(300)
assert bar.isVisible(), "Neue Aktion muss die Bar wieder einblenden"
bar.set_hide_when_idle(False)
bar.apply(BarView(BarState.IDLE, title="Jarvis"))
_drain(300)
assert bar.isVisible(), "Bar muss bei deaktiviertem Ausblenden sichtbar sein"

bar.shutdown()
app.processEvents()
assert not bar.isVisible()

# ---------------------------------------------------------------------------
# 7) Einstellungen + Dialogfeld
# ---------------------------------------------------------------------------
defaults = Settings()
assert defaults.dynamic_bar_enabled is True
assert defaults.dynamic_bar_hide_when_idle is True
assert defaults.dynamic_bar_idle_timeout_seconds == 10

from jarvis.gui.settings_dialog import SettingsDialog

dialog = SettingsDialog(Settings())
assert dialog.dynamic_bar_check.isChecked() is True
assert dialog.dynamic_bar_hide_check.isChecked() is True
assert dialog.dynamic_bar_timeout_spin.value() == 10
dialog.dynamic_bar_check.setChecked(False)
dialog.dynamic_bar_hide_check.setChecked(False)
dialog.dynamic_bar_timeout_spin.setValue(15)
dialog._on_accept()
assert dialog.result_settings.dynamic_bar_enabled is False
assert dialog.result_settings.dynamic_bar_hide_when_idle is False
assert dialog.result_settings.dynamic_bar_idle_timeout_seconds == 15
dialog.deleteLater()
app.processEvents()

# ---------------------------------------------------------------------------
# 8) Verdrahtung im Hauptfenster: echte Agenten-Signale erreichen die Bar
# ---------------------------------------------------------------------------
from jarvis.gui.main_window import MainWindow

real_load = Settings.load


def _load():
    loaded = real_load()
    loaded.auto_listen_on_start = False
    loaded.tts_enabled = False
    loaded.wake_word_enabled = False
    loaded.resource_watch_enabled = False
    loaded.web_enabled = False
    loaded.telegram_enabled = False
    loaded.satellite_enabled = False
    loaded.dynamic_bar_enabled = True
    loaded.dynamic_bar_hide_when_idle = False
    loaded.dynamic_bar_idle_timeout_seconds = 10
    return loaded


Settings.load = staticmethod(_load)
try:
    window = MainWindow()
finally:
    Settings.load = real_load

window.tts.speak = lambda *a, **k: True
try:
    wired = window.dynamic_bar_controller
    assert wired is not None, "Dynamic-Bar-Controller fehlt im Hauptfenster"

    window.agent.tool_started.emit("open_app", {"name": "notepad"})
    app.processEvents()
    assert wired.state == BarState.APP_LAUNCH
    assert wired.view.title == "notepad"

    window.agent.tool_finished.emit("open_app", True, "notepad wurde gestartet.")
    app.processEvents()
    assert wired.state == BarState.APP_LAUNCH
    assert "gestartet" in wired.view.detail

    window.agent.thinking_changed.emit(True)
    app.processEvents()
    assert wired.state == BarState.PROCESSING

    window.agent.thinking_changed.emit(False)
    app.processEvents()
    assert wired.state == BarState.IDLE

    window.tts.speaking_changed.emit(True)
    app.processEvents()
    assert wired.state == BarState.SPEAKING

    window.tts.speaking_changed.emit(False)
    app.processEvents()
    assert wired.state == BarState.IDLE

    window.agent.error_occurred.emit("Testfehler")
    app.processEvents()
    assert wired.state == BarState.ERROR

    # Lokale Musik: nur echte Metadaten des QMediaPlayer.
    wired.reset()
    window.sound_player.track_changed.emit("Lokaler Titel", "Interpret", 180000)
    app.processEvents()
    assert wired.state == BarState.MUSIC
    assert wired.view.title == "Lokaler Titel"
    assert wired.view.detail == "Interpret"
    window.sound_player.playback_state_changed.emit("stopped")
    app.processEvents()
    assert wired.state == BarState.IDLE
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

# ---------------------------------------------------------------------------
# 9) Nicht blockierend: 300 Ereignisse in kurzer Zeit
# ---------------------------------------------------------------------------
started = time.monotonic()
for _index in range(300):
    controller.post(BarEvent.notification("Titel", "Text"))
app.processEvents()
elapsed = time.monotonic() - started
assert elapsed < 1.5, f"Ereignisverarbeitung blockiert: {elapsed:.2f} s"

print("ALL DYNAMIC BAR TESTS OK - Zustände, Werkzeuge, Lautstärke, Musik, "
      "Zeichnung, Hauptfenster")
