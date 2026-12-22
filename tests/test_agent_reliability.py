"""Tests fuer zuverlaessiges Werkzeug-Verhalten des Agenten.

Deckt die echten Fehler aus dem Jarvis-Chat ab:
- Oeffnen einer Datei wurde als write_file missverstanden.
- Nach einem fehlgeschlagenen open_path schob der Fallback blind open_app nach.
- Antworten behaupteten Erfolg ohne erfolgreichen Tool-Aufruf.
- Wiederholte Antworten (Parroting) wurden erneut ausgegeben.
"""
from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

import pytest
from PySide6.QtCore import QCoreApplication

app = QCoreApplication.instance() or QCoreApplication([])

import jarvis.ai.agent as agent_mod
from jarvis.ai.agent import Agent
from jarvis.config.settings import Settings


class _SilentLog:
    def __getattr__(self, _name):
        def _noop(*_args, **_kwargs):
            return None
        return _noop


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(agent_mod, "log", _SilentLog())
    try:
        import jarvis.memory.learning as learning
        import jarvis.memory.store as store
        monkeypatch.setattr(store, "remember_conversation", lambda *a, **k: None)
        for name in ("mark_tool_ok", "record_tool_error", "record_skill",
                     "record_correction"):
            if hasattr(learning, name):
                monkeypatch.setattr(learning, name, lambda *a, **k: None)
    except Exception:
        pass


class FakeTool:
    def __init__(self, name, terminal=True, tier=2):
        self.name = name
        self.terminal = terminal
        self.tier = tier
        self.description = name
        self.parameters = {}
        self.required = []
        self.confirm_tag = None

    def confirmation_text(self, arguments):
        return self.name


class FakeRegistry:
    def __init__(self, tools, execute_map=None, needs=True):
        self.tools = {tool.name: tool for tool in tools}
        self.calls = []
        self.execute_map = execute_map or {}
        self._needs = needs

    def validate(self, name, arguments):
        if name in self.tools:
            return True, ""
        return False, f"unbekanntes Tool: {name}"

    def requires_confirmation(self, name, arguments, source=""):
        return False

    def get(self, name):
        return self.tools.get(name)

    def execute(self, name, arguments, source="", confirm_approved=False):
        self.calls.append((name, dict(arguments)))
        outcome = self.execute_map.get(name)
        if callable(outcome):
            return outcome(arguments)
        if isinstance(outcome, tuple):
            return outcome
        return True, f"{name} erledigt"

    def needs_tools(self, text):
        return self._needs

    def specs_json(self, **kwargs):
        return "[]"

    def audit(self, **kwargs):
        return None


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []
        self.api_key = ""

    def set_cancel_event(self, event):
        return None

    def warmup(self):
        return None

    def chat_with_reasoning(self, messages, max_tokens=None, **kwargs):
        # Tiefe Kopie reicht fuer die Assertions auf den Nachrichteninhalt.
        self.requests.append([
            {"role": m.get("role"), "content": m.get("content")}
            if isinstance(m, dict) else m
            for m in messages
        ])
        if not self.responses:
            return "Fertig.", ""
        item = self.responses.pop(0)
        if isinstance(item, tuple):
            return item
        return item, ""


def _disable_fallbacks(monkeypatch):
    monkeypatch.setattr(agent_mod, "detect_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_memory_command", lambda _text: None)


def _make_agent(monkeypatch, responses, tools=None, execute_map=None,
                needs=True, **overrides):
    settings = Settings()
    settings.stream_enabled = False
    settings.require_confirmation = True
    settings.max_tool_steps = 6
    settings.history_limit = 8
    settings.llm_mode = overrides.pop("llm_mode", "api")
    for key, value in overrides.items():
        setattr(settings, key, value)
    if tools is None:
        tools = [FakeTool("open_path"), FakeTool("open_app"), FakeTool("write_file")]
    client = FakeClient(responses)
    registry = FakeRegistry(tools, execute_map, needs=needs)
    agent = Agent(client, registry, settings)
    replies = []
    errors = []
    agent.reply_ready.connect(replies.append)
    agent.error_occurred.connect(errors.append)
    return agent, client, registry, replies, errors


def test_reminder_maps_open_to_open_path_and_names_last_file():
    agent = Agent.__new__(Agent)
    agent.settings = Settings()
    history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "Lege eine neue Datei test_jarvis.txt auf dem Desktop an."},
        {"role": "assistant", "content": json.dumps({
            "tool": "write_file",
            "arguments": {"path": "~/Desktop/test_jarvis.txt", "content": "Testinhalt"},
        })},
        {"role": "user", "content": "[TOOL RESULT] (write_file) Datei geschrieben"},
        {"role": "user", "content": "Oeffne jetzt sofort diese Datei."},
    ]
    out = agent._with_local_tool_reminder(history)
    content = out[-1]["content"]
    assert "open_path" in content
    assert "NIE write_file" in content
    assert "write_file nur" in content
    assert "~/Desktop/test_jarvis.txt" in content
    assert out[-1]["content"] != history[-1]["content"]
    # Original-History bleibt unveraendert.
    assert history[-1]["content"] == "Oeffne jetzt sofort diese Datei."

    # Pfad auch aus normalem Antworttext (z. B. nach open_path) erkennen.
    assert Agent._last_mentioned_path([
        {"role": "assistant", "content": "Die Datei /tmp/bericht.pdf wurde geoeffnet."},
    ]) == "/tmp/bericht.pdf"

    # Bei einer Tool-Frage ohne Dateibezug darf kein alter Pfad angehaengt werden.
    unrelated = [
        {"role": "assistant", "content": json.dumps({
            "tool": "write_file",
            "arguments": {"path": "~/Desktop/test_jarvis.txt", "content": "x"},
        })},
        {"role": "user", "content": "Wie viel Festplattenspeicher ist frei?"},
    ]
    out_unrelated = agent._with_local_tool_reminder(unrelated)
    assert "test_jarvis.txt" not in out_unrelated[-1]["content"]


def test_api_tool_turn_gets_tool_reminder(monkeypatch):
    _disable_fallbacks(monkeypatch)
    agent, client, registry, replies, errors = _make_agent(
        monkeypatch, ["Alles klar."], needs=True, llm_mode="api")
    agent._process("Wie viel Festplattenspeicher ist frei?")
    assert len(client.requests) == 1
    user_messages = [m for m in client.requests[0] if m.get("role") == "user"]
    assert "open_path" in user_messages[-1]["content"]
    assert "Wichtig:" in user_messages[-1]["content"]
    assert replies and not errors


def test_failed_open_never_runs_wrong_fallback_and_stays_truthful():
    # detect_command bewusst NICHT deaktivieren: genau dieser Fallback war der
    # Fehler nach dem gescheiterten open_path.
    open_error = (
        "Datei 'PC Optimization' existiert nicht (kein Berechtigungsproblem). "
        "Es wurde nichts geoeffnet."
    )
    agent, client, registry, replies, errors = _make_agent(
        None,
        [
            '{"tool": "open_path", "arguments": {"path": "~/Desktop/PC Optimization"}}',
            "Der Ordner PC Optimization wurde geöffnet.",
        ],
        tools=[FakeTool("open_path"), FakeTool("open_app")],
        execute_map={
            "open_path": (False, open_error),
            "open_app": (True, "PC Optimization wurde geoeffnet."),
        },
        needs=True,
    )
    agent._process("Oeffne bitte auf meinem Desktop den Ordner PC Optimization.")
    assert [name for name, _args in registry.calls] == ["open_path"], registry.calls
    assert len(client.requests) == 2, len(client.requests)
    assert replies and not errors
    assert "PC Optimization wurde geöffnet" not in replies[0]
    assert "nicht geklappt" in replies[0].lower()
    assert "existiert nicht" in replies[0]


def test_hallucinated_open_claim_without_tool_is_replaced(monkeypatch):
    _disable_fallbacks(monkeypatch)
    agent, client, registry, replies, errors = _make_agent(
        monkeypatch,
        ["Die Datei test_jarvis.txt wurde geöffnet."],
        needs=False,
    )
    agent._process("Oeffne die Datei test_jarvis.txt auf dem Desktop.")
    assert replies and not errors
    assert "nichts geöffnet" in replies[0].lower()
    assert "wurde geöffnet" not in replies[0].lower()
    assert not registry.calls


def test_open_claim_guard_keeps_normal_knowledge_answers(monkeypatch):
    _disable_fallbacks(monkeypatch)
    answer = "Das Museum wurde 1990 geöffnet."
    agent, client, registry, replies, errors = _make_agent(
        monkeypatch, [answer], needs=False)
    agent._process("Wann wurde das Museum geöffnet?")
    assert replies and replies[0] == answer


def test_successful_open_tool_claim_is_kept(monkeypatch):
    _disable_fallbacks(monkeypatch)
    agent, client, registry, replies, errors = _make_agent(
        monkeypatch,
        ['{"tool": "open_path", "arguments": {"path": "~/Desktop/test_jarvis.txt"}}'],
        tools=[FakeTool("open_path")],
        execute_map={"open_path": (True, "test_jarvis.txt wurde geöffnet.")},
        needs=True,
    )
    agent._process("Oeffne die Datei test_jarvis.txt.")
    assert replies and replies[0] == "test_jarvis.txt wurde geöffnet."
    assert registry.calls == [("open_path", {"path": "~/Desktop/test_jarvis.txt"})]
    assert not errors


def test_repeated_failed_tool_does_not_claim_already_done(monkeypatch):
    _disable_fallbacks(monkeypatch)
    error = "Datei '/tmp/x.txt' existiert nicht."
    call = '{"tool": "open_path", "arguments": {"path": "/tmp/x.txt"}}'
    agent, client, registry, replies, errors = _make_agent(
        monkeypatch,
        [call, call],
        tools=[FakeTool("open_path")],
        execute_map={"open_path": (False, error)},
        needs=True,
    )
    agent._process("Oeffne die Datei /tmp/x.txt.")
    assert len(registry.calls) == 1, registry.calls
    assert replies and not errors
    assert "bereits erledigt" not in replies[0].lower()
    assert "nicht geklappt" in replies[0].lower()
    assert "existiert nicht" in replies[0]


def test_parroted_reply_is_retried_once(monkeypatch):
    _disable_fallbacks(monkeypatch)
    old = "Verstanden, Chef. Ab jetzt nenne ich dich Basta, um dich zu bastaren."
    new = "Alles klar, ich nenne dich ab jetzt Basta."
    agent, client, registry, replies, errors = _make_agent(
        monkeypatch, [old, new], needs=False)
    agent.history = [
        {"role": "user", "content": "nenn mich bastaren"},
        {"role": "assistant", "content": old},
    ]
    agent._process("nein nenne mich mutterficker")
    assert len(client.requests) == 2, len(client.requests)
    assert replies and replies[0] == new
    assert not errors
    assert any("wiederholt" in str(m.get("content", ""))
               for m in agent.history if m.get("role") == "user")
    second = client.requests[1]
    assert any("wiederholt" in str(m.get("content", "")) for m in second)


def test_repeat_request_is_not_flagged_as_parroting(monkeypatch):
    _disable_fallbacks(monkeypatch)
    old = "Verstanden, Chef. Ab jetzt nenne ich dich Basta, um dich zu bastaren."
    agent, client, registry, replies, errors = _make_agent(
        monkeypatch, [old], needs=False)
    agent.history = [
        {"role": "user", "content": "nenn mich bastaren"},
        {"role": "assistant", "content": old},
    ]
    agent._process("Sag das bitte nochmal.")
    assert len(client.requests) == 1
    assert replies and replies[0] == old


def test_same_question_with_same_answer_is_not_flagged(monkeypatch):
    _disable_fallbacks(monkeypatch)
    old = "Die Hauptstadt von Frankreich ist Paris und liegt an der Seine."
    agent, client, registry, replies, errors = _make_agent(
        monkeypatch, [old], needs=False)
    agent.history = [
        {"role": "user", "content": "Was ist die Hauptstadt von Frankreich?"},
        {"role": "assistant", "content": old},
    ]
    agent._process("Was ist die Hauptstadt von Frankreich?")
    assert len(client.requests) == 1
    assert replies and replies[0] == old


def test_fallback_still_runs_when_model_refuses_without_tool(monkeypatch):
    monkeypatch.setattr(
        agent_mod, "detect_command",
        lambda _text: ("open_app", {"name": "PC Optimization"}))
    monkeypatch.setattr(agent_mod, "detect_memory_command", lambda _text: None)
    agent, client, registry, replies, errors = _make_agent(
        monkeypatch,
        ["Das kann ich nicht."],
        tools=[FakeTool("open_app")],
        execute_map={"open_app": (True, "PC Optimization wurde geoeffnet.")},
        needs=True,
    )
    agent._process("Oeffne PC Optimization.")
    assert [name for name, _args in registry.calls] == ["open_app"]
    assert replies and "PC Optimization wurde geoeffnet." in replies[0]
    assert not errors
