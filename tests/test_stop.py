"""Prueft, dass "stopp" eine laufende Anfrage wirklich abbricht.

Der Test startet eine absichtlich langsame Anfrage (Mock-Server), bricht
sie nach einer Sekunde ab und misst, wie schnell der Abbruch zurueckkommt.
Ohne die Streaming-Aenderung wuerde der Aufruf bis zum Timeout (180 s)
blockieren.

    venv\\Scripts\\python.exe -m tests.test_stop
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
    LMStudioRequestCancelled,
)

# Antwort nach dieser Verzoegerung - der Abbruch muss davor greifen.
SERVER_DELAY = 30.0


class _SlowHandler(BaseHTTPRequestHandler):
    """Antwortet erst nach SERVER_DELAY, wenn niemand vorher absagt."""

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        # In kleinen Stuecken schreiben, sonst wartet der Client auf den
        # kompletten Koerper und der Abbruch kaeme zu spaet.
        time.sleep(SERVER_DELAY)
        body = json.dumps({
            "choices": [{"message": {"content": "zu spaet"}}],
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # Ausgaben unterdruecken
        return


def _main() -> int:
    server = HTTPServer(("127.0.0.1", 0), _SlowHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    base = f"http://127.0.0.1:{port}/v1"
    client = LMStudioClient(base, "testmodell", timeout=180)

    # 1) Abbruch-Flag teilen und setzen, waehrend die Anfrage laeuft.
    cancel = threading.Event()
    client.set_cancel_event(cancel)

    result: dict = {}

    def _run():
        started = time.monotonic()
        try:
            client.chat([{"role": "user", "content": "hallo"}])
            result["kind"] = "antwort"
        except LMStudioRequestCancelled:
            result["kind"] = "abgebrochen"
        except LMStudioError as exc:
            result["kind"] = "fehler"
            result["text"] = str(exc)
        result["sekunden"] = time.monotonic() - started

    worker = threading.Thread(target=_run, daemon=True)
    worker.start()
    time.sleep(1.0)          # Anfrage laeuft jetzt
    cancel.set()             # "stopp"
    worker.join(timeout=10.0)

    server.shutdown()

    # ---- Pruefungen ----
    fehler = []
    if worker.is_alive():
        fehler.append("Abbruch hat nicht gegriffen (Thread haengt noch)")
    if result.get("kind") != "abgebrochen":
        fehler.append(
            f"erwartet 'abgebrochen', erhalten {result.get('kind')!r} "
            f"({result.get('text', '')})")
    sekunden = result.get("sekunden", 99.0)
    if sekunden > 5.0:
        fehler.append(f"Abbruch dauerte {sekunden:.1f}s (zu langsam)")

    print(f"Art:            {result.get('kind')}")
    print(f"Dauer:          {sekunden:.2f}s (Server haette {SERVER_DELAY:.0f}s gebraucht)")
    if fehler:
        print("\nFEHLGESCHLAGEN:")
        for f in fehler:
            print(f"  - {f}")
        return 1
    print("\nOK: Abbruch wirkt sofort und ohne Fehlermeldung.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
