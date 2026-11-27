"""Tests fuer parallele Tool-Aufrufe (mehrere Aktionen in einer Antwort).

Geprueft wird:
1. ``extract_tool_calls`` erkennt Array, Codeblock und mehrere Objekte.
2. ``Agent._run_calls_parallel`` fuehrt unabhaengige Tools gleichzeitig aus.
3. Riskante Tools werden NICHT parallel ausgefuehrt.
4. Eine komplette Runde mit zwei terminalen Tools endet ohne zweite
   LLM-Anfrage und liefert beide Ergebnisse.
"""
import json
import os
import sys
import threading
import time

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, ".")

from PySide6.QtCore import QCoreApplication

app = QCoreApplication(sys.argv)

from jarvis.ai.agent import Agent
from jarvis.ai.tool_parser import extract_tool_call, extract_tool_calls
from jarvis.config.settings import Settings

# --- 1) Parser ---------------------------------------------------------
calls, display = extract_tool_calls(
    '[{"tool": "open_app", "arguments": {"name": "Chrome"}},'
    ' {"tool": "open_app", "arguments": {"name": "Spotify"}}]'
)
assert [c["tool"] for c in calls] == ["open_app", "open_app"], calls
assert calls[1]["arguments"]["name"] == "Spotify", calls
assert '"tool"' not in display and "open_app" not in display, display

calls, _ = extract_tool_calls(
    '```json\n{"tool": "a", "arguments": {}}\n{"tool": "b", "arguments": {}}\n```'
)
assert [c["tool"] for c in calls] == ["a", "b"], calls

calls, _ = extract_tool_calls(
    '{"tools": [{"tool": "x", "arguments": {}}, {"tool": "y", "arguments": {}}]}'
)
assert [c["tool"] for c in calls] == ["x", "y"], calls

# Duplikate werden entfernt, Reihenfolge bleibt.
calls, _ = extract_tool_calls(
    '[{"tool": "a", "arguments": {"n": 1}}, {"tool": "a", "arguments": {"n": 1}},'
    ' {"tool": "b", "arguments": {}}]'
)
assert [c["tool"] for c in calls] == ["a", "b"], calls

single, _ = extract_tool_call('{"tool": "only", "arguments": {}}')
assert single == {"tool": "only", "arguments": {}}, single
print("Parser OK")


# --- 2) Hilfsklassen ---------------------------------------------------
class FakeTool:
    def __init__(self, name, delay=0.0, terminal=True, risky=False):
        self.name = name
        self.delay = delay
        self.terminal = terminal
        self.risky = risky

    def is_risky(self, arguments):
        return self.risky


class FakeRegistry:
    def __init__(self, tools):
        self.tools = {tool.name: tool for tool in tools}
        self.started = []
        self.lock = threading.Lock()

    def validate(self, name, arguments):
        if name not in self.tools:
            return False, f"unbekanntes Tool: {name}"
        return True, ""

    def requires_confirmation(self, name, arguments, source: str = ""):
        tool = self.tools.get(name)
        return bool(tool.risky) if tool is not None else True

    def get(self, name):
        return self.tools.get(name)

    def execute(self, name, arguments, source: str = "", confirm_approved: bool = False):
        with self.lock:
            self.started.append((name, time.monotonic()))
        time.sleep(self.tools[name].delay)
        return True, f"{name} erledigt"

    def needs_tools(self, text):
        return True

    def specs_json(self, **kwargs):
        return "[]"


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = 0
        self.api_key = ""

    def set_cancel_event(self, event):
        pass

    def warmup(self):
        pass

    def chat_with_reasoning(self, messages):
        self.requests += 1
        if not self.responses:
            return "Fertig.", ""
        return self.responses.pop(0), ""


settings = Settings()
settings.stream_enabled = False
settings.require_confirmation = True
settings.max_tool_steps = 4

# --- 3) Parallelitaet --------------------------------------------------
registry = FakeRegistry([
    FakeTool("langsam_a", delay=0.35),
    FakeTool("langsam_b", delay=0.35),
    FakeTool("langsam_c", delay=0.35),
])
agent = Agent(FakeClient([]), registry, settings)
calls = [
    {"tool": "langsam_a", "arguments": {}},
    {"tool": "langsam_b", "arguments": {}},
    {"tool": "langsam_c", "arguments": {}},
]
assert agent._parallel_calls_allowed(calls)
started = time.monotonic()
results, all_terminal = agent._run_calls_parallel(calls)
elapsed = time.monotonic() - started
assert elapsed < 0.8, f"nicht parallel: {elapsed:.2f} s fuer 3x0.35 s"
assert all(ok for _name, ok, _text in results), results
assert all_terminal
assert len({round(t, 3) for _name, t in registry.started}) == 1, registry.started
print(f"Parallel OK: 3 Aktionen in {elapsed:.2f} s (sequenziell waere ~1,05 s)")

# Riskantes Tool -> nicht parallel.
risky_registry = FakeRegistry([
    FakeTool("harmlos", delay=0.05),
    FakeTool("loeschen", delay=0.05, risky=True),
])
risky_agent = Agent(FakeClient([]), risky_registry, settings)
assert not risky_agent._parallel_calls_allowed([
    {"tool": "harmlos", "arguments": {}},
    {"tool": "loeschen", "arguments": {}},
])
print("Risiko-Schutz OK")

# --- 4) Komplette Runde mit zwei terminalen Tools ----------------------
registry2 = FakeRegistry([
    FakeTool("open_app", delay=0.2),
    FakeTool("volume_set", delay=0.2),
])
client2 = FakeClient([
    '[{"tool": "open_app", "arguments": {"name": "Chrome"}},'
    ' {"tool": "volume_set", "arguments": {"volume": 40}}]'
])
agent2 = Agent(client2, registry2, settings)
replies = []
agent2.reply_ready.connect(replies.append)

agent2.submit("Oeffne Chrome und stelle die Lautstaerke auf 40.")
deadline = time.monotonic() + 10.0
while not replies and time.monotonic() < deadline:
    app.processEvents()
    time.sleep(0.02)
assert replies, "keine Antwort"
assert client2.requests == 1, f"zweite LLM-Runde noetig ({client2.requests})"
assert "open_app erledigt" in replies[0], replies
assert "volume_set erledigt" in replies[0], replies
assert len(registry2.started) == 2, registry2.started
print("Gesamtrunde OK:", replies[0].replace("\n", " | "))

print("PARALLEL TOOLS TEST OK")
