"""Tests fuer Anruf-Hub, Auflegen-Werkzeuge, Call-Rechte und Stimmen-Migration."""
from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

import pytest

os.environ["JARVIS_NO_CONFIG_WRITE"] = "1"
sys.path.insert(0, ".")


@pytest.fixture(autouse=True)
def _isolate_root(tmp_path, monkeypatch):
    """Eigener Datenordner pro Test, auch wenn settings schon importiert ist."""
    import jarvis.config.settings as settings_mod

    monkeypatch.setenv("JARVIS_ROOT", str(tmp_path))
    monkeypatch.setattr(settings_mod, "JARVIS_ROOT", str(tmp_path))


def test_call_hub_settings_and_cooldown():
    from jarvis.bridge.call_hub import CallHub

    settings = SimpleNamespace(
        call_auto_enabled=False,
        call_auto_silent=True,
        call_auto_cooldown_minutes=15,
    )
    hub = CallHub(settings)

    ok, msg, call = hub.request_call("Test", source="agent")
    assert not ok and call is None and "ausgeschaltet" in msg, msg
    ok, msg, call = hub.request_call("Test manuell", source="manual", silent=False)
    assert ok and call and call["silent"] is False, msg
    assert hub.get_incoming()["id"] == call["id"]
    assert hub.dismiss(call["id"]) is True
    assert hub.get_incoming() is None

    settings.call_auto_enabled = True
    ok, msg, call = hub.request_call("Wichtiges Problem", source="agent")
    assert ok and call and call["silent"] is True, msg
    ok2, msg2, call2 = hub.request_call("Noch etwas", source="agent")
    assert not ok2 and call2 is None and "klingelt" in msg2, msg2
    assert hub.take_incoming("falsche-id") is None
    taken = hub.take_incoming(call["id"])
    assert taken and taken["reason"] == "Wichtiges Problem"
    assert hub.get_incoming() is None

    ok3, msg3, call3 = hub.request_call("Nochmal", source="agent")
    assert not ok3 and call3 is None and "Cooldown" in msg3, msg3
    ok4, msg4, call4 = hub.request_call("Manuell", source="manual")
    assert ok4 and call4, msg4
    hub.dismiss(call4["id"])

    settings.call_auto_cooldown_minutes = 0
    ok5, msg5, call5 = hub.request_call("Spaeter", source="agent")
    assert ok5, msg5
    hub.dismiss(call5["id"])

    calls = []
    fake_session = SimpleNamespace(request_hangup=lambda: calls.append("hangup"))
    assert hub.request_hangup() is False
    hub.attach_session(fake_session)
    assert hub.has_session() and hub.request_hangup() is True
    hub.detach_session(fake_session)
    assert not hub.has_session() and calls == ["hangup"]


def test_registry_allows_call_source_and_google_calendar():
    from jarvis.config.settings import Settings
    from jarvis.tools.registry import (
        KNOWN_SOURCES,
        TIER_MODIFY,
        TOOL_TIERS,
        Tool,
        ToolRegistry,
    )

    settings = Settings()
    settings.require_confirmation = True
    settings.remote_web_max_tier = 1
    registry = ToolRegistry(settings)
    assert "call" in KNOWN_SOURCES
    assert "call_control" in TOOL_TIERS and "call_user" in TOOL_TIERS

    probe = Tool(name="__probe_call_modify__", description="d", parameters={},
                 required=[], func=lambda: (True, "ok"), tier=TIER_MODIFY)
    registry._add(probe)
    ok, msg = registry.execute(probe.name, {}, source="call")
    assert ok, msg
    ok_web, msg_web = registry.execute(probe.name, {}, source="web")
    assert not ok_web and "gesperrt" in msg_web, msg_web
    # Bestaetigung hebt die harte Rechte-Grenze nicht auf.
    ok_web2, msg_web2 = registry.execute(probe.name, {}, source="web",
                                         confirm_approved=True)
    assert not ok_web2 and "gesperrt" in msg_web2, msg_web2

    kalender = registry.get("google_kalender")
    assert kalender is not None, "google_kalender fehlt"
    assert kalender.tier == TIER_MODIFY, kalender.tier
    assert registry._permission_denial(kalender, "call", False) is None
    assert registry._permission_denial(kalender, "web", False) is not None


def test_call_tools_registration_and_hub_actions():
    from jarvis.bridge.call_hub import CallHub
    from jarvis.bridge.web_bridge import WebBridge
    from jarvis.config.settings import Settings
    from jarvis.tools.registry import ToolRegistry

    settings = Settings()
    settings.call_auto_enabled = True
    settings.call_auto_silent = False
    settings.call_auto_cooldown_minutes = 0
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    hub = CallHub(settings)
    fake = SimpleNamespace(agent=SimpleNamespace(registry=registry), _call_hub=hub)
    WebBridge._register_call_tools(fake)
    assert registry.get("call_control") is not None
    assert registry.get("call_user") is not None

    ok, msg = registry.execute("call_user", {"reason": "Drucker ist leer"}, source="gui")
    assert ok, msg
    pending = hub.get_incoming()
    assert pending and pending["reason"] == "Drucker ist leer" and pending["silent"] is False

    hung_up = []
    session = SimpleNamespace(request_hangup=lambda: hung_up.append(True))
    hub.attach_session(session)
    ok, msg = registry.execute("call_control", {"action": "hangup"}, source="call")
    assert ok and hung_up == [True], msg
    hub.detach_session(session)
    ok, msg = registry.execute("call_control", {"action": "hangup"}, source="call")
    assert not ok and "kein aktiver" in msg.lower(), msg


def test_call_prompt_and_settings_migration():
    from jarvis.ai.system_prompt import build_system_prompt, runtime_block
    from jarvis.config.settings import Settings, config_path, data_dir

    old = {
        "tts_engine": "edge",
        "tts_edge_voice": "de-DE-ConradNeural",
        "tts_pitch": 0,
        "tts_warmth": 50,
        "llm_mode": "api",
    }
    os.makedirs(data_dir(), exist_ok=True)
    with open(config_path(), "w", encoding="utf-8") as fh:
        json.dump(old, fh)
    settings = Settings.load()
    assert settings.tts_edge_voice == "de-DE-FlorianMultilingualNeural"
    assert settings.tts_pitch == -2 and settings.tts_warmth == 70
    assert settings.call_auto_enabled is True
    assert settings.call_auto_silent is False
    assert settings.call_auto_cooldown_minutes == 15
    # Datei bleibt unberuehrt (kein Speichern beim Laden).
    with open(config_path(), "r", encoding="utf-8") as fh:
        assert json.load(fh) == old

    compact = build_system_prompt("[]", "leg auf", tools_enabled=True,
                                  compact=True, call_mode=True,
                                  runtime=runtime_block(settings))
    assert "# Live-Telefonat" in compact and "call_control" in compact
    normal = build_system_prompt("[]", "wie geht es dir", tools_enabled=True,
                                 compact=True, call_mode=False,
                                 runtime=runtime_block(settings))
    assert "# Live-Telefonat" not in normal
    assert "Anrufe: automatische Anrufe an" in normal


if __name__ == "__main__":
    test_call_hub_settings_and_cooldown()
    test_registry_allows_call_source_and_google_calendar()
    test_call_tools_registration_and_hub_actions()
    test_call_prompt_and_settings_migration()
    print("test_call_features OK")
