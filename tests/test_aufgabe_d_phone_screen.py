"""Aufgabe D: Handy-Bildschirm im Anruf in der Desktop-App anzeigen.

Testet den In-Memory-Puffer, Autorisierung, Beenden/Aufraeumen, die
VoiceCallSession-Anbindung sowie die Einbindung der Desktop-UI.
Lauf:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python tests/test_aufgabe_d_phone_screen.py
Alle Schreibvorgaenge laufen im Temp-Root.
"""
from __future__ import annotations

import base64
import io
import json
import os
import queue
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import mock

ROOT = tempfile.mkdtemp(prefix="jarvis_aufgabe_d_")
os.environ["JARVIS_ROOT"] = ROOT
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["JARVIS_NO_CONFIG_WRITE"] = "1"
sys.path.insert(0, ".")

from PIL import Image

from jarvis.bridge.phone_screen import PhoneScreenBuffer
from jarvis.bridge.screen_stream import pack_frame
from jarvis.bridge.call_hub import CallHub


def _make_jpeg(color=(40, 90, 140), size=(320, 180)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG", quality=65)
    data = buf.getvalue()
    assert len(data) >= 200 and data[:2] == b"\xff\xd8", len(data)
    return data


JPEG_A = _make_jpeg((40, 90, 140))
JPEG_B = _make_jpeg((180, 80, 30), size=(280, 160))
JPEG_C = _make_jpeg((30, 160, 80), size=(300, 170))


def test_phone_screen_buffer_authorization_and_cleanup():
    buf = PhoneScreenBuffer()
    owner = object()
    attacker = object()

    # Ohne gebundene Sitzung wird nichts angenommen.
    assert buf.start(owner) is False
    assert buf.publish(owner, JPEG_A) is False
    assert buf.snapshot()["active"] is False
    assert buf.snapshot()["has_frame"] is False

    buf.bind_session(owner)
    q = buf.subscribe()

    # Nur die gebundene (authentifizierte) Sitzung darf starten/senden/stoppen.
    assert buf.start(attacker) is False
    assert buf.snapshot()["active"] is False
    assert buf.start(owner) is True
    ev = q.get(timeout=1.0)
    assert ev == {"kind": "state", "active": True}, ev

    assert buf.publish(attacker, JPEG_A) is False
    assert buf.snapshot()["has_frame"] is False
    # Ungueltige Bilder werden verworfen, ohne den Zustand zu aendern.
    assert buf.publish(owner, b"kein jpeg") is False
    assert buf.publish(owner, JPEG_A[:100]) is False
    huge = JPEG_A + b"x" * (PhoneScreenBuffer.MAX_FRAME_BYTES + 1)
    assert buf.publish(owner, huge) is False
    assert buf.snapshot()["has_frame"] is False

    assert buf.publish(owner, JPEG_A) is True
    snap = buf.snapshot(include_frame=True)
    assert snap["active"] is True and snap["has_frame"] is True
    assert snap["seq"] == 1 and snap["bytes"] == len(JPEG_A)
    assert snap["frame"] == JPEG_A
    ev = q.get(timeout=1.0)
    assert ev["kind"] == "frame" and ev["seq"] == 1 and ev["frame"] == JPEG_A
    assert buf.frame_if_active() == JPEG_A

    # Letztes gueltiges Bild bleibt bei einem ungueltigen Frame erhalten.
    assert buf.publish(owner, b"\xff\xd8kaputt") is False
    assert buf.snapshot(include_frame=True)["frame"] == JPEG_A
    assert buf.snapshot()["seq"] == 1
    assert q.empty()

    assert buf.publish(owner, JPEG_B) is True
    snap = buf.snapshot(include_frame=True)
    assert snap["seq"] == 2 and snap["frame"] == JPEG_B
    ev = q.get(timeout=1.0)
    assert ev["kind"] == "frame" and ev["seq"] == 2 and ev["frame"] == JPEG_B

    # Veralteter Frame liefert keine Bildanalyse mehr.
    buf._ts -= 10.0  # noqa: SLF001 - Test der Altersgrenze
    assert buf.frame_if_active(max_age=4.5) is None
    buf._ts = time.monotonic()  # noqa: SLF001

    # Fremde Sitzung darf nicht stoppen; gebundene Sitzung schon.
    assert buf.stop(attacker) is False
    assert buf.snapshot()["active"] is True
    assert buf.stop(owner) is True
    snap = buf.snapshot(include_frame=True)
    assert snap["active"] is False and snap["has_frame"] is False
    assert snap["seq"] == 0 and snap["frame"] is None and snap["bytes"] == 0
    assert buf.frame_if_active() is None
    ev = q.get(timeout=1.0)
    assert ev == {"kind": "state", "active": False}, ev

    # Ein spaet eintreffender Frame nach dem Stopp startet die Freigabe nicht neu.
    assert buf.publish(owner, JPEG_A) is False
    assert buf.snapshot()["active"] is False
    assert buf.snapshot()["has_frame"] is False

    # Neustart + Wechsel der Sitzung leert den Puffer und entzieht dem alten
    # Besitzer die Rechte.
    assert buf.start(owner) is True
    assert q.get(timeout=1.0) == {"kind": "state", "active": True}
    assert buf.publish(owner, JPEG_A) is True
    ev = q.get(timeout=1.0)
    assert ev["kind"] == "frame" and ev["frame"] == JPEG_A
    new_owner = object()
    buf.bind_session(new_owner)
    snap = buf.snapshot(include_frame=True)
    assert snap["active"] is False and snap["frame"] is None
    ev = q.get(timeout=1.0)
    assert ev == {"kind": "state", "active": False}, ev
    assert buf.start(owner) is False
    assert buf.publish(owner, JPEG_A) is False
    assert buf.start(new_owner) is True
    assert buf.publish(new_owner, JPEG_C) is True
    assert buf.snapshot(include_frame=True)["frame"] == JPEG_C
    assert buf.unbind_session(owner) is False  # alte Sitzung raeumt neue nicht ab
    assert buf.snapshot(include_frame=True)["frame"] == JPEG_C
    assert buf.unbind_session(new_owner) is True
    snap = buf.snapshot(include_frame=True)
    assert snap["active"] is False and snap["frame"] is None and snap["owner_bound"] is False

    # Admin-Stopp (Desktop-Knopf ohne Sitzung) leert ebenfalls.
    other = object()
    buf.bind_session(other)
    assert buf.start(other) is True and buf.publish(other, JPEG_A) is True
    assert buf.stop() is True
    assert buf.snapshot()["active"] is False and buf.snapshot()["has_frame"] is False
    q2 = buf.subscribe()
    buf.unsubscribe(q2)
    buf.reset()
    assert buf.snapshot()["owner_bound"] is False
    print("PhoneScreenBuffer OK")


class _Signal:
    def __init__(self):
        self._slots = []

    def connect(self, slot, *_args):
        self._slots.append(slot)

    def disconnect(self, slot):
        self._slots = [s for s in self._slots if s is not slot]

    def emit(self, *_args):
        for slot in list(self._slots):
            slot(*_args)


class _FakeAgent:
    def __init__(self):
        self.is_busy = False
        self.reply_ready = _Signal()
        self.error_occurred = _Signal()
        self.submitted = []
        self._vision_ok = False

    def submit(self, text, source="gui", **kwargs):
        self.submitted.append((text, source, kwargs))


class _FakeWs:
    def __init__(self):
        self.incoming = queue.Queue()
        self.sent = []
        self.lock = threading.Lock()

    def receive(self):
        item = self.incoming.get()
        return None if item is None else item

    def send(self, data):
        with self.lock:
            self.sent.append(data)

    def close(self):
        self.incoming.put(None)

    def json_msgs(self):
        with self.lock:
            return [json.loads(x) for x in self.sent if isinstance(x, str)]


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_voice_call_session_binds_screen_and_clears_on_stop_and_close():
    from jarvis.bridge.voice_call import VoiceCallSession

    buf = PhoneScreenBuffer()
    hub = CallHub(SimpleNamespace(call_auto_enabled=True,
                                  call_auto_silent=False,
                                  call_auto_cooldown_minutes=0))
    ws = _FakeWs()
    agent = _FakeAgent()
    bridge = SimpleNamespace(
        agent=agent,
        window=SimpleNamespace(tts=None, transcriber=None, _call_active=False),
        settings=SimpleNamespace(tts_enabled=False, stt_language="de"),
        _call_active=False,
        _call_hub=hub,
        _phone_screen=buf,
        messages=[],
        _log_web_message=lambda who, text: bridge.messages.append((who, text)),
        _emit=lambda typ, **fields: bridge.messages.append((typ, fields)),
    )
    session = VoiceCallSession(bridge, ws, screen_authorized=True)
    thread = threading.Thread(target=session.run, daemon=True)
    thread.start()
    assert _wait_for(lambda: any(m.get("type") == "ready" for m in ws.json_msgs()))
    assert buf.is_owner(session), "Anruf-Sitzung muss den Puffer besitzen"
    assert hub.current_session() is session

    q = buf.subscribe()
    # Freigabe starten.
    ws.incoming.put(json.dumps({"type": "phone_screen_start"}))
    assert _wait_for(lambda: buf.snapshot()["active"] is True)
    assert _wait_for(lambda: any(
        m.get("type") == "phone_screen_state" and m.get("active") is True
        for m in ws.json_msgs()))
    ev = q.get(timeout=1.0)
    assert ev == {"kind": "state", "active": True}, ev

    # Frame kommt von der authentifizierten Sitzung an.
    b64 = base64.b64encode(JPEG_A).decode("ascii")
    ws.incoming.put(json.dumps({"type": "phone_screen_frame", "data": b64}))
    assert _wait_for(lambda: buf.snapshot()["has_frame"] is True)
    assert session._current_screen_frame() == JPEG_A  # noqa: SLF001
    ev = q.get(timeout=1.0)
    assert ev["kind"] == "frame" and ev["frame"] == JPEG_A

    # Unautorisierte Quelle kann nichts einspeisen/ueberschreiben.
    attacker = object()
    assert buf.publish(attacker, JPEG_B) is False
    assert session._current_screen_frame() == JPEG_A  # noqa: SLF001

    # Desktop-Beenden ueber die Sitzung: Puffer leer, Handy wird informiert.
    assert session.stop_phone_screen() is True
    snap = buf.snapshot(include_frame=True)
    assert snap["active"] is False and snap["frame"] is None
    assert session._current_screen_frame() is None  # noqa: SLF001
    assert any(m.get("type") == "phone_screen_state" and m.get("active") is False
               for m in ws.json_msgs())
    ev = q.get(timeout=1.0)
    assert ev == {"kind": "state", "active": False}, ev

    # Erneutes Teilen, danach Anruf-Ende (WS stop) -> Puffer wird geleert.
    ws.incoming.put(json.dumps({"type": "phone_screen_start"}))
    assert _wait_for(lambda: buf.snapshot()["active"] is True)
    ws.incoming.put(json.dumps({"type": "phone_screen_frame", "data": b64}))
    assert _wait_for(lambda: buf.snapshot()["has_frame"] is True)
    ws.incoming.put(json.dumps({"type": "stop"}))
    thread.join(timeout=4.0)
    assert not thread.is_alive()
    snap = buf.snapshot(include_frame=True)
    assert snap["active"] is False and snap["frame"] is None
    assert snap["owner_bound"] is False
    assert not hub.has_session()
    assert session._current_screen_frame() is None  # noqa: SLF001
    buf.unsubscribe(q)
    print("VoiceCallSession Bildschirm-Puffer OK")


def test_web_bridge_auth_and_desktop_stop_helper():
    from jarvis.bridge.web_bridge import WebBridge

    # Nur gueltige, nicht abgelaufene Tokens sind zugelassen (ausser Loopback).
    fake = SimpleNamespace(password="geheim",
                           _sessions={"good": time.time() + 60,
                                      "expired": time.time() - 5},
                           _is_loopback=lambda: False)
    assert WebBridge._valid_token(fake, "") is False
    assert WebBridge._valid_token(fake, "falsch") is False
    assert WebBridge._valid_token(fake, "expired") is False
    assert "expired" not in fake._sessions
    assert WebBridge._valid_token(fake, "good") is True
    fake._is_loopback = lambda: True
    assert WebBridge._valid_token(fake, "") is True
    anon = SimpleNamespace(password="", _sessions={}, _is_loopback=lambda: False)
    assert WebBridge._valid_token(anon, "") is True

    # Bildschirmfreigabe verlangt echte Login-Session: kein Loopback-/Leer-
    # passwort-Bypass, nur gueltiges Cookie in _sessions.
    from flask import Flask

    app = Flask(__name__)
    strict = SimpleNamespace(
        password="", _sessions={"good": time.time() + 60,
                                "expired": time.time() - 5},
        _login_lock=threading.Lock(), _is_loopback=lambda: True,
    )
    with app.test_request_context("/", headers={"Cookie": "jarvis_web=good"}):
        assert WebBridge._has_login_session(strict) is True
    with app.test_request_context("/"):
        assert WebBridge._has_login_session(strict) is False
    with app.test_request_context("/", headers={"Cookie": "jarvis_web=falsch"}):
        assert WebBridge._has_login_session(strict) is False
    with app.test_request_context("/", headers={"Cookie": "jarvis_web=expired"}):
        assert WebBridge._has_login_session(strict) is False
    assert "expired" not in strict._sessions
    strict._sessions.clear()
    with app.test_request_context("/", headers={"Cookie": "jarvis_web=good"}):
        assert WebBridge._has_login_session(strict) is False

    # Desktop-Stopp geht ueber die aktive Anruf-Sitzung.
    buf = PhoneScreenBuffer()
    owner = object()
    buf.bind_session(owner)
    assert buf.start(owner) and buf.publish(owner, JPEG_A)
    stopped = []

    def stop_phone_screen():
        stopped.append(True)
        return buf.stop(owner)

    session = SimpleNamespace(stop_phone_screen=stop_phone_screen)
    bridge_like = SimpleNamespace(
        _phone_screen=buf,
        _call_hub=SimpleNamespace(current_session=lambda: session),
    )
    assert WebBridge._stop_phone_screen_from_desktop(bridge_like) is True
    assert stopped == [True]
    assert buf.snapshot()["active"] is False and buf.snapshot()["frame"] is None

    # Ohne Sitzung wird der Puffer trotzdem geleert (idempotent).
    assert buf.start(owner) and buf.publish(owner, JPEG_B)
    bridge_like._call_hub = SimpleNamespace(current_session=lambda: None)
    assert WebBridge._stop_phone_screen_from_desktop(bridge_like) is True
    assert buf.snapshot()["active"] is False and buf.snapshot()["frame"] is None
    print("WebBridge Auth/Stopp-Helfer OK")


def test_voice_call_session_rejects_unauthorized_screen():
    from jarvis.bridge.voice_call import VoiceCallSession

    # Auch wenn eine andere (autorisierte) Sitzung den Puffer gerade haelt:
    # eine nicht angemeldete Sitzung darf weder binden noch einspeisen/lesen
    # noch beim Trennen den Puffer der anderen leeren.
    buf = PhoneScreenBuffer()
    owner = object()
    buf.bind_session(owner)
    assert buf.start(owner) and buf.publish(owner, JPEG_A)
    hub = CallHub(SimpleNamespace(call_auto_enabled=True,
                                  call_auto_silent=False,
                                  call_auto_cooldown_minutes=0))
    ws = _FakeWs()
    bridge = SimpleNamespace(
        agent=_FakeAgent(),
        window=SimpleNamespace(tts=None, transcriber=None, _call_active=False),
        settings=SimpleNamespace(tts_enabled=False, stt_language="de"),
        _call_active=False,
        _call_hub=hub,
        _phone_screen=buf,
        messages=[],
        _log_web_message=lambda who, text: bridge.messages.append((who, text)),
        _emit=lambda typ, **fields: bridge.messages.append((typ, fields)),
    )
    session = VoiceCallSession(bridge, ws, screen_authorized=False)
    thread = threading.Thread(target=session.run, daemon=True)
    thread.start()
    assert _wait_for(lambda: any(m.get("type") == "ready" for m in ws.json_msgs()))
    snap = buf.snapshot(include_frame=True)
    assert snap["owner_bound"] is True and snap["active"] is True
    assert snap["frame"] == JPEG_A
    b64 = base64.b64encode(JPEG_B).decode("ascii")
    ws.incoming.put(json.dumps({"type": "phone_screen_start"}))
    ws.incoming.put(json.dumps({"type": "phone_screen_frame", "data": b64}))
    time.sleep(0.3)
    snap = buf.snapshot(include_frame=True)
    assert snap["active"] is True and snap["frame"] == JPEG_A
    assert session._current_screen_frame() is None  # noqa: SLF001
    assert not any(
        m.get("type") == "phone_screen_state" and m.get("active") is True
        for m in ws.json_msgs())
    ws.incoming.put(json.dumps({"type": "stop"}))
    thread.join(timeout=4.0)
    assert not thread.is_alive()
    snap = buf.snapshot(include_frame=True)
    assert snap["active"] is True and snap["frame"] == JPEG_A
    assert buf.is_owner(owner)
    buf.reset()
    print("Unautorisierte Bildschirmfreigabe abgelehnt OK")


def test_desktop_ui_and_routes_wired():
    index = open("jarvis/bridge/static/index.html", encoding="utf-8").read()
    app_js = open("jarvis/bridge/static/app.js", encoding="utf-8").read()
    css = open("jarvis/bridge/static/style.css", encoding="utf-8").read()
    bridge_src = open("jarvis/bridge/web_bridge.py", encoding="utf-8").read()

    for needle in (
        'id="phoneScreenPanel"',
        'Handy-Bildschirm',
        'id="phoneScreenStop"',
        'Beenden',
        'id="phoneScreenCanvas"',
    ):
        assert needle in index, needle
    for needle in (
        "startPhoneScreenViewer()",
        "startPhoneScreenViewer();",
        '"/ws/phone-screen"',
        '"/api/phone-screen/stop"',
        "phone_screen_state",
        "LatestFramePipeline",
        "decodePhoneViewerFrame",
        "phoneViewerBackCanvas",
        "drawImage(phoneViewerBackCanvas, 0, 0)",
        "hidePhoneScreenPanel()",
        "phoneViewerPipeline.reset()",
    ):
        assert needle in app_js, needle
    for needle in (
        "#phoneScreenPanel",
        ".phone-screen-head",
        "#phoneScreenStop",
        "body.plasma #phoneScreenPanel",
    ):
        assert needle in css, needle

    # Routen sind authentifiziert: /ws/phone-screen mit _valid_token,
    # /api/phone-screen/stop mit _check_auth.
    pos_ws = bridge_src.index('@self._sock.route("/ws/phone-screen")')
    ws_block = bridge_src[pos_ws:pos_ws + 1200]
    assert "_valid_token" in ws_block and "self._phone_screen" in ws_block
    pos_stop = bridge_src.index('@app.route("/api/phone-screen/stop"')
    stop_block = bridge_src[pos_stop:pos_stop + 600]
    assert "_check_auth" in stop_block and "401" in stop_block
    assert "self._phone_screen = PhoneScreenBuffer()" in bridge_src
    assert "ws.binaryType" not in bridge_src  # Server-Seite
    # /ws/call reicht die echte Login-Session an die Anruf-Sitzung weiter.
    pos_call = bridge_src.index('@self._sock.route("/ws/call")')
    call_block = bridge_src[pos_call:pos_call + 1600]
    assert "_has_login_session()" in call_block, call_block[:400]
    assert "screen_authorized=logged_in" in call_block
    print("Desktop-UI und Routen OK")


def test_pack_frame_roundtrip_with_receiver():
    from jarvis.bridge.screen_stream import unpack_frame

    pkt = pack_frame(5, JPEG_A, 123456)
    seq, ts, jpeg = unpack_frame(pkt)
    assert (seq, ts, jpeg) == (5, 123456, JPEG_A)
    print("Frame-Protokoll OK")


if __name__ == "__main__":
    test_phone_screen_buffer_authorization_and_cleanup()
    test_voice_call_session_binds_screen_and_clears_on_stop_and_close()
    test_voice_call_session_rejects_unauthorized_screen()
    test_web_bridge_auth_and_desktop_stop_helper()
    test_desktop_ui_and_routes_wired()
    test_pack_frame_roundtrip_with_receiver()
    print("test_aufgabe_d_phone_screen OK")
