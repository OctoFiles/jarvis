"""Schritt 12: kleine Ideen aus Open-Source-Projekten.

Getestet werden:
- Aufgabenbezogene Modellwahl (leichter fuer Nebenaufgaben, Hauptmodell fuer
  den Agenten) inkl. Rueckfall auf das Hauptmodell bei Tageslimit,
- Routing der Verlaufs-Zusammenfassung als Nebenaufgabe,
- Skalierungshinweis fuer Vision-Screenshots (Bild- vs. Bildschirmpixel).
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

from PIL import Image

from jarvis.ai.lm_studio_client import LMStudioClient
from jarvis.ai.model_router import (
    TASK_AUXILIARY,
    TASK_MAIN,
    is_lightweight_model,
    normalize_task,
    ordered_candidates,
)


def _json_reply(text: str, status: int = 200):
    def handler(req, payload):
        if payload.get("stream"):
            req.send_response(200)
            req.send_header("Content-Type", "text/event-stream")
            req.end_headers()
            chunk = {"choices": [{"delta": {"content": text}}]}
            req.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
            req.wfile.write(b"data: [DONE]\n\n")
            req.wfile.flush()
            return
        body = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        req.send_response(status)
        req.send_header("Content-Type", "application/json")
        req.send_header("Content-Length", str(len(body)))
        req.end_headers()
        req.wfile.write(body)
        req.wfile.flush()
    return handler


def _quota_reply(req, payload):
    body = json.dumps({
        "error": {
            "code": 429,
            "message": "You exceeded your current quota. RESOURCE_EXHAUSTED: PerDay",
        }
    }).encode()
    req.send_response(429)
    req.send_header("Content-Type", "application/json")
    req.send_header("Content-Length", str(len(body)))
    req.end_headers()
    req.wfile.write(body)
    req.wfile.flush()


class _MockLLM:
    def __init__(self, handlers: dict):
        self.handlers = handlers
        self.requests: list[str] = []
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0) or 0)
                try:
                    payload = json.loads(self.rfile.read(length) or b"{}")
                except Exception:
                    payload = {}
                model = str(payload.get("model") or "")
                with outer._lock:
                    outer.requests.append(model)
                handler = outer.handlers.get(model) or _json_reply("unbekannt", 404)
                try:
                    handler(self, payload)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def log_message(self, *args):
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


# ---------------------------------------------------------------------------
# Reine Routing-Logik
# ---------------------------------------------------------------------------
def test_normalize_task_and_lightweight_detection():
    assert normalize_task("summary") == TASK_AUXILIARY
    assert normalize_task("aux") == TASK_AUXILIARY
    assert normalize_task("fast") == TASK_AUXILIARY
    assert normalize_task("") == TASK_MAIN
    assert normalize_task("unbekannt") == TASK_MAIN

    for name in ("gemini-3.5-flash-lite", "gemini-flash-lite-latest",
                 "gpt-4o-mini", "gpt-oss-20b", "claude-3-5-haiku",
                 "qwen-7b-fast"):
        assert is_lightweight_model(name) is True, name
    for name in ("gemini-4-helium", "deepseek-v4-pro", "gemini-2.5-flash",
                 "gpt-5", "local-model"):
        assert is_lightweight_model(name) is False, name


def test_ordered_candidates_main_and_auxiliary():
    primary = "gemini-4-helium"
    fallbacks = ["gemini-3.5-flash-lite", "backup-model",
                 "gemini-flash-lite-latest", "gemini-3.5-flash-lite"]

    # Hauptaufgabe: konfigurierte Reihenfolge bleibt unveraendert.
    assert ordered_candidates(primary, fallbacks) == [
        primary, "gemini-3.5-flash-lite", "backup-model",
        "gemini-flash-lite-latest",
    ]
    # Nebenaufgabe: leichte Modelle zuerst, stabile Reihenfolge.
    assert ordered_candidates(primary, fallbacks, task="auxiliary") == [
        "gemini-3.5-flash-lite", "gemini-flash-lite-latest",
        primary, "backup-model",
    ]
    # Gesperrte Modelle werden uebersprungen; alle gesperrt -> erster bleibt.
    assert ordered_candidates(
        primary, fallbacks, task="auxiliary",
        is_cooled=lambda m: "lite" in m,
    ) == [primary, "backup-model"]
    assert ordered_candidates(
        primary, fallbacks, task="auxiliary",
        is_cooled=lambda m: True,
    ) == ["gemini-3.5-flash-lite"]


# ---------------------------------------------------------------------------
# Client-Routing (echter HTTP-Mock, kein Cloud-Zugriff)
# ---------------------------------------------------------------------------
def test_client_routes_auxiliary_to_light_model_and_main_stays_primary():
    server = _MockLLM({
        "main-model": _json_reply("haupt"),
        "gemini-3.5-flash-lite": _json_reply("lite"),
        "gemini-flash-lite-latest": _json_reply("lite2"),
    })
    try:
        client = LMStudioClient(
            server.base_url, "main-model", api_key="test",
            model_fallbacks="gemini-3.5-flash-lite,gemini-flash-lite-latest",
        )
        msgs = [{"role": "user", "content": "hallo"}]

        assert client.chat(msgs, task="auxiliary") == "lite"
        assert server.requests == ["gemini-3.5-flash-lite"]

        assert client.chat(msgs) == "haupt"
        assert server.requests[-1] == "main-model"

        server.requests.clear()
        assert client.chat_with_reasoning(msgs, task="summary")[0] == "lite"
        assert server.requests == ["gemini-3.5-flash-lite"]

        server.requests.clear()
        final, _thought = client.chat_stream(msgs, task="auxiliary")
        assert final == "lite"
        assert server.requests == ["gemini-3.5-flash-lite"]

        # Sind beide leichten Modelle kurz gesperrt, nimmt auxiliary das Hauptmodell.
        server.requests.clear()
        client._dead_until["gemini-3.5-flash-lite"] = time.time() + 120
        client._dead_until["gemini-flash-lite-latest"] = time.time() + 120
        assert client.chat(msgs, task="auxiliary") == "haupt"
        assert server.requests == ["main-model"]
    finally:
        server.close()


def test_client_auxiliary_day_quota_falls_back_to_main_and_cools_lite():
    server = _MockLLM({
        "main-model": _json_reply("haupt"),
        "gemini-3.5-flash-lite": _quota_reply,
    })
    try:
        client = LMStudioClient(
            server.base_url, "main-model", api_key="test",
            model_fallbacks="gemini-3.5-flash-lite",
        )
        msgs = [{"role": "user", "content": "hallo"}]
        assert client.chat(msgs, task="auxiliary") == "haupt"
        assert server.requests == ["gemini-3.5-flash-lite", "main-model"]
        # Leichtes Modell ist fuer heute als tot markiert -> direkt Hauptmodell.
        server.requests.clear()
        assert client.chat(msgs, task="auxiliary") == "haupt"
        assert server.requests == ["main-model"]
    finally:
        server.close()


def test_client_auxiliary_day_quota_stream_falls_back_to_main():
    server = _MockLLM({
        "main-model": _json_reply("haupt"),
        "gemini-3.5-flash-lite": _quota_reply,
    })
    try:
        client = LMStudioClient(
            server.base_url, "main-model", api_key="test",
            model_fallbacks="gemini-3.5-flash-lite",
        )
        msgs = [{"role": "user", "content": "hallo"}]
        final, thought = client.chat_stream(msgs, task="auxiliary")
        assert final == "haupt" and thought == ""
        assert server.requests == ["gemini-3.5-flash-lite", "main-model"]
        server.requests.clear()
        assert client.chat_stream(msgs, task="auxiliary")[0] == "haupt"
        assert server.requests == ["main-model"]
    finally:
        server.close()


def test_client_auxiliary_without_light_fallback_keeps_primary():
    server = _MockLLM({"main-model": _json_reply("haupt")})
    try:
        client = LMStudioClient(
            server.base_url, "main-model", api_key="test",
            model_fallbacks="backup-model",
        )
        assert client.chat([{"role": "user", "content": "hallo"}],
                           task="auxiliary") == "haupt"
        assert server.requests == ["main-model"]
    finally:
        server.close()


# ---------------------------------------------------------------------------
# Agent: Zusammenfassung ist Nebenaufgabe, alte Fake-Clients bleiben kompatibel
# ---------------------------------------------------------------------------
def test_agent_summary_requests_auxiliary_task_and_accepts_legacy_client():
    from jarvis.ai.agent import Agent

    class _TaskClient:
        def __init__(self):
            self.calls = []

        def chat(self, messages, max_tokens=None, task="main"):
            self.calls.append((max_tokens, task))
            return "Kurzfassung"

    class _LegacyClient:
        def chat(self, messages, max_tokens=None):
            return "Altfassung"

    agent = Agent.__new__(Agent)
    turns = [{"role": "user", "content": "Auto ist blau"},
             {"role": "assistant", "content": "Notiert."}]

    task_client = _TaskClient()
    agent.client = task_client
    assert agent._summarize(turns) == "Kurzfassung"
    assert task_client.calls == [(200, "auxiliary")]

    agent.client = _LegacyClient()
    assert agent._summarize(turns) == "Altfassung"


# ---------------------------------------------------------------------------
# Vision-Screenshot: Skalierungs-Hinweis (Bild- vs. Bildschirmpixel)
# ---------------------------------------------------------------------------
def test_vision_coordinate_note_contains_scale_and_skips_unscaled():
    from jarvis.tools.screen_tools import _vision_coordinate_note

    note = _vision_coordinate_note((1920, 1080), (1152, 648))
    assert "1920x1080" in note
    assert "1152x648" in note
    assert "1.67" in note
    assert "Bildschirm-Pixeln" in note
    assert _vision_coordinate_note((800, 600), (800, 600)) == ""
    assert _vision_coordinate_note(None, (800, 600)) == ""


def test_capture_for_vision_adds_scale_note_only_when_resized(monkeypatch):
    import os

    import jarvis.config.settings as settings_mod
    from jarvis.tools import screen_tools

    monkeypatch.setattr(
        settings_mod.Settings, "load",
        staticmethod(lambda: SimpleNamespace(is_local_mode=False)),
    )

    big = Image.new("RGB", (1920, 1080), (20, 30, 40))
    monkeypatch.setattr(screen_tools, "grab_screen_image",
                        lambda monitor=None: big.copy())
    ok, msg = screen_tools.capture_for_vision("Was ist zu sehen?", None)
    assert ok and msg.startswith("[VISION_IMAGE] ")
    first, _, rest = msg.partition("\n")
    path = first[len("[VISION_IMAGE] "):].strip()
    try:
        assert "Was ist zu sehen?" in rest
        assert "1920x1080" in rest and "1152x648" in rest
        assert "Klick-Koordinaten" in rest and "Bildschirm-Pixeln" in rest
        with Image.open(path) as saved:
            assert saved.size == (1152, 648)
    finally:
        if os.path.exists(path):
            os.remove(path)

    small = Image.new("RGB", (800, 600), (20, 30, 40))
    monkeypatch.setattr(screen_tools, "grab_screen_image",
                        lambda monitor=None: small.copy())
    ok, msg2 = screen_tools.capture_for_vision("Kurz ansehen", None)
    assert ok
    first2, _, rest2 = msg2.partition("\n")
    path2 = first2[len("[VISION_IMAGE] "):].strip()
    try:
        assert "Kurz ansehen" in rest2
        assert "verkleinert" not in rest2
    finally:
        if os.path.exists(path2):
            os.remove(path2)

    # Monitor-Ausschnitt: Skalierungshinweis waere ohne Monitor-Offset falsch.
    monkeypatch.setattr(screen_tools, "grab_screen_image",
                        lambda monitor=None: big.copy())
    ok, msg3 = screen_tools.capture_for_vision("Monitor zwei", "2")
    assert ok
    first3, _, rest3 = msg3.partition("\n")
    path3 = first3[len("[VISION_IMAGE] "):].strip()
    try:
        assert "Monitor zwei" in rest3
        assert "Klick-Koordinaten" not in rest3
    finally:
        if os.path.exists(path3):
            os.remove(path3)
