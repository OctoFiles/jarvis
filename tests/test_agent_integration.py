import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, ".")

from PySide6.QtCore import QCoreApplication, QTimer

app = QCoreApplication(sys.argv)

RESPONSES = []


class MockHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = json.dumps({"data": [{"id": "mock-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        content = RESPONSES.pop(0) if RESPONSES else "(leer)"
        body = json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


server = HTTPServer(("127.0.0.1", 0), MockHandler)
port = server.server_address[1]
threading.Thread(target=server.serve_forever, daemon=True).start()

from jarvis.ai.agent import Agent
from jarvis.ai.lm_studio_client import LMStudioClient
from jarvis.config.settings import Settings
from jarvis.tools.registry import ToolRegistry

settings = Settings()
settings.server_host = "127.0.0.1"
settings.server_port = port
settings.model_name = "mock-model"
settings.require_confirmation = True

client = LMStudioClient(settings.base_url, "mock-model")
ok, msg = client.check_connection()
assert ok, f"Mock-Server nicht erreichbar: {msg}"

registry = ToolRegistry(settings)
agent = Agent(client, registry, settings)

events = []
agent.reply_ready.connect(lambda t: events.append(("reply", t)))
agent.tool_finished.connect(lambda n, o, d: events.append(("tool", n, o)))
agent.error_occurred.connect(lambda m: events.append(("error", m)))

# --- Szenario 1: sicheres Tool (get_active_window) ---
RESPONSES.append('{"tool":"get_active_window","arguments":{}}')
RESPONSES.append("Das aktive Fenster wurde ermittelt.")
agent.submit("Was ist das aktive Fenster?")

# --- Szenario 2: riskantes Tool mit Bestaetigung ---
KEEP_ALIVE = []

def scenario2():
    auto_yes = QTimer()
    auto_yes.timeout.connect(lambda: agent.set_confirmation(True))
    auto_yes.start(150)
    KEEP_ALIVE.append(auto_yes)
    RESPONSES.append('{"tool":"close_app","arguments":{"name":"nichtlaufendes-testprogramm-xyz"}}')
    RESPONSES.append("Das Programm lief nicht.")
    agent.submit("Schließe nichtlaufendes-testprogramm-xyz.")

phase = {"current": 1}

def poll():
    replies = [e for e in events if e[0] == "reply"]
    errors = [e for e in events if e[0] == "error"]
    if phase["current"] == 1 and len(replies) >= 1:
        phase["current"] = 2
        scenario2()
    elif phase["current"] == 2 and len(replies) >= 2:
        finish()

def finish():
    timer.stop()
    app.quit()

timer = QTimer()
timer.timeout.connect(poll)
timer.start(100)
QTimer.singleShot(20000, finish)
app.exec()

tools = [e for e in events if e[0] == "tool"]
replies = [e for e in events if e[0] == "reply"]
errors = [e for e in events if e[0] == "error"]

print("TOOLS:", [(t[1], t[2]) for t in tools])
print("REPLIES:", [r[1][:50] for r in replies])
print("ERRORS:", [e[1][:80] for e in errors])

assert any(t[1] == "get_active_window" for t in tools), tools
assert any(t[1] == "close_app" for t in tools), tools
assert len(replies) >= 2, replies
assert not errors, errors
print("AGENT INTEGRATION TEST OK")
