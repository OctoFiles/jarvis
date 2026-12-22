"""Tests fuer Streaming-Haerten des LLM-Clients.

Deckt echte Probleme mit Cloud-Streams ab:
- haengende Streams (kein erster Chunk) brechen nach kurzer Zeit ab,
- automatischer Fallback auf das naechste Modell bei Timeout/429/5xx/leer,
- kein stiller Retry, wenn schon sichtbarer Text gestreamt wurde,
- tool_calls-Deltas werden aus Fragmenten korrekt zusammengesetzt.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from jarvis.ai.lm_studio_client import (
    DEFAULT_STREAM_TIMEOUT,
    LMStudioClient,
    LMStudioError,
)
from jarvis.ai.tool_parser import extract_tool_calls


def _sse_line(delta: dict, extra: dict | None = None) -> bytes:
    obj = {"choices": [{"delta": delta}]}
    if extra:
        obj.update(extra)
    return b"data: " + json.dumps(obj, ensure_ascii=False).encode("utf-8") + b"\n\n"


def _sse_handler(chunks, *, status: int = 200, content: str = "text/event-stream"):
    """Baut einen Handler, der die uebergebenen SSE-Objekte streamt."""
    def handler(req, payload):
        req.send_response(status)
        req.send_header("Content-Type", content)
        req.end_headers()
        for item in chunks:
            if isinstance(item, bytes):
                req.wfile.write(item)
            elif isinstance(item, dict) and "choices" in item:
                req.wfile.write(b"data: " + json.dumps(item, ensure_ascii=False).encode() + b"\n\n")
            else:
                req.wfile.write(_sse_line(item))
            req.wfile.flush()
        req.wfile.write(b"data: [DONE]\n\n")
        req.wfile.flush()
    return handler


def _text_stream(*parts: str):
    return _sse_handler([{"content": part} for part in parts])


def _json_handler(status: int, body: dict):
    def handler(req, payload):
        raw = json.dumps(body).encode("utf-8")
        req.send_response(status)
        req.send_header("Content-Type", "application/json")
        req.send_header("Content-Length", str(len(raw)))
        req.end_headers()
        req.wfile.write(raw)
        req.wfile.flush()
    return handler


def _hang_stream(delay: float = 1.2, *, first_chunk: str | None = None):
    """Schickt Header und schweigt dann (optional nach einem ersten Chunk)."""
    def handler(req, payload):
        req.send_response(200)
        req.send_header("Content-Type", "text/event-stream")
        req.end_headers()
        req.wfile.flush()
        if first_chunk is not None:
            req.wfile.write(_sse_line({"content": first_chunk}))
            req.wfile.flush()
        time.sleep(delay)
        try:
            req.wfile.write(b"data: [DONE]\n\n")
            req.wfile.flush()
        except OSError:
            pass
    return handler


class _MockLLMServer:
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
                handler = outer.handlers.get(model)
                if handler is None:
                    handler = _json_handler(404, {"error": {"message": "unbekanntes Modell"}})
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


def test_stream_timeout_defaults():
    assert 15.0 <= DEFAULT_STREAM_TIMEOUT <= 25.0
    cloud = LMStudioClient("http://127.0.0.1:1234/v1", "modell", api_key="key")
    assert cloud.stream_timeout == DEFAULT_STREAM_TIMEOUT

    # Lokal (llama.cpp) bleibt der allgemeine Timeout, damit ein Kaltstart
    # nicht faelschlich als haengender Stream gilt.
    local = LMStudioClient("http://127.0.0.1:1234/v1", "modell")
    assert local.stream_timeout is None

    explicit = LMStudioClient("http://127.0.0.1:1234/v1", "modell",
                              stream_timeout=0.5)
    assert explicit.stream_timeout == 0.5


def test_hanging_primary_falls_back_once():
    server = _MockLLMServer({
        "primary": _hang_stream(),
        "backup": _text_stream("Hallo ", "vom Backup"),
    })
    try:
        client = LMStudioClient(
            server.base_url, "primary", api_key="test",
            model_fallbacks="backup", stream_timeout=0.3,
        )
        deltas: list[str] = []
        started = time.monotonic()
        final, thought = client.chat_stream(
            [{"role": "user", "content": "hallo"}], on_delta=deltas.append)
        elapsed = time.monotonic() - started

        assert final == "Hallo vom Backup"
        assert deltas == ["Hallo ", "vom Backup"]
        assert thought == ""
        assert elapsed < 1.5
        # Erst haengt primary, dann uebernimmt backup - und zwar nur einmal.
        assert server.requests == ["primary", "backup"]
        # primary wird kurz gemieden, damit der naechste Aufruf nicht wieder
        # 0,3 s (real 20 s) in denselben haengenden Stream laeuft.
        assert client._dead_until["primary"] > time.time()
        assert client._candidate_models("primary") == ["backup"]
    finally:
        server.close()


def test_hanging_stream_error_is_fast_and_clear_without_fallback():
    server = _MockLLMServer({"primary": _hang_stream()})
    try:
        client = LMStudioClient(
            server.base_url, "primary", api_key="test", stream_timeout=0.25,
        )
        started = time.monotonic()
        with pytest.raises(LMStudioError) as excinfo:
            client.chat_stream([{"role": "user", "content": "hallo"}])
        elapsed = time.monotonic() - started

        message = str(excinfo.value)
        assert "Stream-Timeout" in message
        assert "primary" in message
        assert elapsed < 1.5
        assert server.requests == ["primary"]
    finally:
        server.close()


def test_fallback_on_day_quota_and_skip_dead_primary_next_time():
    quota_error = {
        "error": {
            "code": 429,
            "message": "You exceeded your current quota. RESOURCE_EXHAUSTED",
        }
    }
    server = _MockLLMServer({
        "primary": _json_handler(429, quota_error),
        "backup": _text_stream("ok"),
    })
    try:
        client = LMStudioClient(
            server.base_url, "primary", api_key="test",
            model_fallbacks="backup", stream_timeout=0.5,
        )
        assert client.chat_stream([{"role": "user", "content": "eins"}])[0] == "ok"
        assert client.chat_stream([{"role": "user", "content": "zwei"}])[0] == "ok"
        # Beim zweiten Aufruf wird das tote Primaermodell uebersprungen.
        assert server.requests == ["primary", "backup", "backup"]
    finally:
        server.close()


def test_fallback_on_5xx_and_empty_stream():
    server = _MockLLMServer({
        "primary": _json_handler(503, {"error": {"message": "ueberlastet"}}),
        "backup": _sse_handler([]),  # sauberer Stream ohne jeden Inhalt
        "third": _text_stream("Antwort vom dritten Modell"),
    })
    try:
        client = LMStudioClient(
            server.base_url, "primary", api_key="test",
            model_fallbacks="backup,third", stream_timeout=0.5,
        )
        final, _ = client.chat_stream([{"role": "user", "content": "hallo"}])
        assert final == "Antwort vom dritten Modell"
        assert server.requests == ["primary", "backup", "third"]
    finally:
        server.close()


def test_partial_stream_timeout_does_not_retry_or_duplicate():
    server = _MockLLMServer({
        "primary": _hang_stream(first_chunk="Anfang "),
        "backup": _text_stream("Backup"),
    })
    try:
        client = LMStudioClient(
            server.base_url, "primary", api_key="test",
            model_fallbacks="backup", stream_timeout=0.25,
        )
        deltas: list[str] = []
        with pytest.raises(LMStudioError) as excinfo:
            client.chat_stream(
                [{"role": "user", "content": "hallo"}], on_delta=deltas.append)

        assert "mitten im Stream" in str(excinfo.value)
        assert deltas == ["Anfang "]
        # Kein stiller Modellwechsel nach bereits sichtbarem Text.
        assert server.requests == ["primary"]
    finally:
        server.close()


def test_streaming_tool_call_fragments_are_assembled():
    chunks = [
        {"choices": [{"delta": {
            "reasoning_content": "Erst ", "extra_content": {"google": {}},
        }}]},
        {"choices": [{"delta": {"reasoning_content": "denken."}}]},
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "call_1", "type": "function",
            "function": {"name": "write_", "arguments": "{\"path\":\"a"},
        }]}}]},
        {"choices": [{"delta": {"tool_calls": [{
            "index": 0, "id": "call_1",
            "function": {"name": "file", "arguments": "x\"}"},
        }]}}]},
        {"choices": [{"delta": {"tool_calls": [{
            "index": 1, "id": "call_2", "type": "function",
            "function": {"name": "open_path", "arguments": "{\"path\":"},
        }]}}]},
        {"choices": [{"delta": {"tool_calls": [{
            "index": 1, "function": {"arguments": "\"b\"}"},
        }]}}]},
    ]
    server = _MockLLMServer({"primary": _sse_handler(chunks)})
    try:
        client = LMStudioClient(server.base_url, "primary", api_key="test")
        deltas: list[str] = []
        thoughts: list[str] = []
        final, thought = client.chat_stream(
            [{"role": "user", "content": "mach was"}],
            on_delta=deltas.append, on_thought=thoughts.append,
        )

        # Tool-JSON wird nicht als sichtbarer Text gestreamt.
        assert deltas == []
        assert thought == "Erst denken."
        assert thoughts == ["Erst ", "denken."]
        calls, display = extract_tool_calls(final)
        assert display == ""
        assert calls == [
            {"tool": "write_file", "arguments": {"path": "ax"}},
            {"tool": "open_path", "arguments": {"path": "b"}},
        ]
        assert server.requests == ["primary"]
    finally:
        server.close()
