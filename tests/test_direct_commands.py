"""Direkt-Befehle: Dateisuche, Uhr, Akku und Rechnen ohne LLM-Runde.

Diese Befehle sind lokal eindeutig. Frueher kostete jeder davon eine komplette
Modell-Anfrage (1-2 s), obwohl das Ergebnis schon fertig war. Der Test stellt
sicher, dass der Agent das Modell dabei NICHT aufruft.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.ai.agent import Agent  # noqa: E402
from jarvis.ai.command_fallback import (  # noqa: E402
    detect_file_command,
    detect_instant_safe,
)
from jarvis.config.settings import Settings  # noqa: E402
from jarvis.tools import file_tools  # noqa: E402
from jarvis.tools.registry import ToolRegistry  # noqa: E402


class NoLLM:
    """Ersatz-Client: jeder Modellaufruf waere hier ein Testfehler."""

    api_key = ""

    def set_cancel_event(self, event) -> None:
        self.event = event

    def warmup(self) -> None:
        pass

    def chat_stream(self, *args, **kwargs):
        raise AssertionError("Das Modell darf fuer einen Direkt-Befehl nicht laufen")


# --- Erkennung ------------------------------------------------------------
assert detect_file_command("Suche die Datei urlaub_2026.md") == (
    "search_files", {"query": "urlaub_2026.md"})
assert detect_file_command("Liste alle Dateien in Dokumente") == (
    "list_files", {"path": "Dokumente"})
assert detect_file_command("Suche nach Python Tutorials") is None
assert detect_instant_safe("Wie viel Uhr ist es?") == ("get_clock", {})
assert detect_instant_safe("Was ist 17*4?") == ("calculate", {"expression": "17*4"})
assert detect_instant_safe("Akku ist leer, was tun?") is None
assert detect_instant_safe("Wie geht es dir?") is None

# --- Ausfuehrung ohne LLM -------------------------------------------------
settings = Settings()
settings.require_confirmation = False
registry = ToolRegistry(settings)
agent = Agent(NoLLM(), registry, settings)

ziel = file_tools.workspace_dir() / "direkt_test" / "tief" / "_direct_test.md"
ziel.parent.mkdir(parents=True, exist_ok=True)
ziel.write_text("Direkt-Test", encoding="utf-8")

antworten = []
agent.reply_ready.connect(antworten.append)
agent._process("Suche die Datei _direct_test.md")
assert antworten, "keine Antwort"
assert "_direct_test.md" in antworten[-1], antworten[-1]
print("Dateisuche ohne LLM OK:", antworten[-1][:90])

antworten.clear()
agent._process("Was ist 17*4?")
assert antworten and "68" in antworten[-1], antworten
print("Rechnen ohne LLM OK:", antworten[-1])

ziel.unlink()
try:
    ziel.parent.rmdir()
    ziel.parent.parent.rmdir()
except OSError:
    pass
print("DIRECT COMMANDS TEST OK")
