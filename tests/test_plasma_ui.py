"""Testet die Plasmakern-Oberflaeche ohne sichtbares Fenster.

Geprueft wird, was man sonst nur per Auge sieht:
  * die Buehne baut ohne Fehler auf und enthaelt alle Pflichtteile,
  * Intent-Stichworte oeffnen den richtigen Ast, andere nicht,
  * Aeste klappen nach ihrer Lebensdauer von selbst zurueck,
  * das Radialmenue oeffnet und schliesst,
  * der Chat-Verlauf startet versteckt und laesst sich auf-/zuklappen,
  * der Ruhemodus blendet alles ausser dem Kern aus,
  * der Kern bietet die alte Orb-Schnittstelle weiter an.
"""
import os
import sys
import time

sys.path.insert(0, ".")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.gui.plasma import JarvisStage  # noqa: E402
from jarvis.gui.plasma.core import PlasmaCore  # noqa: E402
from jarvis.gui.plasma.mindmap import MindMap  # noqa: E402

stage = JarvisStage()
stage.resize(1180, 820)
stage.show()


def pump(seconds: float) -> None:
    """Laesst Animationen und Timer laufen (ohne echte Ereignisschleife)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


pump(0.2)

# ---- Aufbau -------------------------------------------------------------
assert isinstance(stage.core, PlasmaCore)
assert isinstance(stage.mindmap, MindMap)
assert stage.chat is not None
assert stage.input_shell.isVisible()
assert stage.hero_status.isVisible()
assert not stage.drawer.isVisible(), "Chat-Verlauf muss versteckt starten"
assert not stage.radial.is_open()

# ---- Intent-Erkennung ---------------------------------------------------
stage.reveal_for_text("Wie ist der CPU-Status?")
pump(0.8)
assert stage.mindmap.is_open("system")

stage.collapse_all()
pump(0.7)
assert not stage.mindmap.open_keys(), stage.mindmap.open_keys()

stage.reveal_for_text("Zeig mir die Dateienanalyse")
pump(0.8)
assert stage.mindmap.is_open("files")

stage.collapse_all()
pump(0.7)
stage.reveal_for_text("Erzaehl mir einen Witz.")
pump(0.5)
assert not stage.mindmap.open_keys(), "Plauderei darf keinen Ast oeffnen"

# ---- Werkzeug-Aeste -----------------------------------------------------
stage.reveal_tool("list_files", True, "3 Eintraege")
pump(0.8)
assert stage.mindmap.is_open("files")
stage.reveal_tool("battery_status", False, "nicht verfuegbar")
pump(0.8)
assert stage.mindmap.is_open("system")

# ---- Automatisches Einklappen ------------------------------------------
stage.collapse_all()
pump(0.7)
stage.mindmap.show_branch("temp", "Test", [("A", "1")], ttl_ms=900)
pump(0.35)
assert stage.mindmap.is_open("temp")
pump(1.1)
assert not stage.mindmap.is_open("temp"), "Ast muss nach der Lebensdauer zurueckziehen"

# ---- Radialmenue --------------------------------------------------------
from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402

QTest.mouseClick(stage.core, Qt.LeftButton, pos=stage.core.rect().center())
pump(0.1)
assert stage.radial.is_open(), "Klick auf den Kern muss das Menue oeffnen"
assert len(stage.radial.buttons) >= 5

QTest.mouseClick(stage.core, Qt.LeftButton, pos=stage.core.rect().center())
pump(0.1)
assert not stage.radial.is_open()

# Klick ins Leere schliesst ebenfalls.
stage.toggle_menu()
pump(0.1)
assert stage.radial.is_open()
QTest.mouseClick(stage, Qt.LeftButton, pos=QPoint(12, 12))
pump(0.1)
assert not stage.radial.is_open()

# Nach dem Schliessen muss das Overlay selbst verschwinden, sonst liegt ein
# unsichtbares Rechteck ueber dem Kern und das Menue oeffnet nur einmal.
pump(0.5)
assert not stage.radial.isVisible(), "Menue-Overlay muss versteckt sein"
QTest.mouseClick(stage.core, Qt.LeftButton, pos=stage.core.rect().center())
pump(0.5)
assert stage.radial.is_open(), "Menue muss sich erneut oeffnen lassen"
stage.close_menu()
pump(0.5)
assert not stage.radial.isVisible()

# ---- Denkprozess-Liste (links, verblassend) -----------------------------
trace = stage.thought_trace
assert not trace.isVisible(), "Denkprozess startet verborgen"
stage.begin_thoughts()
pump(0.3)
assert trace.isVisible()
stage.push_thought(
    "Ich pruefe zuerst den CPU-Status.\nDann vergleiche ich die Werte mit dem RAM.")
stage.push_thought("Die Auslastung liegt bei 42 Prozent.")
pump(0.4)
assert trace.line_count() == 3, trace.line_count()
assert trace.opacity() > 0.7, trace.opacity()
# Das Feld bleibt klein und sitzt am linken Rand.
assert trace.width() <= 310, trace.width()
assert trace.height() <= 250, trace.height()
assert trace.geometry().right() < stage.width() // 2
assert trace.geometry().left() < stage.width() // 4
trace.end(200)
pump(1.4)
assert not trace.isVisible(), "Liste muss nach der Nachlaufzeit verschwinden"

# ---- Chat-Schublade -----------------------------------------------------
stage.set_chat_open(True)
assert stage.drawer.isVisible()
assert stage.chat_toggle.isChecked()
stage.set_chat_open(False)
assert not stage.chat_toggle.isChecked()

# ---- Ruhemodus ----------------------------------------------------------
stage.push_thought("Ruhemodus-Test")
pump(0.3)
stage.set_zen(True)
assert stage.zen_active
assert not stage.input_shell.isVisible()
assert not stage.hero_status.isVisible()
assert not stage.thought_trace.isVisible(), "Ruhemodus zeigt nur den Kern"
assert stage.core.isVisible()
stage.set_zen(False)
assert stage.input_shell.isVisible()
assert stage.hero_status.isVisible()

# ---- Kern-Schnittstelle (Ersatz fuer den alten Orb) ---------------------
core = stage.core
for state in ("idle", "listening", "thinking", "speaking"):
    core.set_state(state)
    assert core.state() == state
core.set_level(0.8)
core.wake_pulse()
core.set_idle_animation(False)
core.set_idle_animation(True)

# ---- Status- und Verbindungszeile --------------------------------------
stage.set_status("Denke nach ...")
assert "DENKE NACH" in stage.hero_status.text()
stage.set_connection("offline", "LM Studio offline")
assert "offline" in stage.conn_text.text()

print("OK: Plasmakern-Oberflaeche")
