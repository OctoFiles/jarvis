"""Tests fuer Token-Logging (API-usage + Antwortzeit) im LLM-Client."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from jarvis.ai import lm_studio_client as lmc
from jarvis.ai.lm_studio_client import LMStudioClient


class _Recorder:
    def __init__(self):
        self.lines: list[str] = []

    def _add(self, msg, *args):
        try:
            self.lines.append(msg % args if args else str(msg))
        except Exception:
            self.lines.append(str(msg))

    def info(self, msg, *args):
        self._add(msg, *args)

    def warning(self, msg, *args):
        self._add(msg, *args)

    def error(self, msg, *args):
        self._add(msg, *args)

    def exception(self, msg, *args):
        self._add(msg, *args)

    def debug(self, msg, *args):
        self._add(msg, *args)


class _Server:
    def __init__(self, handler):
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length", 0) or 0)
                try:
                    payload = json.loads(self.rfile.read(length) or b"{}")
                except Exception:
                    payload = {}
                outer.requests.append(payload)
                handler(self, payload)

            def log_message(self, *args):
                return None

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"
        self._thread = threading.Thread(
            target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _send_json(req, status, body):
    raw = json.dumps(body).encode("utf-8")
    req.send_response(status)
    req.send_header("Content-Type", "application/json")
    req.send_header("Content-Length", str(len(raw)))
    req.end_headers()
    req.wfile.write(raw)
    req.wfile.flush()


def _send_sse(req, chunks):
    req.send_response(200)
    req.send_header("Content-Type", "text/event-stream")
    req.end_headers()
    for item in chunks:
        req.wfile.write(
            b"data: " + json.dumps(item, ensure_ascii=False).encode("utf-8") + b"\n\n")
        req.wfile.flush()
    req.wfile.write(b"data: [DONE]\n\n")
    req.wfile.flush()


@pytest.fixture
def recorder(monkeypatch):
    rec = _Recorder()
    monkeypatch.setattr(lmc, "log", rec)
    return rec


def _usage_lines(rec):
    return [line for line in rec.lines if line.startswith("LLM-Nutzung:")]


def test_non_streaming_logs_usage_and_duration(recorder):
    def handler(req, payload):
        _send_json(req, 200, {
            "choices": [{"message": {"content": "Hallo"}}],
            "usage": {
                "prompt_tokens": 120,
                "completion_tokens": 7,
                "total_tokens": 127,
                "prompt_tokens_details": {"cached_tokens": 40},
            },
        })

    server = _Server(handler)
    try:
        client = LMStudioClient(server.base_url, "testmodell", api_key="test")
        final, _thought = client.chat_with_reasoning(
            [{"role": "user", "content": "hi"}])
        assert final == "Hallo"
    finally:
        server.close()

    lines = _usage_lines(recorder)
    assert len(lines) == 1, lines
    line = lines[0]
    assert "modell=testmodell" in line, line
    assert "prompt_tokens=120" in line, line
    assert "antwort_tokens=7" in line, line
    assert "gesamt_tokens=127" in line, line
    assert "cached_tokens=40" in line, line
    assert "modus=api" in line, line
    assert "dauer_s=" in line, line
    assert "dauer_s=unbekannt" not in line, line


def test_streaming_requests_usage_and_logs_usage_chunk(recorder):
    def handler(req, payload):
        _send_sse(req, [
            {"choices": [{"delta": {"content": "Hallo "}}]},
            {"choices": [{"delta": {"content": "Welt"}}]},
            {"choices": [], "usage": {
                "prompt_tokens": 80, "completion_tokens": 3,
                "total_tokens": 83}},
        ])

    server = _Server(handler)
    try:
        client = LMStudioClient(server.base_url, "testmodell", api_key="test")
        final, _thought = client.chat_stream(
            [{"role": "user", "content": "hi"}])
        assert final == "Hallo Welt"
        assert server.requests[0].get("stream_options") == {
            "include_usage": True}
    finally:
        server.close()

    lines = _usage_lines(recorder)
    assert len(lines) == 1, lines
    line = lines[0]
    assert "prompt_tokens=80" in line, line
    assert "antwort_tokens=3" in line, line
    assert "gesamt_tokens=83" in line, line
    assert "cached_tokens=unbekannt" in line, line
    assert "modus=stream" in line, line
    assert "dauer_s=" in line, line


def test_streaming_without_usage_still_logs_duration(recorder):
    def handler(req, payload):
        _send_sse(req, [{"choices": [{"delta": {"content": "Ok"}}]}])

    server = _Server(handler)
    try:
        client = LMStudioClient(server.base_url, "testmodell", api_key="test")
        final, _thought = client.chat_stream(
            [{"role": "user", "content": "hi"}])
        assert final == "Ok"
    finally:
        server.close()

    lines = _usage_lines(recorder)
    assert len(lines) == 1, lines
    assert "prompt_tokens=unbekannt" in lines[0], lines[0]
    assert "antwort_tokens=unbekannt" in lines[0], lines[0]
    assert "dauer_s=" in lines[0], lines[0]
    assert "modus=stream" in lines[0], lines[0]


def test_endpoint_rejecting_stream_options_is_retried_without_it(recorder):
    def handler(req, payload):
        if "stream_options" in payload:
            _send_json(req, 400, {"error": {"message": "unknown field"}})
            return
        _send_sse(req, [
            {"choices": [{"delta": {"content": "Ohne Option"}}]},
            {"choices": [], "usage": {
                "prompt_tokens": 10, "completion_tokens": 2,
                "total_tokens": 12}},
        ])

    server = _Server(handler)
    try:
        client = LMStudioClient(server.base_url, "testmodell", api_key="test")
        final, _thought = client.chat_stream(
            [{"role": "user", "content": "hi"}])
        assert final == "Ohne Option"
        assert len(server.requests) == 2
        assert "stream_options" in server.requests[0]
        assert "stream_options" not in server.requests[1]

        # Folgeanfrage laesst stream_options gleich weg.
        final2, _ = client.chat_stream([{"role": "user", "content": "nochmal"}])
        assert final2 == "Ohne Option"
        assert len(server.requests) == 3
        assert "stream_options" not in server.requests[2]
    finally:
        server.close()

    lines = _usage_lines(recorder)
    assert len(lines) == 2, lines
    assert all("prompt_tokens=10" in line for line in lines), lines
