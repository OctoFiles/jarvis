"""Prueft Systemueberblick (CPU, GPU, RAM, Platte) und die Icon-Tabelle.

Ohne echtes Fenster und ohne Modell-Dienst: der Test liest nur Hardware,
das Werkzeug-Verzeichnis und die gezeichneten Icons.
"""
import os
import sys

sys.path.insert(0, ".")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.ai.tool_parser import extract_tool_call, looks_like_tool_call  # noqa: E402
from jarvis.config.settings import Settings  # noqa: E402
from jarvis.gui import icons  # noqa: E402
from jarvis.tools import hardware  # noqa: E402
from jarvis.tools.registry import ToolRegistry  # noqa: E402
from jarvis.tools.system_tools import system_info  # noqa: E402

# ---- Systemueberblick ---------------------------------------------------
ok, text = system_info()
assert ok, text
for pflicht in ("Betriebssystem:", "CPU:", "RAM:", "Datentraeger", "Laufzeit:"):
    assert pflicht in text, f"{pflicht!r} fehlt im Ueberblick:\n{text}"

# Die Kernfrage: "wie sieht es mit der CPU aus" muss auch die GPU liefern.
cards = hardware.gpus()
if cards:
    assert "GPU:" in text, f"GPU-Zeile fehlt:\n{text}"
    assert cards[0].name and cards[0].name in text
    print(f"  GPU erkannt: {cards[0].name}")
else:
    print("  Keine GPU lesbar - GPU-Zeile wird korrekt weggelassen")

drives = hardware.drives()
if drives:
    assert "Datentraeger" in text
    print(f"  Laufwerke: {[d[0] for d in drives]}")

assert hardware.cpu_name() and hardware.cpu_name() != "unbekannt"
print(f"  CPU: {hardware.cpu_name()}")

# ---- Werkzeug-Auswahl ---------------------------------------------------
registry = ToolRegistry(Settings())
for frage in ("Wie sieht es mit meiner GPU aus?",
              "Und die CPU?",
              "Wie ist der Systemstatus?",
              "Zeig mir die Festplatte"):
    names = [t.name for t in registry.select_tools(frage)]
    assert "system_info" in names, (frage, names)

# ---- Icons --------------------------------------------------------------
for name in icons.GLYPHS:
    pm = icons.pixmap(name, 18)
    assert not pm.isNull(), name
    image = pm.toImage()
    # Ein gezeichnetes Icon hat sichtbare Pixel, ein fehlendes Zeichen nicht.
    assert any(image.pixelColor(x, y).alpha() > 0
               for x in range(0, image.width(), 3)
               for y in range(0, image.height(), 3)), name

ic = icons.icon("mic", 18)
assert not ic.isNull() and not ic.pixmap(18).isNull()

# ---- Abgeschnittener Tool-Aufruf ---------------------------------------
truncated = ('{"tool": "write_file", "arguments": {"path": "seite.html", '
             '"content": "<!DOCTYPE html>\\n<html>\\n<head>')
assert looks_like_tool_call(truncated), "abgeschnittener Aufruf nicht erkannt"
call, _rest = extract_tool_call(truncated)
assert call is None, "abgeschnittenes JSON darf kein Tool ausloesen"
assert not looks_like_tool_call("Die CPU liegt bei 24 Prozent.")
assert not looks_like_tool_call('{"antwort": "fertig"}')
print("Abbruch-Erkennung OK")

print(f"OK: {len(icons.GLYPHS)} Icons, kompletter Systemueberblick")
