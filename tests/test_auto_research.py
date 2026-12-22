"""Tests fuer automatische Recherche und serioese Quellenauswahl."""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

import pytest
from PySide6.QtCore import QCoreApplication

app = QCoreApplication.instance() or QCoreApplication([])

from jarvis.tools import auto_research, research as research_tool


@pytest.mark.parametrize("raw,expected", [
    ("Was ist ein Quantencomputer?", "Quantencomputer"),
    ("Wer war Albert Einstein?", "Albert Einstein"),
    ("Was ist die Hauptstadt von Frankreich?", "Hauptstadt von Frankreich"),
    ("Erzähl mir etwas über schwarze Löcher", "schwarze Löcher"),
    ("Informiere dich über die Geschichte Roms", "Geschichte Roms"),
    ("Warum ist der Himmel blau?", "Himmel blau"),
])
def test_clean_search_query(raw, expected):
    assert research_tool.clean_search_query(raw) == expected


@pytest.mark.parametrize("text", [
    "Was ist ein Quantencomputer?",
    "Wer war Albert Einstein?",
    "Warum ist der Himmel blau?",
    "Erzähl mir etwas über schwarze Löcher",
    "Informiere dich über die Geschichte Roms",
    "Wie funktioniert eine Batterie?",
])
def test_needs_research_positive(text):
    assert auto_research.needs_research(text) is True


@pytest.mark.parametrize("text", [
    "Wie geht es dir?",
    "Hi",
    "Öffne Chrome",
    "Mach die Lautstärke auf 30",
    "Wie stelle ich die Lautstärke auf 30?",
    "Was ist auf dem Bildschirm?",
    "Was ist 17*4?",
    "Was ist das aktive Fenster?",
    "Wie spät ist es?",
])
def test_needs_research_negative(text):
    assert auto_research.needs_research(text) is False


def test_trust_tiers_prefer_official_and_quality_sources():
    assert research_tool.trust_tier("https://www.tagesschau.de/x") == 1
    assert research_tool.trust_tier("https://www.fraunhofer.de/x") == 1
    assert research_tool.trust_tier("https://www.spiegel.de/x") == 2
    assert research_tool.trust_tier("https://random-blog.example/x") == 9


def test_reputable_research_prefers_trusted_and_adds_excerpts(monkeypatch):
    wiki = ("Quantencomputer", "https://de.wikipedia.org/wiki/Quantencomputer",
            "Ein Quantencomputer nutzt Quantenmechanik.")
    results = [
        ("Blog", "https://random-blog.example/q", "Irgendein Blog"),
        ("Spiegel", "https://www.spiegel.de/q", "Spiegel-Artikel"),
        ("Tagesschau", "https://www.tagesschau.de/q", "Tagesschau-Artikel"),
        ("Zweiter Blog", "https://other.example/q", "Noch ein Blog"),
        ("Spektrum", "https://www.spektrum.de/q", "Spektrum-Artikel"),
    ]
    monkeypatch.setattr(research_tool, "_wiki_lookup", lambda q: wiki)
    monkeypatch.setattr(research_tool, "_bing_search", lambda q, n: results)
    monkeypatch.setattr(research_tool, "_fetch_excerpt",
                        lambda url, max_chars=650, keywords=None: "Auszug von " + url)

    ok, text = research_tool.reputable_research("Was ist ein Quantencomputer?")
    assert ok
    assert "Wikipedia: Quantencomputer" in text
    assert "tagesschau.de" in text
    assert "spektrum.de" in text
    assert "spiegel.de" in text
    assert "random-blog.example" not in text
    assert "other.example" not in text
    assert "Auszug von" in text
    # Jede Quelle hat URL und Kennzeichnung.
    assert "URL:" in text


def test_reputable_research_labels_untrusted_fallback(monkeypatch):
    monkeypatch.setattr(research_tool, "_wiki_lookup", lambda q: ("", "", ""))
    monkeypatch.setattr(
        research_tool, "_bing_search",
        lambda q, n: [("Irgendwas", "https://random-blog.example/a", "Text")])
    monkeypatch.setattr(research_tool, "_fetch_excerpt", lambda *a, **k: "")
    ok, text = research_tool.reputable_research("Seltene Frage zu Nischenthema")
    assert ok
    assert "nicht als serioes geprueft" in text


def test_research_for_answer_includes_auto_marker_and_sources(monkeypatch):
    captured = {}

    def fake_research(query, max_results=5, include_excerpts=True):
        captured["query"] = query
        return True, "1. Wikipedia: Test\n   URL: https://de.wikipedia.org/wiki/Test"

    monkeypatch.setattr(research_tool, "reputable_research", fake_research)
    ok, text = auto_research.research_for_answer("Was ist ein Quantencomputer?")
    assert ok
    assert "[AUTO RESEARCH" in text
    assert "Quantencomputer" in text
    assert "Wikipedia" in text
    assert "nenne ein bis zwei Quellen" in text
    assert captured["query"] == "Quantencomputer"


def test_agent_injects_auto_research_before_model_call(monkeypatch):
    import jarvis.ai.agent as agent_mod
    from jarvis.ai.agent import Agent
    from jarvis.config.settings import Settings

    class SilentLog:
        def __getattr__(self, _name):
            return lambda *a, **k: None

    class FakeTool:
        def __init__(self, name):
            self.name = name
            self.terminal = True
            self.tier = 2
            self.description = name
            self.parameters = {}
            self.required = []
            self.confirm_tag = None

        def confirmation_text(self, arguments):
            return self.name

    class FakeRegistry:
        def __init__(self):
            self.tools = {"research": FakeTool("research")}

        def validate(self, name, arguments):
            return (name in self.tools), ""

        def requires_confirmation(self, *a, **k):
            return False

        def get(self, name):
            return self.tools.get(name)

        def execute(self, *a, **k):
            return True, "ok"

        def needs_tools(self, text):
            return False

        def specs_json(self, **kwargs):
            return "[]"

        def audit(self, **kwargs):
            return None

    class FakeClient:
        def __init__(self):
            self.api_key = ""
            self.requests = []

        def set_cancel_event(self, event):
            return None

        def warmup(self):
            return None

        def chat_with_reasoning(self, messages, max_tokens=None, **kwargs):
            self.requests.append([
                {"role": m.get("role"), "content": m.get("content"),
                 "origin": m.get("origin")}
                if isinstance(m, dict) else m
                for m in messages
            ])
            return "Quantencomputer nutzen Quantenmechanik.", ""

    monkeypatch.setattr(agent_mod, "log", SilentLog())
    monkeypatch.setattr(agent_mod, "detect_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_file_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_instant_safe", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_explicit_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_fast_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_timer_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_memory_command", lambda _text: None)
    monkeypatch.setattr(auto_research, "needs_research", lambda _text: True)
    monkeypatch.setattr(
        auto_research, "research_for_answer",
        lambda _text: (True, "[AUTO RESEARCH] Quantencomputer: Testquelle"))
    monkeypatch.setattr(auto_research, "topic_query", lambda _text: "Quantencomputer")

    settings = Settings()
    settings.stream_enabled = False
    settings.require_confirmation = True
    settings.max_tool_steps = 4
    settings.history_limit = 8
    client = FakeClient()
    agent = Agent(client, FakeRegistry(), settings)
    replies = []
    errors = []
    agent.reply_ready.connect(replies.append)
    agent.error_occurred.connect(errors.append)

    agent._process("Was ist ein Quantencomputer?")
    assert len(client.requests) == 1
    internal = [m for m in client.requests[0]
                if isinstance(m, dict) and m.get("origin") == "internal"]
    assert any("AUTO RESEARCH" in str(m.get("content")) for m in internal)
    assert replies and not errors
