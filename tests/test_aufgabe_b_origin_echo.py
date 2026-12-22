"""Aufgabe B: Herkunft (origin), Halluzinations-/Rauschfilter und Echo-Schutz.

Lauf:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python tests/test_aufgabe_b_origin_echo.py
Alle Schreibvorgaenge laufen ausschliesslich im Temp-Root.
"""
import ast
import json
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import mock

ROOT = tempfile.mkdtemp(prefix="jarvis_aufgabe_b_")
os.environ["JARVIS_ROOT"] = ROOT
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["JARVIS_NO_CONFIG_WRITE"] = "1"
sys.path.insert(0, ".")

import numpy as np
from PySide6.QtCore import QCoreApplication

app = QCoreApplication.instance() or QCoreApplication([])

from jarvis.config.settings import Settings, config_path
from jarvis.voice.hallucination import (
    audio_energy_stats,
    clean_transcript,
    is_echo_text,
    is_low_energy,
    is_typical_hallucination,
    speech_overlap,
)
from jarvis.voice.stt import Transcriber
from jarvis.voice.cloud_stt import transcribe_wav, wav_bytes_from_pcm
from jarvis.ai.agent import Agent, _internal_message, _origin_for
from jarvis.ai.lm_studio_client import LMStudioClient

print("Temp-Root:", ROOT, "Config:", config_path())


# ---------------------------------------------------------------------------
# 1) Stille/Rauschen und typische Whisper-Floskeln
# ---------------------------------------------------------------------------
silence = np.zeros(16000, dtype=np.float32)
noise = np.random.default_rng(1).normal(0, 0.001, 16000).astype(np.float32)
quiet_tone = (0.02 * np.sin(np.linspace(0, 2 * np.pi * 220, 16000))).astype(np.float32)
loud_tone = (0.20 * np.sin(np.linspace(0, 2 * np.pi * 220, 16000))).astype(np.float32)

assert is_low_energy(audio_energy_stats(silence))
assert is_low_energy(audio_energy_stats(noise))
assert clean_transcript("Irgendein Text", audio=silence) == ""
assert clean_transcript("Irgendein Text", audio=noise) == ""
assert clean_transcript("Vielen Dank.", audio=quiet_tone) == ""
assert clean_transcript("Du kannst nur lesen.", audio=noise) == ""

for phrase in (
    "Vielen Dank.", "Vielen Dank", "Danke schön!", "Danke fürs Zuschauen.",
    "Untertitel im Auftrag des ZDF", "Abonniere den Kanal", "Tschüss!",
    "Bis zum nächsten Mal", "Mehr Videos", "Hallo Welt.",
):
    assert is_typical_hallucination(phrase), phrase
    assert clean_transcript(phrase, audio=quiet_tone) == "", phrase

# Laute echte Sprache darf nicht pauschal verworfen werden.
assert clean_transcript("Wie geht es dir?", audio=loud_tone) == "Wie geht es dir?"
# Echo-Textabgleich
assert is_echo_text("Du kannst nur lesen.", "Du kannst nur lesen. Sag Bescheid.")
assert is_echo_text("Vielen Dank.", "Vielen Dank.")
assert speech_overlap("Du kannst nur lesen.", "Du kannst nur lesen.") >= 0.99
assert not is_echo_text("Wie geht es dir?", "Du kannst nur lesen.")

# Transcriber-Filter (Cloud-Fake, kein Netz, kein Mikrofon)
tr = Transcriber(cloud_api_key="test-key")
tr._cloud_enabled = lambda: True
tr._cloud_text = lambda wav, lang: "Vielen Dank."
assert tr.transcribe(quiet_tone) == ""
tr._cloud_text = lambda wav, lang: "Wie geht es dir?"
assert tr.transcribe(loud_tone) == "Wie geht es dir?"
# Cloud-STT verwirft Stille vor dem HTTP-Aufruf
sil_wav = wav_bytes_from_pcm(silence, 16000)
assert transcribe_wav(sil_wav, "test-key") == ""

# STT-Pfad im Anruf: Rauschen/leiser Halluzinationstext erzeugt keine Nachricht.
class _WS:
    def __init__(self):
        self.sent = []
        self.closed = False
    def send(self, data):
        self.sent.append(data)
    def close(self):
        self.closed = True
    def receive(self):
        return None

class _Transcriber:
    def __init__(self, text=""):
        self.text = text
    def transcribe(self, pcm, language="de"):
        return self.text
    def transcribe_file(self, path, language="de"):
        return self.text

class _Bridge:
    def __init__(self):
        self.user_messages = []
        self.logged = []
        self._call_active = False
    def _log_web_message(self, who, text):
        self.logged.append((who, text))
    def _emit(self, etype, **fields):
        if etype == "user":
            self.user_messages.append(fields.get("text"))

class _Agent:
    def __init__(self):
        self.submits = []
        self.cancelled = 0
    @property
    def is_busy(self):
        return False
    def request_cancel(self):
        self.cancelled += 1
    def submit(self, text, source="gui", origin=None):
        self.submits.append(("text", text, source, origin))
        session._reply_text = "Alles klar."
        session._reply_event.set()
    def submit_image(self, path, user_text="", source="gui", origin=None):
        self.submits.append(("image", user_text, source, origin))
        session._reply_text = "Alles klar."
        session._reply_event.set()

from jarvis.bridge.voice_call import VoiceCallSession

settings = Settings()
settings.stt_language = "de"
settings.tts_enabled = False
ws = _WS()
bridge = _Bridge()
agent = _Agent()
session = VoiceCallSession(
    bridge, ws, transcriber=_Transcriber(""), agent=agent, tts=None,
    settings=settings,
)
session._started = True
session._recent_tts_text = ""
session._recent_tts_until = 0.0

# Waehrend TTS: kein Audio sammeln, keine Transkription.
session._speaking_until = time.monotonic() + 30.0
loud_pcm = np.full(320, 5000, dtype="<i2").tobytes()
for _ in range(40):
    session._on_audio(loud_pcm)
assert session._turn_q.empty(), "Audio waehrend TTS wurde gesammelt"
assert session._in_speech is False
assert agent.submits == []
session._speaking_until = 0.0

# Echo der eigenen Ausgabe wird verworfen (keine Nutzer-Nachricht).
session._recent_tts_text = "Du kannst nur lesen."
session._recent_tts_until = time.monotonic() + 30.0
session.transcriber = _Transcriber("Du kannst nur lesen.")
audio_pcm = np.full(8000, 6000, dtype="<i2").tobytes()
session._process_turn(0, audio_pcm)
assert agent.submits == [], agent.submits
assert bridge.user_messages == []
assert bridge.logged == []
assert not any(isinstance(x, str) and '"type": "transcript"' in x for x in ws.sent)

# Echte Sprache im Anruf wird mit origin=call-stt eingereicht.
session._recent_tts_text = ""
session._recent_tts_until = 0.0
session.transcriber = _Transcriber("Wie geht es dir?")
agent.submits.clear()
session._process_turn(0, audio_pcm)
assert agent.submits and agent.submits[0][0] == "text", agent.submits
assert agent.submits[0][2] == "call" and agent.submits[0][3] == "call-stt", agent.submits

# Web-Spracherkennung: Echo verworfen, echte Sprache mit origin=web-stt.
from jarvis.bridge.web_bridge import WebBridge

class _WebBridge:
    def __init__(self, transcriber):
        self._tts_echo_lock = threading.Lock()
        self._recent_tts_text = ""
        self._recent_tts_until = 0.0
        self._web_pending = False
        self._events = []
        self.logged = []
        self.agent = SimpleNamespace(submits=[])
        self.window = SimpleNamespace(
            transcriber=transcriber, tts=None)
        self.settings = SimpleNamespace(stt_language="de")
    def _emit(self, etype, **fields):
        self._events.append((etype, fields))
    def _log_web_message(self, who, text):
        self.logged.append((who, text))
    def submit_agent(self, *args, **kwargs):
        self.agent.submits.append((args, kwargs))
    def _is_recent_tts_echo(self, text):
        return WebBridge._is_recent_tts_echo(self, text)


def _web_voice(path, text, recent=""):
    fb = _WebBridge(_Transcriber(text))
    fb.agent.submit = lambda *a, **k: fb.agent.submits.append((a, k))
    if recent:
        fb._recent_tts_text = recent
        fb._recent_tts_until = time.monotonic() + 30.0
    with open(path, "wb") as fh:
        fh.write(b"fake-audio")
    WebBridge._voice_in_thread(fb, path)
    return fb

fd, p1 = tempfile.mkstemp(suffix=".webm"); os.close(fd)
fb = _web_voice(p1, "Du kannst nur lesen.", recent="Du kannst nur lesen.")
assert fb.agent.submits == [], fb.agent.submits
assert fb.logged == [] and not any(e[0] == "user" for e in fb._events)

fd, p2 = tempfile.mkstemp(suffix=".webm"); os.close(fd)
fb = _web_voice(p2, "Vielen Dank.")
assert fb.agent.submits == [], fb.agent.submits

fd, p3 = tempfile.mkstemp(suffix=".webm"); os.close(fd)
fb = _web_voice(p3, "Was steht auf dem Bild?")
assert fb.agent.submits, "echte Web-Sprache wurde nicht eingereicht"
(args, kwargs) = fb.agent.submits[0]
assert kwargs.get("source") == "web" and kwargs.get("origin") == "web-stt", kwargs
assert fb.logged == [("DU", "Was steht auf dem Bild?")]


# ---------------------------------------------------------------------------
# 2) Agent: origin, interne Markierung, kein Verlauf ohne origin, Payload
# ---------------------------------------------------------------------------
src_agent = open("jarvis/ai/agent.py", encoding="utf-8-sig").read()
tree = ast.parse(src_agent)
for node in ast.walk(tree):
    if not isinstance(node, ast.Dict):
        continue
    pairs = {}
    for k, v in zip(node.keys, node.values):
        if isinstance(k, ast.Constant):
            pairs[k.value] = v
    if ("role" in pairs and isinstance(pairs["role"], ast.Constant)
            and pairs["role"].value == "user"):
        assert "origin" in pairs, (
            "user-Nachricht ohne origin im Agent-Code (Zeile %s)" % node.lineno
        )
for fname in ("jarvis/ai/lm_studio_client.py",):
    t2 = ast.parse(open(fname, encoding="utf-8-sig").read())
    for node in ast.walk(t2):
        if not isinstance(node, ast.Dict):
            continue
        pairs = {}
        for k, v in zip(node.keys, node.values):
            if isinstance(k, ast.Constant):
                pairs[k.value] = v
        if ("role" in pairs and isinstance(pairs["role"], ast.Constant)
                and pairs["role"].value == "user"):
            assert "origin" in pairs, (fname, node.lineno)

assert _origin_for("gui") == "gui"
assert _origin_for("web") == "web"
assert _origin_for("call") == "call-stt"
assert _origin_for("satellite") == "satellite-stt"
assert _origin_for("gui", "pc-stt") == "pc-stt"
m = _internal_message("hinweis", "tool_result")
assert m["role"] == "user" and m["origin"] == "internal"
assert m["internal"] is True and m["reason"] == "tool_result"
assert _internal_message([{"type": "text", "text": "x"}], "vision")["origin"] == "internal"

# Payload-Sanitizer entfernt Metadaten und mutiert den Verlauf nicht.
msgs = [
    {"role": "user", "content": "hallo", "origin": "pc-stt"},
    {"role": "user", "content": "[TOOL RESULT] ok", "origin": "internal",
     "internal": True, "reason": "tool_result"},
]
sanitized = LMStudioClient._sanitize_messages(msgs)
assert sanitized == [
    {"role": "user", "content": "hallo"},
    {"role": "user", "content": "[TOOL RESULT] ok"},
], sanitized
assert "origin" in msgs[0], "Original wurde mutiert"
fake_client = SimpleNamespace(
    model="x", temperature=0.1, max_tokens=100, reasoning_effort="",
    _rejects_reasoning_effort=lambda: False,
    _sanitize_messages=LMStudioClient._sanitize_messages,
)
payload = LMStudioClient._base_payload(fake_client, msgs)
assert all("origin" not in m and "internal" not in m and "reason" not in m
           for m in payload["messages"]), payload["messages"]

# Agent-Lauf: jede user-Nachricht im Verlauf hat origin; interne Tool-Ergebnisse
# sind markiert; interne Herkunft wird nicht ins Gedaechtnis geschrieben.
class FakeReg:
    def validate(self, name, arguments):
        return True, ""
    def requires_confirmation(self, *a, **k):
        return False
    def get(self, name):
        return None
    def execute(self, name, arguments, source="", confirm_approved=False):
        return True, "ok"
    def needs_tools(self, text):
        return False
    def specs_json(self, **kwargs):
        return "[]"
    def audit(self, **kwargs):
        return None
    def tier_denial(self, tier, source):
        return None

class FakeClient:
    def __init__(self):
        self.api_key = ""
        self.requests = []
        self.seen_user_msgs = []
    def set_cancel_event(self, event):
        pass
    def warmup(self):
        pass
    def chat_with_reasoning(self, messages, max_tokens=None, **kwargs):
        import copy
        self.requests.append(copy.deepcopy(messages))
        for m in messages:
            if m.get("role") == "user":
                self.seen_user_msgs.append(m)
        return "Alles gut.", ""

async_agent_settings = Settings()
async_agent_settings.history_limit = 20
fake_client = FakeClient()
ag = Agent(fake_client, FakeReg(), async_agent_settings)
ag.reply_ready.connect(lambda _t: None)
for text, src, origin in (
    ("Erste Frage", "gui", "gui"),
    ("Zweite Frage", "web", "web"),
    ("Dritte Frage", "call", "call-stt"),
):
    ag.submit(text, source=src, origin=origin)
    deadline = time.monotonic() + 10
    while ag.is_busy and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not ag.is_busy, "Agent wurde nicht fertig"
user_msgs = [m for m in ag.history if m.get("role") == "user"]
assert [m.get("origin") for m in user_msgs] == ["gui", "web", "call-stt"], user_msgs
assert all(m.get("origin") for m in user_msgs)

# Interner Lauf: keine Korrektur/kein Skill/Gedaechtnis.
from jarvis.memory import store as memory_store
from jarvis.memory import learning as memory_learning
called = {"remember": 0, "skill": 0, "correction": 0}
with mock.patch.object(memory_store, "remember_conversation",
                       side_effect=lambda *a, **k: called.__setitem__("remember", called["remember"] + 1)), \
     mock.patch.object(memory_learning, "record_skill",
                       side_effect=lambda *a, **k: called.__setitem__("skill", called["skill"] + 1)), \
     mock.patch.object(ag, "_note_correction",
                       side_effect=lambda *a, **k: called.__setitem__("correction", called["correction"] + 1)):
    ag.history.clear()
    ag.submit("Ab jetzt immer kurz antworten.", source="gui", origin="internal")
    deadline = time.monotonic() + 10
    while ag.is_busy and time.monotonic() < deadline:
        time.sleep(0.02)
assert called == {"remember": 0, "skill": 0, "correction": 0}, called
assert memory_store.remember_conversation("x", "y", origin="internal") is None
assert memory_learning.record_skill("x y z", [("read_file", {})],
                                    origin="internal") is None
# Markierte interne Nachricht wird nicht als Nutzerfrage zusammengefasst.
assert ag._fallback_summary([
    {"role": "user", "content": "echte frage"},
    {"role": "user", "content": "[TOOL RESULT] intern",
     "origin": "internal", "internal": True, "reason": "tool_result"},
    {"role": "assistant", "content": "antwort"},
]) == "- Nutzer: echte frage -> Antwort: antwort"

print("Aufgabe B Tests OK")
