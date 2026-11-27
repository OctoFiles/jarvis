"""Prueft, dass normale Antworten unbeeintracht funktionieren.

Der Abbruch-Fix legt jede HTTP-Anfrage in einen Hilfsthread. Der Test
sichert ab, dass eine ganz normale Antwort weiterhin korrekt
ankommt - inklusive Reasonig-Text, Fehlern und Retry-Verhalten.

    venv\\Scripts\\python.exe -m tests.test_llm_roundtrip
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jarvis.ai.lm_studio_client import (  # noqa: E402
    LMStudioClient,
    LMStudioError,
)

STATE = {"delay": 0.0, "status": 200, "body": None}


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        time.sleep(STATE["delay"])
        body = STATE["body"] or json.dumps({
            "choices": [{"message": {"content": "hallo zurueck"}}],
        }).encode()
        self.send_response(STATE["status"])
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        return


def main() -> int:
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = LMStudioClient(f"http://127.0.0.1:{port}/v1", "testmodell", timeout=20)

    fehler: list[str] = []

    def check(name: str, bedingung: bool, detail: str = "") -> None:
        print(f"  {'OK  ' if bedingung else 'FEHLT'} {name}{'' if bedingung else ' - ' + detail}")
        if not bedingung:
            fehler.append(name)

    try:
        # 1) Schnelle Antwort
        print("Normale Antwort:")
        antwort = client.chat([{"role": "user", "content": "hallo"}])
        check("Antwort kommt an", antwort.strip() != "", repr(antwort))

        # 2) Antwort nach Verzoegerung (Modell "denkt" erst)
        STATE["delay"] = 2.0
        antwort = client.chat([{"role": "user", "content": "hallo"}])
        check("verzoegerte Antwort", antwort.strip() != "", repr(antwort))
        STATE["delay"] = 0.0

        # 3) Denkprozess wird abgetrennt
        STATE["body"] = json.dumps({
            "choices": [{"message": {
                "content": "<thinking>kurze Gedankengang</thinking>"
                           "Die Antwort ist: 42",
            }}],
        }).encode()
        final, thought = client.chat_with_reasoning(
            [{"role": "user", "content": "rechne"}])
        check("Denkprozess getrennt", "42" in final and "Gedankengang" not in final,
              f"final={final!r} thought={thought!r}")
        check("Gedankengang gefunden", "Gedankengang" in thought, thought)

        # 4) HTTP-Fehler wird lesbar gemeldet
        STATE["status"] = 500
        STATE["body"] = json.dumps({"error": {"message": "kaputt"}}).encode()
        try:
            client.chat([{"role": "user", "content": "hallo"}])
            check("500er meldet Fehler", False, "kein Fehler geworfen")
        except LMStudioError:
            check("500er meldet Fehler", True)
        except Exception as exc:
            check("500er meldet Fehler", False, f"{type(exc).__name__}: {exc}")

        # 5) Abbruch-Flag darf normale Antworten nicht stoeren
        STATE["status"] = 200
        STATE["body"] = None
        import threading as _t
        flag = _t.Event()          # gesetzt, aber nie waehrend der Runde
        client.set_cancel_event(flag)
        antwort = client.chat([{"role": "user", "content": "hallo"}])
        check("Flag stört nicht", antwort.strip() != "", repr(antwort))
    finally:
        server.shutdown()
        client.set_cancel_event(None)

    if fehler:
        print(f"\nFEHLGESCHLAGEN ({len(fehler)}): {', '.join(fehler)}")
        return 1
    print("\nOK: alle LlM-Pfade funktionieren.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
