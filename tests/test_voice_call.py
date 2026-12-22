"""Unit-Test fuer den Live-Anruf (/ws/call) ohne Handy und ohne echtes Mikrofon."""
from __future__ import annotations

import io
import json
import queue
import sys
import threading
import time
import wave
from types import SimpleNamespace

import numpy as np


class _Signal:
    def __init__(self):
        self._slots = []
        self._lock = threading.Lock()

    def connect(self, slot, *_args):
        with self._lock:
            self._slots.append(slot)

    def disconnect(self, slot):
        with self._lock:
            self._slots = [s for s in self._slots if s is not slot]

    def emit(self, *args):
        with self._lock:
            slots = list(self._slots)
        for slot in slots:
            slot(*args)


class _FakeAgent:
    def __init__(self, on_submit=None):
        self.is_busy = False
        self.reply_ready = _Signal()
        self.error_occurred = _Signal()
        self.submitted = []
        self.on_submit = on_submit

    def submit(self, text, source="gui", **kwargs):
        self.submitted.append((text, source))
        self.is_busy = True

        def finish():
            if self.on_submit:
                self.on_submit()
            self.is_busy = False
            self.reply_ready.emit("Antwort auf " + text)

        threading.Timer(0.01, finish).start()


class _FakeTTS:
    def __init__(self):
        self.stop_calls = 0

    def stop(self):
        self.stop_calls += 1


class _FakeTranscriber:
    def __init__(self, text="Wie geht es dir?"):
        self.calls = []
        self.text = text

    def transcribe(self, audio, language="de"):
        self.calls.append((len(audio), language))
        return self.text


class _FakeWs:
    def __init__(self):
        self.incoming = queue.Queue()
        self.sent = []
        self.sent_lock = threading.Lock()
        self.closed = False

    def receive(self):
        item = self.incoming.get()
        return None if item is None else item

    def send(self, data):
        with self.sent_lock:
            self.sent.append(data)

    def close(self):
        self.closed = True
        self.incoming.put(None)


def _wav_bytes(seconds: float = 0.2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        frames = int(16000 * seconds)
        wav.writeframes(b"\x00\x00" * frames)
    return buf.getvalue()


def _pcm_chunk(amplitude: float, seconds: float = 0.04) -> bytes:
    n = int(16000 * seconds)
    t = np.arange(n, dtype=np.float32) / 16000.0
    samples = (np.sin(2 * np.pi * 440 * t) * amplitude * 32767).astype("<i2")
    return samples.tobytes()


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_voice_call_turn_and_cleanup():
    sys.path.insert(0, ".")
    from jarvis.bridge.voice_call import VoiceCallSession

    ws = _FakeWs()
    agent = _FakeAgent()
    tts = _FakeTTS()
    transcriber = _FakeTranscriber()
    bridge = SimpleNamespace(
        agent=agent,
        window=SimpleNamespace(tts=tts, transcriber=transcriber,
                               _call_active=False),
        settings=SimpleNamespace(tts_enabled=True, stt_language="de"),
        _call_active=False,
        messages=[],
        _log_web_message=lambda who, text: bridge.messages.append((who, text)),
        _emit=lambda typ, **fields: bridge.messages.append((typ, fields)),
    )
    wav = _wav_bytes(0.2)
    session = VoiceCallSession(
        bridge, ws, tts_synth=lambda text, path: open(path, "wb").write(wav) and True
    )
    thread = threading.Thread(target=session.run, daemon=True)
    thread.start()

    assert _wait_for(lambda: any(isinstance(x, str) and '"ready"' in x
                                 for x in ws.sent))
    assert bridge._call_active is True
    ws.incoming.put(json.dumps({"type": "start"}))
    for _ in range(12):  # 0,48 s Sprache
        ws.incoming.put(_pcm_chunk(0.25))
    for _ in range(28):  # 1,12 s Stille -> Ende der Aeusserung
        ws.incoming.put(_pcm_chunk(0.0))

    ok = _wait_for(lambda: any(
        isinstance(x, str) and '"audio_end"' in x for x in ws.sent), timeout=6.0)
    assert ok, ws.sent
    text_msgs = [json.loads(x) for x in ws.sent if isinstance(x, str)]
    kinds = [m.get("type") for m in text_msgs]
    assert "transcript" in kinds, kinds
    assert "reply" in kinds, kinds
    assert "audio_start" in kinds and "audio_end" in kinds, kinds
    transcript = next(m for m in text_msgs if m.get("type") == "transcript")
    reply = next(m for m in text_msgs if m.get("type") == "reply")
    assert transcript["text"] == "Wie geht es dir?"
    assert reply["text"] == "Antwort auf Wie geht es dir?"
    assert any(isinstance(x, bytes) and len(x) > 100 for x in ws.sent)
    assert agent.submitted and agent.submitted[0][1] == "call"
    assert transcriber.calls and transcriber.calls[0][1] == "de"
    assert any(who == "DU" for who, _ in bridge.messages)

    ws.incoming.put(json.dumps({"type": "interrupt"}))
    assert _wait_for(lambda: any(
        isinstance(x, str) and '"audio_stop"' in x for x in ws.sent))
    assert tts.stop_calls >= 1

    ws.incoming.put(json.dumps({"type": "stop"}))
    thread.join(timeout=4.0)
    assert not thread.is_alive()
    assert session._closed.is_set()
    assert bridge._call_active is False
    assert bridge.window._call_active is False


def _make_call(transcriber, agent=None, greeting="", hub=None):
    sys.path.insert(0, ".")
    from jarvis.bridge.voice_call import VoiceCallSession

    ws = _FakeWs()
    agent = agent or _FakeAgent()
    tts = _FakeTTS()
    bridge = SimpleNamespace(
        agent=agent,
        window=SimpleNamespace(tts=tts, transcriber=transcriber,
                               _call_active=False),
        settings=SimpleNamespace(tts_enabled=True, stt_language="de"),
        _call_active=False,
        messages=[],
        _log_web_message=lambda who, text: bridge.messages.append((who, text)),
        _emit=lambda typ, **fields: bridge.messages.append((typ, fields)),
    )
    if hub is not None:
        bridge._call_hub = hub
    wav = _wav_bytes(0.2)
    session = VoiceCallSession(
        bridge, ws, tts_synth=lambda text, path: open(path, "wb").write(wav) and True,
        greeting=greeting,
    )
    thread = threading.Thread(target=session.run, daemon=True)
    thread.start()
    assert _wait_for(lambda: any(isinstance(x, str) and '"ready"' in x
                                 for x in ws.sent))
    return ws, session, thread, agent, bridge


def _say(ws, text, transcriber):
    transcriber.text = text
    ws.incoming.put(json.dumps({"type": "start"}))
    for _ in range(12):
        ws.incoming.put(_pcm_chunk(0.25))
    for _ in range(28):
        ws.incoming.put(_pcm_chunk(0.0))


def test_voice_call_hangup_phrase():
    sys.path.insert(0, ".")
    from jarvis.bridge.voice_call import VoiceCallSession

    transcriber = _FakeTranscriber()
    ws, session, thread, agent, bridge = _make_call(transcriber)
    _say(ws, "Okay, dann leg mal auf.", transcriber)
    assert _wait_for(lambda: any(
        isinstance(x, str) and '"type": "ended"' in x and '"by": "user"' in x
        for x in ws.sent), timeout=6.0), ws.sent
    thread.join(timeout=4.0)
    assert not thread.is_alive()
    msgs = [json.loads(x) for x in ws.sent if isinstance(x, str)]
    replies = [m for m in msgs if m.get("type") == "reply"]
    assert replies and "lege auf" in replies[0]["text"], msgs
    assert agent.submitted == [], agent.submitted
    assert any(m.get("type") == "audio_end" for m in msgs), msgs
    assert session._closed.is_set()
    assert bridge._call_active is False
    assert VoiceCallSession._is_hangup_phrase("kannst du bitte auflegen?")
    assert VoiceCallSession._is_hangup_phrase("Beende den Anruf")
    assert not VoiceCallSession._is_hangup_phrase("Wie spaet ist es?")


def test_voice_call_tool_hangup():
    sys.path.insert(0, ".")
    from jarvis.bridge.call_hub import CallHub
    from jarvis.bridge.voice_call import VoiceCallSession

    hub = CallHub(SimpleNamespace(call_auto_enabled=True,
                                  call_auto_silent=False,
                                  call_auto_cooldown_minutes=0))
    agent = _FakeAgent(on_submit=lambda: hub.request_hangup())
    transcriber = _FakeTranscriber("Mach bitte Schluss fuer heute.")
    ws, session, thread, agent, bridge = _make_call(transcriber, agent=agent, hub=hub)
    assert hub.has_session()
    _say(ws, "Mach bitte Schluss fuer heute.", transcriber)
    assert _wait_for(lambda: any(
        isinstance(x, str) and '"type": "ended"' in x and '"by": "jarvis"' in x
        for x in ws.sent), timeout=6.0), ws.sent
    thread.join(timeout=4.0)
    assert not thread.is_alive()
    assert not hub.has_session()
    msgs = [json.loads(x) for x in ws.sent if isinstance(x, str)]
    assert any(m.get("type") == "reply" and "Antwort auf" in m.get("text", "")
               for m in msgs), msgs
    assert len(agent.submitted) == 1 and agent.submitted[0][1] == "call"


def test_incoming_call_greeting():
    sys.path.insert(0, ".")
    from jarvis.bridge.voice_call import VoiceCallSession

    transcriber = _FakeTranscriber()
    ws, session, thread, agent, bridge = _make_call(
        transcriber, greeting="Hallo, hier ist Jarvis. Ich habe ein Problem bemerkt.")
    ws.incoming.put(json.dumps({"type": "start"}))
    assert _wait_for(lambda: any(
        isinstance(x, str) and '"type": "reply"' in x and "Problem bemerkt" in x
        for x in ws.sent), timeout=6.0), ws.sent
    assert _wait_for(lambda: any(
        isinstance(x, str) and '"audio_end"' in x for x in ws.sent), timeout=6.0)
    assert agent.submitted == []
    ws.incoming.put(json.dumps({"type": "stop"}))
    thread.join(timeout=4.0)
    assert not thread.is_alive()
    assert session._closed.is_set()


if __name__ == "__main__":
    test_voice_call_turn_and_cleanup()
    test_voice_call_hangup_phrase()
    test_voice_call_tool_hangup()
    test_incoming_call_greeting()
    print("test_voice_call OK")
