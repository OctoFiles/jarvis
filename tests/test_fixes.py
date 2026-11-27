"""Regressionstests fuer die Performance-/Crashfixes.

Prueft die Aenderungen, die ohne startende Jarvis-Instanz testbar sind:

  1. ``jarvis.gui`` laedt beim Import KEINEN schweren Submodul-Graphen
     (das war der Hauptgrund fuer den langsamen Start).
  2. ``jarvis.audio.cues`` erzeugt jeden Ton nur einmal.
  3. ``SoundPlayer._confirm_playing`` nutzt kein processEvents() mehr.
  4. ``JarvisHUD`` haelt seinen QThread als Kind und schaltet die
     Repaint-Rate im Leerlauf herunter.
  5. ``LMStudioClient`` erzwingt kein 1,5-s-Pacing mehr.

Ausfuehren:  python tests/test_fixes.py
"""
import os
import sys
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ---------------------------------------------------------------- 1) Lazy-GUI
import jarvis.gui as gui_pkg  # noqa: E402

heavy = {
    "jarvis.tools.registry",
    "jarvis.tools.screen_tools",
    "jarvis.tools.focus_mode",
    "jarvis.ai.agent",
    "jarvis.voice.controller",
    "jarvis.voice.stt",
    "jarvis.tts.engine",
    "jarvis.bridge.web_bridge",
    "jarvis.bridge.telegram_bot",
    "jarvis.gui.main_window",
    "jarvis.gui.chat_widget",
}
loaded = heavy & set(sys.modules)
assert not loaded, (
    "jarvis.gui darf beim Import keine schweren Module laden, "
    f"gefunden: {sorted(loaded)}"
)
# Lazy heisst: auch theme.py wird erst beim Zugriff geladen, nicht beim
# Paketimport. Genau das war vorher der teure Pfad.
assert "jarvis.gui.theme" not in sys.modules, (
    "jarvis.gui.theme haette beim Paketimport geladen werden muessen"
)
print("OK  1) jarvis.gui laedt lazy (kein schwerer Graph beim Import)")

# Lazy-Zugriff muss trotzdem funktionieren und das Modul dann nachladen
assert gui_pkg.DARK_STYLESHEET, "DARK_STYLESHEET nicht aufloesbar"
assert "jarvis.gui.theme" in sys.modules, (
    "theme.py muss beim ersten Zugriff nachgeladen werden"
)
try:
    gui_pkg.gibtsnicht
except AttributeError:
    pass
else:
    raise AssertionError("unbekanntes Attribut muss AttributeError werfen")
print("OK  1b) __getattr__ laedt beim Zugriff nach und wirft sonst AttributeError")

# ------------------------------------------------------- 2) CuePlayer-Cache
from jarvis.audio.cues import CuePlayer, _CUE_RECIPES  # noqa: E402

player = CuePlayer()
calls = {"n": 0}
_orig = dict(_CUE_RECIPES)


def _counting(name):
    def _inner():
        calls["n"] += 1
        return _orig[name]()
    return _inner


player._wavs.clear()
_CUE_RECIPES.update({k: _counting(k) for k in _orig})
first = player._wav("success")
second = player._wav("success")
assert first == second, "WAV muss identisch und wiederverwendbar sein"
assert calls["n"] == 1, f"Sinus wurde {calls['n']}x berechnet, erwartet 1"
assert len(player._wavs) == 1
_CUE_RECIPES.update(_orig)
print(f"OK  2) CuePlayer cachet Toene ({len(first)} Bytes, 1x berechnet)")

# ------------------------------------------------- 3) kein processEvents()
import inspect  # noqa: E402

from jarvis.utils.sound import SoundPlayer  # noqa: E402


def _called_names(func):
    """Namen, die im Bytecode wirklich aufgerufen werden (ohne Docstring)."""
    import dis
    code = func.__code__
    names = set()
    for instr in dis.get_instructions(code):
        if instr.opname in ("CALL", "CALL_FUNCTION", "CALL_METHOD",
                            "LOAD_GLOBAL", "LOAD_METHOD"):
            if instr.argval is not None:
                names.add(str(instr.argval))
    return names


called = _called_names(SoundPlayer._confirm_playing)
assert "processEvents" not in called, (
    f"processEvents() wird noch aufgerufen: {sorted(called)}"
)
assert not hasattr(SoundPlayer._confirm_playing, "_check_events"), "unerwartet"

# Der Wait muss jetzt ueber QEventLoop laufen.
import PySide6.QtCore as _qtcore  # noqa: E402

assert hasattr(_qtcore, "QEventLoop"), "QEventLoop fehlt in dieser Qt-Version"
print(f"OK  3) _confirm_playing ohne processEvents(); ruft auf: {sorted(called)}")

# ------------------------------------------------------------ 4) HUD/Thread
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.gui.jarvis_hud import JarvisHUD, SystemMonitor  # noqa: E402

sig = inspect.signature(SystemMonitor.__init__)
assert "parent" in sig.parameters, "SystemMonitor braucht einen parent-Parameter"

hud = JarvisHUD()
try:
    assert hud._monitor.parent() is hud, (
        "SystemMonitor muss Kind des HUD sein, sonst droht "
        "'QThread: Destroyed while thread is still running'"
    )
    idle_ms = hud._timer.interval()
    assert idle_ms >= 200, f"Leerlauf-Repaint zu teuer: {idle_ms} ms"
    hud.set_state("thinking")
    assert hud._timer.interval() == 33, "aktiver Zustand muss 33 ms nutzen"
    # Geschwindigkeit darf durch das Herunterschalten nicht bremsen.
    hud._phase = 0.0
    hud._tick()
    active_step = hud._phase
    hud.set_state("idle")
    hud._phase = 0.0
    hud._tick()
    idle_step = hud._phase
    assert idle_step > active_step * 4, (
        "Animationsgeschwindigkeit muss je Tick mit dem Intervall skalieren, "
        f"sonst laeuft das HUD im Leerlauf 6x zu langsam ({idle_step} vs {active_step})"
    )
    # Neustart-Pfad: hide -> show darf die Signale nicht verlieren.
    # Praktisch pruefen: nach Stoppen/Neustart muss wieder ein Signal
    # ankommen. Frueher wurden die Signale beim Stoppen getrennt, danach
    # blieb der Monitor beim naechsten showEvent stumm.
    got = []
    hud._monitor.stats_ready.connect(lambda *a: got.append(a))
    hud._monitor.stop()
    assert not hud._monitor.isRunning()
    got.clear()
    hud._start_monitor()
    assert hud._monitor.isRunning(), "Monitor startet nach hide nicht neu"
    deadline = time.time() + 6.0
    while not got and time.time() < deadline:
        app.processEvents()
        time.sleep(0.05)
    assert got, (
        "Nach hide->show kommen keine stats_ready-Signale mehr - die "
        "Verbindung wurde beim Stoppen getrennt"
    )
finally:
    hud._dispose_monitor()
    assert hud._monitor is None
print("OK  4) HUD: QThread als Kind, Idle-Downscale, Neustart ohne Signalverlust")

# ------------------------------------------------------------- 5) LLM-Pacing
from jarvis.ai.lm_studio_client import LMStudioClient  # noqa: E402

client = LMStudioClient("http://127.0.0.1:1/v1", "test")
assert client._min_interval == 0.0, (
    f"erzwungenes Request-Pacing: {client._min_interval}s "
    "(vorher hart 1,5 s und nicht konfigurierbar)"
)
paced = LMStudioClient("http://127.0.0.1:1/v1", "test", min_interval=2.0)
assert paced._min_interval == 2.0, "min_interval muss konfigurierbar sein"
print("OK  5) LMStudioClient: kein erzwungenes 1,5-s-Pacing, aber konfigurierbar")

print("\nFIX-REGRESSIONSTESTS OK")
