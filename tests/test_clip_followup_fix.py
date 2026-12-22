"""Regressionstests fuer den Clip-Gespraechsablauf:

* \"I clipped that\" / \"clip the last 15 seconds\" sind Clip-Befehle.
* Nach der Rueckfrage \"Soll ich den Clip oeffnen?\" oeffnet \"(Ey,) ja,
  oeffne den mal bitte\" den neuesten Clip - ohne LLM und ohne haengende
  ask_user-Warteschleife.
"""
from __future__ import annotations

import os
import sys
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

from jarvis.ai import command_fallback as cf
from jarvis.ai import agent as agent_mod
from jarvis.config.settings import Settings
from jarvis.tools import ask as ask_tools
from jarvis.tools import clip_tool
from jarvis.tools.registry import ToolRegistry


class _SilentLog:
    def info(self, *a, **k):
        pass

    info_ = info

    def warning(self, *a, **k):
        pass

    def error(self, *a, **k):
        pass

    def exception(self, *a, **k):
        pass

    def debug(self, *a, **k):
        pass


class _FakeClient:
    api_key = ""

    def set_cancel_event(self, event):
        return None

    def warmup(self):
        return None


def test_english_clip_variants_are_fast_commands():
    assert cf.detect_clip_command("I clipped that.") == ("clip", {"action": "save"})
    assert cf.detect_clip_command("I clip that") == ("clip", {"action": "save"})
    assert cf.detect_clip_command("clip the last 15 seconds") == (
        "clip", {"action": "save", "seconds": 15})
    assert cf.detect_clip_command("save the last twenty seconds") == (
        "clip", {"action": "save", "seconds": 20})
    assert cf.detect_clip_command("Ey, ja, öffne den mal bitte.") is None


def test_ask_cancel_unblocks_waiting_worker():
    assert not ask_tools.is_open()
    result = []

    def worker():
        result.append(ask_tools.ask("Wo liegt der Clip?", timeout=30.0))

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    for _ in range(100):
        if ask_tools.is_open():
            break
        threading.Event().wait(0.01)
    assert ask_tools.is_open()
    assert ask_tools.cancel() is True
    t.join(timeout=2.0)
    assert not t.is_alive()
    assert result == [""]
    assert not ask_tools.is_open()
    # Zweiter Abbruch ist harmlos.
    assert ask_tools.cancel() is False


def test_agent_clip_fastpath_offers_open_and_context_keeps_clip_tool(monkeypatch):
    monkeypatch.setattr(agent_mod, "log", _SilentLog())
    monkeypatch.setattr(agent_mod, "_play_clip_ack", lambda: None)
    monkeypatch.setattr(
        clip_tool, "clip_save",
        lambda seconds=None: (True, "Clip gespeichert: Vice_Clip_99.mp4"),
    )
    monkeypatch.setattr(agent_mod, "detect_timer_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_file_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_instant_safe", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_explicit_command", lambda _text: None)
    settings = Settings()
    settings.permission_max_tier = 3
    settings.require_confirmation = False
    settings.max_tool_steps = 4
    settings.history_limit = 8
    registry = ToolRegistry(settings)
    agent = agent_mod.Agent(_FakeClient(), registry, settings)
    replies = []
    agent.reply_ready.connect(replies.append)

    agent._process("I clipped that.")
    assert replies and "Clip gespeichert: Vice_Clip_99.mp4" in replies[-1]
    assert "Soll ich den Clip öffnen?" in replies[-1]

    # Folge-Befehl: Kontext-Nachfrage haengt \"clip\" an die Tool-Auswahl.
    query = agent._tool_query_with_context("Ey, ja, öffne den mal bitte.")
    assert "clip" in query.lower()
    selected = [t.name for t in registry.select_tools(query)]
    assert "clip" in selected
    # Ohne Clip-Angebot in der letzten Antwort wird nichts gekapert.
    agent.history.append({"role": "assistant", "content": "Alles erledigt."})
    assert agent._tool_query_with_context("Ey, ja, öffne den mal bitte.") == (
        "Ey, ja, öffne den mal bitte.")


def test_main_window_followup_regexes():
    from jarvis.gui.main_window import MainWindow

    for text in (
        "Ey, ja, öffne den mal bitte.",
        "ja öffne den",
        "Öffne den neuesten Clip",
        "Ja.",
        "ja bitte",
    ):
        assert (MainWindow._CLIP_OPEN_FOLLOWUP_RE.match(text)
                or MainWindow._CLIP_OPEN_YES_RE.match(text)), text
    for text in (
        "Öffne Chrome",
        "Ich habe Jarvis etwas gesagt",
        "öffne den mal bitte äh nein",
    ):
        assert not (MainWindow._CLIP_OPEN_FOLLOWUP_RE.match(text)
                    or MainWindow._CLIP_OPEN_YES_RE.match(text)), text
