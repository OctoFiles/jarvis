"""Prueft den Umgang mit einem abgeschnittenen Tool-Aufruf.

Fall aus der Praxis: Das Modell schreibt eine lange HTML-Datei und laeuft
dabei an die Antwortgrenze. Das JSON ist dann unvollstaendig - frueher
landete der halbe Code als Antwort im Chat (und wurde vorgelesen), die
Datei entstand nie und Jarvis redete anschliessend von fehlenden Rechten.

Erwartet jetzt:
  * nichts vom kaputten JSON wird als Antwort ausgegeben,
  * das Modell wird genau einmal aufgefordert, die Datei in Teilen zu
    schreiben,
  * der zweite, gueltige Aufruf legt die Datei wirklich an.
"""
import os
import sys

sys.path.insert(0, ".")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.ai.agent import Agent  # noqa: E402
from jarvis.config.settings import Settings  # noqa: E402
from jarvis.tools import file_tools  # noqa: E402
from jarvis.tools.registry import ToolRegistry  # noqa: E402

ABGESCHNITTEN = (
    '{"tool": "write_file", "arguments": {"path": "_truncation_test.html", '
    '"content": "<!DOCTYPE html>\\n<html lang=\\"de\\">\\n<head>\\n  <meta charset'
)
GUELTIG = (
    '{"tool": "write_file", "arguments": {"path": "_truncation_test.html", '
    '"content": "<h1>Hallo</h1>"}}'
)
ABSCHLUSS = "Die Datei ist angelegt."


class FakeClient:
    """Liefert vorbereitete Antworten statt echter Modell-Antworten."""

    api_key = ""      # -> keine Cloud-/Streaming-Pfade

    def set_cancel_event(self, event) -> None:
        self.event = event


settings = Settings()
settings.require_confirmation = False
registry = ToolRegistry(settings)
agent = Agent(FakeClient(), registry, settings)

antworten = iter([ABGESCHNITTEN, GUELTIG, ABSCHLUSS])
aufrufe: list[list] = []


def fake_streaming(messages):
    aufrufe.append(list(messages))
    try:
        return next(antworten), ""
    except StopIteration:
        return ABSCHLUSS, ""


agent._chat_streaming = fake_streaming

fertig: list[str] = []
agent.reply_ready.connect(fertig.append)

ziel = file_tools.workspace_dir() / "_truncation_test.html"
if ziel.exists():
    ziel.unlink()

agent._process("Erstelle mir eine HTML-Datei.")

assert len(aufrufe) == 3, f"erwartet 3 Modell-Aufrufe, waren {len(aufrufe)}"
# Der zweite Aufruf muss den Hinweis auf das Aufteilen enthalten.
hinweis = " ".join(str(m.get("content", "")) for m in aufrufe[1])
assert "unvollstaendig" in hinweis.lower(), "Aufteilungs-Hinweis fehlt"
assert "append_file" in hinweis, "append_file wird nicht empfohlen"

assert fertig, "keine Antwort erhalten"
antwort = fertig[-1]
assert "<!DOCTYPE html>" not in antwort, f"Rohes Tool-JSON als Antwort: {antwort[:120]}"
assert "{" not in antwort or "tool" not in antwort.lower()
print("Antwort:", antwort[:110])

assert ziel.exists(), "Datei wurde nicht angelegt"
inhalt = ziel.read_text(encoding="utf-8")
assert "Hallo" in inhalt, inhalt
ziel.unlink()

print("OK: abgeschnittener Aufruf wird aufgeteilt, Datei entsteht")
