"""Tests fuer Schritt 1: Schnellpfade, Spotify-Fix, Frage-/Kettenschutz, Timer."""
from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

import pytest
from PySide6.QtCore import QCoreApplication

app = QCoreApplication.instance() or QCoreApplication([])

import jarvis.ai.agent as agent_mod
from jarvis.ai.agent import Agent
from jarvis.ai.command_fallback import (
    detect_command,
    detect_fast_command,
    detect_timer_command,
)
from jarvis.config.settings import Settings
from jarvis.gui.main_window import MainWindow
from jarvis.tools.registry import ToolRegistry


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
    def __init__(self, tools, needs=True):
        self.tools = {tool.name: tool for tool in tools}
        self.calls = []
        self.executed = []
        self.audits = []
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
        self.executed.append((name, dict(arguments), source, confirm_approved))
        return True, f"{name} erledigt"

    def needs_tools(self, text):
        return self._needs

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


def _make_agent(tools=None, responses=None, needs=True):
    settings = Settings()
    settings.stream_enabled = False
    settings.require_confirmation = True
    settings.max_tool_steps = 6
    settings.history_limit = 8
    settings.llm_mode = "api"
    if tools is None:
        tools = [FakeTool(name) for name in (
            "set_system_volume", "mute_system", "media_control", "window_control",
            "get_latest_item", "open_app", "open_path", "open_url", "play_music",
            "focus_window", "maximize_window", "minimize_window", "write_file",
        )]
    client = FakeClient(responses)
    registry = FakeRegistry(tools, needs=needs)
    agent = Agent(client, registry, settings)
    replies = []
    errors = []
    agent.reply_ready.connect(replies.append)
    agent.error_occurred.connect(errors.append)
    return agent, client, registry, replies, errors


# ---------------------------------------------------------------------------
# Erkennung: Systemlautstaerke
# ---------------------------------------------------------------------------
def test_volume_fast_commands():
    for text in (
        "Mach die Lautstärke auf 30",
        "Stell die Lautstärke auf 30 Prozent",
        "Lautstärke 30",
        "Systemlautstärke auf 30%",
        "Mach die Lautstärke auf 30 Prozent bitte",
        "Stell die Systemlautstärke auf 0",
    ):
        expected = ("set_system_volume", {"volume": 0 if "auf 0" in text else 30})
        assert detect_command(text) == expected, text
        assert detect_fast_command(text) == expected, text


def test_mute_and_relative_volume_commands():
    for text in (
        "Sei still",
        "Alles stumm",
        "Ton aus",
        "Mute",
        "Mach den Ton aus",
        "Schalte den Ton stumm",
        "Stumm schalten",
    ):
        assert detect_command(text) == ("mute_system", {"muted": "on"}), text
        assert detect_fast_command(text) == ("mute_system", {"muted": "on"}), text

    for text in (
        "Ton an",
        "Stumm aus",
        "Unmute",
        "Mach den Ton wieder an",
        "Schalte den Ton wieder ein",
    ):
        assert detect_command(text) == ("mute_system", {"muted": "off"}), text
        assert detect_fast_command(text) == ("mute_system", {"muted": "off"}), text

    for text in ("Mach lauter", "Mach mal lauter", "Mach die Musik lauter",
                 "Mach es lauter"):
        assert detect_command(text) == ("media_control", {"action": "volume_up"}), text
        assert detect_fast_command(text) == ("media_control", {"action": "volume_up"}), text

    for text in ("Mach leiser", "Mach die Lautstärke leiser", "Mach es leiser"):
        assert detect_command(text) == ("media_control", {"action": "volume_down"}), text
        assert detect_fast_command(text) == ("media_control", {"action": "volume_down"}), text


def test_volume_out_of_range_goes_to_model():
    assert detect_command("Mach die Lautstärke auf 150") is None
    assert detect_fast_command("Lautstärke 300") is None


# ---------------------------------------------------------------------------
# Erkennung: Medien-Steuerung
# ---------------------------------------------------------------------------
def test_media_transport_fast_commands():
    assert detect_command("Mach Pause") == ("media_control", {"action": "play_pause"})
    assert detect_fast_command("Mach Pause") == ("media_control", {"action": "play_pause"})
    for text in ("Stopp die Musik", "Musik stoppen", "Stopp die Wiedergabe"):
        assert detect_command(text) == ("media_control", {"action": "stop"}), text
        assert detect_fast_command(text) == ("media_control", {"action": "stop"}), text
    for text in ("Nächster Song", "Next", "Nächsten Titel"):
        assert detect_command(text) == ("media_control", {"action": "next"}), text
        assert detect_fast_command(text) == ("media_control", {"action": "next"}), text
    for text in ("Vorheriger Song", "Prev", "Previous", "Letzter Song"):
        assert detect_command(text) == ("media_control", {"action": "previous"}), text
        assert detect_fast_command(text) == ("media_control", {"action": "previous"}), text


def test_starte_spotify_opens_app_not_media_control():
    assert detect_command("Starte Spotify") == ("open_app", {"name": "Spotify"})
    assert detect_fast_command("Starte Spotify") == (
        "open_app", {"name": "Spotify"})
    assert detect_command("Öffne Spotify") == ("open_app", {"name": "Spotify"})
    assert detect_command("Starte die Musik") == (
        "media_control", {"action": "play_pause"})
    assert detect_fast_command("Starte die Musik") == (
        "media_control", {"action": "play_pause"})
    # Modell-Fehlgriff media_control wird auf open_app umgebogen.
    assert agent_mod._reroute_tool_call(
        "Starte Spotify", "media_control", {"action": "play_pause"}
    ) == ("open_app", {"name": "Spotify"})
    # Normale Wiedergabe-Steuerung bleibt unangetastet.
    assert agent_mod._reroute_tool_call(
        "Spiele weiter", "media_control", {"action": "play_pause"}
    ) == ("media_control", {"action": "play_pause"})


# ---------------------------------------------------------------------------
# Erkennung: aktives Fenster / letzte Datei
# ---------------------------------------------------------------------------
def test_active_window_max_min_fast_commands():
    assert detect_command("Mach das Fenster groß") == (
        "window_control", {"action": "maximize"})
    assert detect_fast_command("Mach das Fenster groß") == (
        "window_control", {"action": "maximize"})
    assert detect_command("Mach das Fenster klein") == (
        "window_control", {"action": "minimize"})
    assert detect_fast_command("Mach das Fenster klein") == (
        "window_control", {"action": "minimize"})
    for text in ("Maximiere das Fenster", "Mach das aktive Fenster groß"):
        assert detect_command(text) == ("window_control", {"action": "maximize"}), text
        assert detect_fast_command(text) == ("window_control", {"action": "maximize"}), text
    for text in ("Minimiere das Fenster", "Mach das aktive Fenster klein"):
        assert detect_command(text) == ("window_control", {"action": "minimize"}), text
        assert detect_fast_command(text) == ("window_control", {"action": "minimize"}), text
    for text in ("Mach das Fenster bitte groß", "Mach das Fenster groß bitte",
                 "Maximiere das Fenster bitte"):
        assert detect_command(text) == ("window_control", {"action": "maximize"}), text
        assert detect_fast_command(text) == (
            "window_control", {"action": "maximize"}), text
    # Benannte Fenster bleiben bei maximize_window/minimize_window.
    assert detect_command("Mach den Brave Browser groß") == (
        "maximize_window", {"title": "Brave Browser"})


def test_latest_pdf_fast_commands():
    expected = ("get_latest_item", {"item_type": "datei", "category": "pdf"})
    for text in ("Suche meine letzte PDF", "Öffne die letzte PDF",
                 "Zeig mir die letzte PDF", "Suche meine letzte PDF-Datei",
                 "Finde meine neueste PDF", "Öffne bitte die letzte PDF",
                 "Öffne die letzte PDF bitte", "Suche bitte meine letzte PDF",
                 "Zeig mir bitte die letzte PDF"):
        assert detect_command(text) == expected, text
        assert detect_fast_command(text) == expected, text
    assert detect_command("Zeig mir das letzte Bild") == (
        "get_latest_item", {"item_type": "datei", "category": "bild"})
    assert detect_command("Öffne den letzten Ordner") == (
        "get_latest_item", {"item_type": "ordner"})
    assert detect_fast_command("Öffne den letzten Ordner") == (
        "get_latest_item", {"item_type": "ordner"})


# ---------------------------------------------------------------------------
# Frage- und Kettenschutz
# ---------------------------------------------------------------------------
def test_questions_and_chains_are_not_hijacked():
    texts = (
        "Wie stelle ich die Lautstärke auf 30?",
        "Kannst du die Lautstärke auf 30 stellen?",
        "Warum ist die Musik so leise?",
        "Wie lange läuft der Timer?",
        "Was macht der Timer?",
        "Wie funktioniert ein Timer?",
        "Mach die Lautstärke auf 30 und öffne Chrome",
        "Suche meine letzte PDF und fasse sie zusammen",
        "Mach das Fenster groß und öffne Chrome",
        "Stell einen Timer auf 5 Minuten und öffne Chrome",
        "Timer 5 Minuten, dann öffne Chrome",
        "Starte Spotify und rufe Mama an",
        "Starte Chrome und schalte das Licht aus",
        "Mach die Lautstärke auf 30 und stelle den Timer auf 5 Minuten",
    )
    for text in texts:
        assert detect_command(text) is None, text
        assert detect_fast_command(text) is None, text
        assert detect_timer_command(text) is None, text


def test_timer_rejects_questions_statements_negations_and_chains():
    for text in (
        "Erinnere mich nicht in 10 Minuten an den Tee",
        "Stell keinen Timer auf 5 Minuten",
        "Weck mich bitte nicht in 10 Minuten",
        "Ich habe einen Timer auf 5 Minuten gestellt",
        "Der Timer läuft noch 10 Minuten",
        "Timer noch 10 Minuten",
        "Erinnerst du dich an das Meeting in 10 Minuten?",
        "Stell einen Timer auf 5 Minuten und stelle die Lautstärke auf 30",
        "Stell einen Timer auf 5 Minuten; öffne Chrome",
        "Timer 5 Minuten, öffne Chrome",
    ):
        assert detect_timer_command(text) is None, text


def test_unclear_phrases_go_to_model():
    for text in ("Mach das Licht aus", "Mach die Musik aus", "Stell den Wecker auf 7 Uhr",
                 "Erinnere mich morgen an den Termin", "Timer 1 Sekunde", "Timer 13 Stunden"):
        assert detect_command(text) is None, text
        assert detect_fast_command(text) is None, text
        assert detect_timer_command(text) is None, text


# ---------------------------------------------------------------------------
# Timer-Erkennung (auch fuer getippt/Web/Telegram)
# ---------------------------------------------------------------------------
def test_timer_detection():
    assert detect_timer_command("Stell einen Timer auf 5 Minuten") == (300, "")
    assert detect_timer_command("Timer 10 Minuten") == (600, "")
    assert detect_timer_command("Wecke mich in 10 Minuten") == (600, "")
    assert detect_timer_command("Timer 1 Stunde 30 Minuten") == (5400, "")
    assert detect_timer_command("Stoppuhr 30 Sekunden") == (30, "")
    assert detect_timer_command("Timer 5 Minuten und Tee") == (300, "Tee")
    assert detect_timer_command("Timer 5 Minuten bitte") == (300, "")
    assert detect_timer_command("Stell mir bitte einen Timer auf 5 Minuten") == (300, "")
    seconds, note = detect_timer_command("Erinnere mich in 10 Minuten an den Tee")
    assert seconds == 600
    assert "Tee" in note and "Minuten" not in note
    seconds, note = detect_timer_command("Erinnere mich bitte in 10 Minuten an den Tee")
    assert seconds == 600
    assert "Tee" in note and "Minuten" not in note


# ---------------------------------------------------------------------------
# Rechte/Validierung ueber die echte Registry (ohne Ausfuehrung)
# ---------------------------------------------------------------------------
def test_detected_commands_are_valid_and_need_no_confirmation():
    registry = ToolRegistry(Settings())
    commands = (
        detect_command("Mach die Lautstärke auf 30"),
        detect_command("Sei still"),
        detect_command("Ton an"),
        detect_command("Mach die Musik lauter"),
        detect_command("Mach Pause"),
        detect_command("Stopp die Musik"),
        detect_command("Nächster Song"),
        detect_command("Mach das Fenster groß"),
        detect_command("Suche meine letzte PDF"),
        detect_command("Starte Spotify"),
    )
    for cmd in commands:
        assert cmd is not None
        tool_name, args = cmd
        ok, error = registry.validate(tool_name, dict(args))
        assert ok, (tool_name, args, error)
        assert registry.requires_confirmation(
            tool_name, dict(args), "gui") is False, (tool_name, args)


# ---------------------------------------------------------------------------
# Agent: Direktpfad ueber registry.execute, kein LLM
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text,expected", [
    ("Mach die Lautstärke auf 30", ("set_system_volume", {"volume": 30})),
    ("Sei still", ("mute_system", {"muted": "on"})),
    ("Mach Pause", ("media_control", {"action": "play_pause"})),
    ("Stopp die Musik", ("media_control", {"action": "stop"})),
    ("Mach das Fenster groß", ("window_control", {"action": "maximize"})),
    ("Suche meine letzte PDF",
     ("get_latest_item", {"item_type": "datei", "category": "pdf"})),
    ("Starte Spotify", ("open_app", {"name": "Spotify"})),
])
def test_agent_fastpath_uses_registry_execute_without_llm(text, expected):
    agent, client, registry, replies, errors = _make_agent()
    agent._process(text)
    assert client.requests == [], "Fastpath darf kein LLM fragen"
    assert registry.executed, "Tool muss ueber registry.execute laufen"
    name, args, source, confirm_approved = registry.executed[0]
    assert (name, args) == expected
    assert source == "gui"
    assert confirm_approved is False
    assert replies and not errors


def test_agent_starte_spotify_opens_app_directly():
    agent, client, registry, replies, errors = _make_agent()
    agent._process("Starte Spotify")
    assert client.requests == []
    assert registry.calls == [("open_app", {"name": "Spotify"})], registry.calls
    assert replies and not errors


@pytest.mark.parametrize("text", [
    "Wie stelle ich die Lautstärke auf 30?",
    "Mach die Lautstärke auf 30 und öffne Chrome",
    "Suche meine letzte PDF und fasse sie zusammen",
])
def test_agent_sends_questions_and_chains_to_llm(text):
    agent, client, registry, replies, errors = _make_agent(responses=["Fertig."])
    agent._process(text)
    assert registry.calls == [], "Frage/Kette darf nicht direkt ausgefuehrt werden"
    assert len(client.requests) == 1
    assert replies and replies[-1] == "Fertig."
    assert not errors


# ---------------------------------------------------------------------------
# Agent: Timer (getippt, Web, Telegram) + Ablaufmeldung
# ---------------------------------------------------------------------------
class _FakeTimer:
    instances = []

    def __init__(self, interval, function, args=(), kwargs=None):
        self.interval = interval
        self.function = function
        self.args = tuple(args or ())
        self.kwargs = dict(kwargs or {})
        self.daemon = False
        self.started = False
        _FakeTimer.instances.append(self)

    def start(self):
        self.started = True


@pytest.mark.parametrize("source", ["gui", "web", "telegram"])
def test_agent_timer_starts_without_llm(monkeypatch, source):
    _FakeTimer.instances = []
    monkeypatch.setattr(agent_mod.threading, "Timer", _FakeTimer)
    agent, client, registry, replies, errors = _make_agent(tools=[])
    agent._current_source = source
    agent._process("Erinnere mich in 10 Minuten an den Tee")

    assert client.requests == []
    assert len(_FakeTimer.instances) == 1
    timer = _FakeTimer.instances[0]
    assert timer.interval == 600
    assert timer.started is True and timer.daemon is True
    assert replies and "10 Minuten" in replies[0] and "Tee" in replies[0]
    assert any(a.get("tool") == "timer" and a.get("action") == "started"
               and a.get("source") == source for a in registry.audits)

    # Ablauf wird an die beim Start gespeicherte Quelle zugestellt
    # (reply_ready-Slots pruefen agent._current_source) und danach zurueckgesetzt.
    seen_sources = []
    agent.reply_ready.connect(lambda _text: seen_sources.append(agent._current_source))
    agent._current_source = "andere_quelle"
    timer.function(*timer.args)
    assert replies[-1] == "Der Timer ist abgelaufen: den Tee"
    assert seen_sources == [source], seen_sources
    assert agent._current_source == "andere_quelle"
    assert any(a.get("tool") == "timer" and a.get("action") == "ok"
               and a.get("args", {}).get("event") == "abgelaufen"
               for a in registry.audits)
    assert not errors


def test_agent_timer_chain_goes_to_llm(monkeypatch):
    _FakeTimer.instances = []
    monkeypatch.setattr(agent_mod.threading, "Timer", _FakeTimer)
    agent, client, registry, replies, errors = _make_agent(
        tools=[], responses=["Fertig."])
    agent._process("Stell einen Timer auf 5 Minuten und öffne Chrome")
    assert _FakeTimer.instances == []
    assert registry.calls == []
    assert len(client.requests) == 1
    assert replies and replies[-1] == "Fertig."
    assert not errors


# ---------------------------------------------------------------------------
# GUI: Instant-Tools und gemeinsamer Timer-Fastpath
# ---------------------------------------------------------------------------
def test_main_window_fastpath_configuration():
    for name in ("set_system_volume", "mute_system", "get_latest_item",
                 "media_control", "window_control", "open_app"):
        assert name in MainWindow._INSTANT_TOOLS, name
    dummy = object()
    assert MainWindow._match_timer_fastpath(
        dummy, "Stell einen Timer auf 5 Minuten") == (300, "")
    assert MainWindow._match_timer_fastpath(
        dummy, "Stell einen Timer auf 5 Minuten und öffne Chrome") is None
    assert MainWindow._match_timer_fastpath(
        dummy, "Wie lange läuft der Timer?") is None
