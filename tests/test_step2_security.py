"""Tests fuer Schritt 2: Werkstatt-Schreibvorgaenge lokal bestaetigungspflichtig.

* write_own_source und create_tool sind Stufe 3 (zerstoerend/systemkritisch)
  und verlangen auch ueber lokale Quellen (gui/call) eine Bestaetigung.
* Im Bau-Modus wird fuer diese beiden Werkzeuge einmal pro Bau-Aufgabe
  bestaetigt statt bei jedem Schreibvorgang.
* Ausserhalb des Bau-Modus und bei entfernten Quellen bleibt die strenge
  Einzel-Bestaetigung erhalten.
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
from jarvis.tools.registry import (
    NO_CONFIRM_TOOLS,
    TIER_DESTRUCTIVE,
    TOOL_TIERS,
    ToolRegistry,
)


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


WORKSHOP_ARGS = {
    "write_own_source": {
        "name": "static/app.js",
        "content": "const GEHEIM = 'darf-nicht-im-dialog-stehen';",
    },
    "create_tool": {
        "name": "wetter_tool",
        "description": "Wetter abrufen",
        "code": "GEHEIM_CODE = 'darf-nicht-im-dialog-stehen'\n",
    },
}


# ---------------------------------------------------------------------------
# Registry: Stufe 3, risky, lokale Bestaetigungspflicht, kurzer Dialogtext
# ---------------------------------------------------------------------------
def test_workshop_tools_are_tier3_and_require_local_confirmation(monkeypatch):
    assert TOOL_TIERS["write_own_source"] == TIER_DESTRUCTIVE
    assert TOOL_TIERS["create_tool"] == TIER_DESTRUCTIVE
    assert "write_own_source" not in NO_CONFIRM_TOOLS
    assert "create_tool" not in NO_CONFIRM_TOOLS

    settings = Settings()
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    # Kein Schreiben ins echte Audit-Log und keine echte Tool-Ausfuehrung:
    # execute verweigert bereits vor validate/func, wenn die Bestaetigung fehlt.
    monkeypatch.setattr(registry, "audit", lambda *a, **k: True)

    for name, args in WORKSHOP_ARGS.items():
        tool = registry.get(name)
        assert tool is not None, name
        assert tool.tier == TIER_DESTRUCTIVE, name
        assert registry.tier_of(name) == TIER_DESTRUCTIVE, name
        assert tool.is_risky(args) is True, name

        # Lokal (GUI und Live-Aufruf) ist eine Bestaetigung noetig.
        for source in ("gui", "call"):
            assert registry.requires_confirmation(name, args, source) is True
            denial = registry._permission_denial(tool, source, False)
            assert denial and "Bestaetigung" in denial, (name, source, denial)
            assert registry._permission_denial(tool, source, True) is None
            ok, msg = registry.execute(name, args, source=source)
            assert not ok and "Bestaetigung" in msg, (name, source, ok, msg)
        # Auch entfernte Quellen fragen (Hauptschalter an).
        assert registry.requires_confirmation(name, args, "web") is True

        # Dialogtext nennt nur den Namen, nicht Code/Inhalt.
        text = tool.confirmation_text(args)
        assert args["name"] in text
        secret = args.get("content") or args.get("code")
        assert secret not in text
        assert len(text) < 400


# ---------------------------------------------------------------------------
# Agent: Fakes
# ---------------------------------------------------------------------------
class FakeTool:
    def __init__(self, name, tier=3, terminal=False):
        self.name = name
        self.terminal = terminal
        self.tier = tier
        self.description = name
        self.parameters = {}
        self.required = []
        self.confirm_tag = None

    def confirmation_text(self, arguments):
        return f"{self.name}: {arguments.get('name', '?')}"


class FakeRegistry:
    def __init__(self, tools, confirm_tools=()):
        self.tools = {tool.name: tool for tool in tools}
        self.confirm_tools = set(confirm_tools)
        self.executed = []
        self.audits = []

    def validate(self, name, arguments):
        if name in self.tools:
            return True, ""
        return False, f"unbekanntes Tool: {name}"

    def requires_confirmation(self, name, arguments, source=""):
        return name in self.confirm_tools

    def get(self, name):
        return self.tools.get(name)

    def execute(self, name, arguments, source="", confirm_approved=False):
        self.executed.append((name, dict(arguments), source, confirm_approved))
        return True, f"{name} erledigt"

    def needs_tools(self, text):
        return True

    def specs_json(self, **kwargs):
        return "[]"

    def audit(self, **kwargs):
        self.audits.append(dict(kwargs))
        return True


class FakeClient:
    def __init__(self, responses=None):
        self.responses = list(responses or [])
        self.requests = []
        self.api_key = ""

    def set_cancel_event(self, event):
        return None

    def warmup(self):
        return None

    def chat_with_reasoning(self, messages, max_tokens=None, **kwargs):
        self.requests.append(list(messages))
        if not self.responses:
            return "Fertig.", ""
        item = self.responses.pop(0)
        if isinstance(item, tuple):
            return item
        return item, ""


def _make_agent(responses=None, confirm_tools=("write_own_source", "create_tool")):
    settings = Settings()
    settings.stream_enabled = False
    settings.require_confirmation = True
    settings.max_tool_steps = 8
    settings.history_limit = 8
    settings.llm_mode = "api"
    tools = [
        FakeTool("write_own_source", tier=3),
        FakeTool("create_tool", tier=3),
        FakeTool("write_file", tier=2),
    ]
    client = FakeClient(responses)
    registry = FakeRegistry(tools, confirm_tools=confirm_tools)
    agent = Agent(client, registry, settings)
    replies = []
    errors = []
    agent.reply_ready.connect(replies.append)
    agent.error_occurred.connect(errors.append)
    return agent, client, registry, replies, errors


def _disable_fallbacks(monkeypatch):
    monkeypatch.setattr(agent_mod, "detect_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_memory_command", lambda _text: None)


# ---------------------------------------------------------------------------
# Agent: Sammel-Bestaetigung im Bau-Modus (nur lokal, nur Werkstatt-Tools)
# ---------------------------------------------------------------------------
def test_build_mode_confirms_once_per_build_task():
    agent, _client, _registry, _replies, _errors = _make_agent()
    calls = []

    def provider(tool_name, message, args):
        calls.append((tool_name, message, dict(args)))
        return True

    agent.confirmation_provider = provider
    agent.task_active = True
    args_w = dict(WORKSHOP_ARGS["write_own_source"])
    args_w2 = {"name": "static/style.css", "content": "body { color: red; }"}
    args_c = dict(WORKSHOP_ARGS["create_tool"])

    assert agent._ask_confirmation("write_own_source", "write_own_source: static/app.js",
                                   args_w, source="gui") is True
    assert len(calls) == 1
    assert "Bau-Aufgabe" in calls[0][1]

    # Zweiter Schreibvorgang (andere Datei, lokale Quelle "call") fragt nicht erneut.
    assert agent._ask_confirmation("write_own_source", "write_own_source: static/style.css",
                                   args_w2, source="call") is True
    # Neues Werkzeug in derselben Bau-Aufgabe fragt nicht erneut.
    assert agent._ask_confirmation("create_tool", "create_tool: wetter_tool",
                                   args_c, source="gui") is True
    assert len(calls) == 1

    # Anderes Werkzeug wird nicht mitgruppiert.
    assert agent._ask_confirmation("write_file", "write_file: notiz.txt",
                                   {"path": "notiz.txt", "content": "a"}, source="gui") is True
    assert agent._ask_confirmation("write_file", "write_file: notiz2.txt",
                                   {"path": "notiz2.txt", "content": "b"}, source="gui") is True
    assert len(calls) == 3

    # Ausserhalb des Bau-Modus wird wieder jeder Schreibvorgang einzeln gefragt.
    agent.task_active = False
    assert agent._ask_confirmation("write_own_source", "write_own_source: static/app.js",
                                   args_w, source="gui") is True
    agent._confirm_cache.pop(("write_own_source", tuple(sorted(
        (k, str(v)) for k, v in args_w.items()))), None)
    assert agent._ask_confirmation("write_own_source", "write_own_source: static/style.css",
                                   args_w2, source="gui") is True
    assert len(calls) == 5

    # Neue Bau-Aufgabe (neuer Durchlauf leert den Cache) fragt wieder einmal.
    agent._confirm_cache = {}
    agent.task_active = True
    assert agent._ask_confirmation("write_own_source", "write_own_source: static/app.js",
                                   args_w, source="gui") is True
    assert len(calls) == 6


def test_build_mode_denial_is_cached_for_the_task():
    agent, _client, _registry, _replies, _errors = _make_agent()
    calls = []

    def provider(tool_name, message, args):
        calls.append(tool_name)
        return False

    agent.confirmation_provider = provider
    agent.task_active = True
    args_w = dict(WORKSHOP_ARGS["write_own_source"])
    args_c = dict(WORKSHOP_ARGS["create_tool"])

    assert agent._ask_confirmation("write_own_source", "w", args_w, source="gui") is False
    assert agent._ask_confirmation("create_tool", "c", args_c, source="gui") is False
    assert calls == ["write_own_source"]


def test_remote_never_uses_build_group_confirmation():
    agent, _client, _registry, _replies, _errors = _make_agent()
    calls = []

    def provider(tool_name, message, args):
        calls.append(tool_name)
        return True

    agent.confirmation_provider = provider
    agent.task_active = True
    args_w = dict(WORKSHOP_ARGS["write_own_source"])
    args_w2 = {"name": "static/style.css", "content": "body {}"}
    args_c = dict(WORKSHOP_ARGS["create_tool"])

    assert agent._ask_confirmation("write_own_source", "a", args_w, source="web") is True
    assert agent._ask_confirmation("write_own_source", "b", args_w2, source="web") is True
    assert agent._ask_confirmation("create_tool", "c", args_c, source="telegram") is True
    assert len(calls) == 3
    # Identische Aktion bleibt wie bisher im selben Durchlauf gecacht.
    assert agent._ask_confirmation("write_own_source", "a", args_w, source="web") is True
    assert len(calls) == 3


# ---------------------------------------------------------------------------
# Agent: echter Durchlauf (_process) im Bau-Modus
# ---------------------------------------------------------------------------
def test_build_task_process_confirms_once_and_executes_approved(monkeypatch):
    _disable_fallbacks(monkeypatch)
    # Echte Bauererkennung (is_build_task) fuer den Bau-Prompt unten.
    responses = [
        json.dumps({"tool": "write_own_source",
                    "arguments": {"name": "static/a.js", "content": "A" * 20}}),
        json.dumps({"tool": "write_own_source",
                    "arguments": {"name": "static/b.js", "content": "B" * 20}}),
        json.dumps({"tool": "create_tool",
                    "arguments": {"name": "wetter_tool", "description": "Wetter",
                                  "code": "TOOL = {}\n"}}),
        "Fertig mit dem Bau der App.",
    ]
    agent, client, registry, replies, errors = _make_agent(responses)
    prompts = []

    def provider(tool_name, message, args):
        prompts.append((tool_name, message))
        return True

    agent.confirmation_provider = provider
    agent._process("Baue mir eine kleine Web-App mit HTML, CSS und JavaScript.")

    assert len(prompts) == 1, prompts
    assert "Bau-Aufgabe" in prompts[0][1]
    assert [e[0] for e in registry.executed] == [
        "write_own_source", "write_own_source", "create_tool"]
    assert all(e[3] is True for e in registry.executed), registry.executed
    assert replies and not errors, (replies, errors)
    assert agent.task_active is False


def test_non_build_process_asks_for_each_write(monkeypatch):
    _disable_fallbacks(monkeypatch)
    # Echte Bauererkennung: der Prompt unten ist kein Bau-Auftrag.
    responses = [
        json.dumps({"tool": "write_own_source",
                    "arguments": {"name": "static/a.js", "content": "A" * 20}}),
        json.dumps({"tool": "write_own_source",
                    "arguments": {"name": "static/b.js", "content": "B" * 20}}),
        "Fertig.",
    ]
    agent, client, registry, replies, errors = _make_agent(responses)
    prompts = []

    def provider(tool_name, message, args):
        prompts.append(tool_name)
        return True

    agent.confirmation_provider = provider
    agent._process("Aendere bitte static/a.js und static/b.js im eigenen Quellcode.")

    assert len(prompts) == 2, prompts
    assert [e[0] for e in registry.executed] == ["write_own_source", "write_own_source"]
    assert all(e[3] is True for e in registry.executed), registry.executed
    assert replies and not errors, (replies, errors)
