"""Tests fuer Schritt 4: Gruppen-Tools Teil 1.

window, app, volume, media und screen sind sichtbare Gruppen-Tools mit
action-Enum (Kurzbeschreibung pro Wert) und Beschreibung nach dem Schema
"Wann benutzen / wann nicht". Die alten Handler bleiben erhalten und werden
ueber den Alias-Layer mit Policy (Stufe, Bestaetigung, Audit) pro Action
aufgerufen.
"""
from __future__ import annotations

import json
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

import pytest

import jarvis.tools.registry as registry_module
from jarvis.config.settings import Settings
from jarvis.tools import system_tools
from jarvis.tools.registry import (
    TIER_DESTRUCTIVE,
    TIER_MODIFY,
    TIER_READ,
    TOOL_GROUP_ALIASES,
    TOOL_GROUP_DYNAMIC_ALIASES,
    Tool,
    ToolRegistry,
)


VISIBLE_GROUPS = ("window", "app", "volume", "media", "screen")

EXPECTED_ACTIONS = {
    "window": {
        "active", "focus", "maximize", "minimize", "restore", "close",
        "move_to_monitor", "move_resize", "move_windows_to_monitor",
        "list", "always_on_top", "fullscreen", "switch_window",
        "show_desktop",
    },
    "app": {"open", "close", "start", "open_path", "open_url", "close_all",
            "list_installed", "find_installed"},
    "volume": {
        "set_volume", "get_volume", "mute", "set_app_volume", "mute_app",
        "set_active_volume", "microphone_mute", "list_audio_apps",
        "list_devices", "set_device",
    },
    "media": {
        "play_music", "play_local", "pause_local", "resume_local",
        "stop_local", "next_local", "play_pause", "play", "pause", "stop",
        "next", "previous", "forward", "back", "volume_up", "volume_down",
        "mute", "seek",
    },
    "screen": {
        "screenshot", "read_screen", "look_at_screen", "analyze_image",
        "set_brightness", "adjust_brightness", "get_brightness",
        "list_monitors",
    },
}

EXPECTED_UNION_PARAMS = {
    "window": {"title", "monitor", "fullscreen", "x", "y", "width",
               "height", "von", "nach", "on"},
    "app": {"name", "program", "arguments", "path", "url",
            "query", "category", "limit"},
    "volume": {"volume", "muted", "app_name", "state", "device", "direction"},
    "media": {"query", "source", "path", "amount", "seconds"},
    "screen": {"monitor", "question", "pfad", "frage", "level", "delta"},
}

OLD_TO_GROUP = {
    # window
    "get_active_window": ("window", "active"),
    "focus_window": ("window", "focus"),
    "maximize_window": ("window", "maximize"),
    "minimize_window": ("window", "minimize"),
    "restore_window": ("window", "restore"),
    "close_window": ("window", "close"),
    "move_window_to_monitor": ("window", "move_to_monitor"),
    "move_resize_window": ("window", "move_resize"),
    "move_windows_to_monitor": ("window", "move_windows_to_monitor"),
    "list_windows": ("window", "list"),
    "set_always_on_top": ("window", "always_on_top"),
    # app
    "open_app": ("app", "open"),
    "close_app": ("app", "close"),
    "start_program": ("app", "start"),
    "open_path": ("app", "open_path"),
    "open_url": ("app", "open_url"),
    "close_all_apps": ("app", "close_all"),
    # volume
    "set_system_volume": ("volume", "set_volume"),
    "get_system_volume": ("volume", "get_volume"),
    "mute_system": ("volume", "mute"),
    "set_app_volume": ("volume", "set_app_volume"),
    "mute_app": ("volume", "mute_app"),
    "set_active_window_volume": ("volume", "set_active_volume"),
    "set_microphone_mute": ("volume", "microphone_mute"),
    "list_audio_apps": ("volume", "list_audio_apps"),
    # media
    "play_music": ("media", "play_music"),
    "play_local_music": ("media", "play_local"),
    "pause_local_music": ("media", "pause_local"),
    "resume_local_music": ("media", "resume_local"),
    "stop_local_music": ("media", "stop_local"),
    "next_local_music": ("media", "next_local"),
    "media_seek": ("media", "seek"),
    # screen
    "screenshot": ("screen", "screenshot"),
    "read_screen": ("screen", "read_screen"),
    "look_at_screen": ("screen", "look_at_screen"),
    "bild_analysieren": ("screen", "analyze_image"),
    "set_brightness": ("screen", "set_brightness"),
    "adjust_brightness": ("screen", "adjust_brightness"),
    "get_brightness": ("screen", "get_brightness"),
    "list_monitors": ("screen", "list_monitors"),
}


def _capture_audit(monkeypatch):
    entries = []

    def fake_write(action, source, tool, args=None, ok=False, error=None,
                   confirm=None, verified=None, tier=None,
                   group=None, tool_action=None):
        entries.append({
            "action": action, "source": source, "tool": tool,
            "args": args, "ok": ok, "error": error, "confirm": confirm,
            "verified": verified, "tier": tier, "group": group,
            "tool_action": tool_action,
        })
        return True

    monkeypatch.setattr(registry_module, "write_action_audit", fake_write)
    return entries


# ---------------------------------------------------------------------------
# Sichtbare Gruppen-Tools, Enum, Kurzbeschreibungen, "Wann benutzen / wann nicht"
# ---------------------------------------------------------------------------
def test_visible_group_tools_enum_descriptions_and_params():
    registry = ToolRegistry(Settings())
    names = set(registry.names)
    specs = {s["name"]: s for s in json.loads(
        registry.specs_json(full=True))}
    compact_names = {s["name"] for s in json.loads(
        registry.specs_json(compact=True, full=True))}

    for group in VISIBLE_GROUPS:
        assert group in names
        assert group in specs
        assert group in compact_names
        wrapper = registry.get(group)
        assert wrapper is registry._tools[group]
        assert wrapper.required == ["action"]
        schema = wrapper.parameters["action"]
        assert schema["type"] == "string"
        assert len(schema["enum"]) == len(set(schema["enum"]))
        assert set(schema["enum"]) == EXPECTED_ACTIONS[group]
        assert "Aktion:" in schema["description"]
        for action in schema["enum"]:
            marker = f"'{action}' ="
            assert marker in schema["description"], (group, action)
            after = schema["description"].split(marker, 1)[1].split(";", 1)[0]
            assert after.strip(), (group, action)
        # Vereinigte Parameter der Actions (action nur einmal, ohne Duplikate).
        params = set(wrapper.parameters) - {"action"}
        assert params == EXPECTED_UNION_PARAMS[group], group
        assert "action" not in registry._merge_group_parameters(
            list(registry._groups[group].items()))
        # Beschreibung nach Schema "Wann benutzen / wann nicht".
        desc = wrapper.description.lower()
        assert "wann benutzen:" in desc, group
        assert "wann nicht:" in desc, group
        assert len(wrapper.description) <= 150, group
        assert len(specs[group]["description"]) == len(wrapper.description.strip())
        # Wrapper-Funktion ist nur ein Fallback und fuehrt nie eine Action aus.
        ok, msg = wrapper.func()
        assert ok is False and "braucht eine gueltige Aktion" in msg

    # Wrapper-Stufen = hoechste Stufe ihrer Actions (nicht pauschal gleich).
    assert registry._tools["window"].tier == TIER_MODIFY
    assert registry._tools["app"].tier == TIER_DESTRUCTIVE
    assert registry._tools["volume"].tier == TIER_MODIFY
    assert registry._tools["media"].tier == TIER_MODIFY
    assert registry._tools["screen"].tier == TIER_MODIFY
    assert registry.tier_of("window", {"action": "list"}) == TIER_READ
    assert registry.tier_of("app", {"action": "close_all"}) == TIER_DESTRUCTIVE
    assert registry.tier_of("screen", {"action": "get_brightness"}) == TIER_READ

    # Der media-Action-Parameter amount ist integer und optional.
    forward = registry.get("media", {"action": "forward"})
    assert forward.name == "media_control"
    assert forward.parameters["amount"]["type"] == "integer"
    assert "amount" not in forward.required


def test_group_validation_action_arg_aliases_and_errors():
    registry = ToolRegistry(Settings())

    # Arg-Alias der alten Tools gilt auch fuer Gruppenaufrufe.
    args = {"action": "focus", "query": "Chrome"}
    ok, msg = registry.validate("window", args)
    assert ok, (ok, msg)
    assert args.get("title") == "Chrome" and "query" not in args

    # Alte Namen bleiben sichtbar (Kompatibilitaet mit Prompt/Presets).
    names = set(registry.names)
    spec_names = {s["name"] for s in json.loads(
        registry.specs_json(full=True))}
    for old in OLD_TO_GROUP:
        assert old in names, old
        assert old in spec_names, old
        assert registry.get(old) is not None, old

    # Fehlende/ungueltige Action wird sauber abgelehnt.
    ok, msg = registry.validate("window", {})
    assert not ok and "Fehlende Aktion" in msg
    ok, msg = registry.validate("window", {"action": "gibtsnicht"})
    assert not ok and "Unbekannte Aktion" in msg
    ok, msg = registry.validate("app", {"action": "open"})
    assert not ok and "name" in msg

    # Wrapper ohne Argumente (interner Lookup) vs. Action-Lookup.
    assert registry.get("window") is registry._tools["window"]
    assert registry.get("window", {"action": "list"}) is registry._tools[
        "list_windows"]
    ok, msg = registry.execute("window", {}, source="gui")
    assert not ok and "Fehlende Aktion" in msg
    ok, msg = registry.execute("window", {"action": "gibtsnicht"},
                               source="gui")
    assert not ok and "Unbekannte Aktion" in msg


# ---------------------------------------------------------------------------
# Zuordnung alte Handler -> Gruppe/Action, dynamische control-Aliase
# ---------------------------------------------------------------------------
def test_old_tools_map_to_group_actions_and_keep_handlers():
    registry = ToolRegistry(Settings())

    for old, (group, action) in OLD_TO_GROUP.items():
        tool = registry.get(old)
        assert tool is not None, old
        assert registry.resolve_alias(old) == (group, action), old
        assert registry._groups[group][action] is tool, old
        assert tool.group == group and tool.action == action, old
        assert registry.tier_of(old) == tool.tier, old
        assert old in registry.names, old

    assert TOOL_GROUP_DYNAMIC_ALIASES == {
        "window_control": "window",
        "media_control": "media",
    }

    # window_control bleibt als dynamisches Alt-Tool erhalten, gueltige
    # Actions werden auf die neuen Fenster-Actions aufgeloest.
    assert registry.get("window_control").name == "window_control"
    assert "action" in registry.get("window_control").parameters
    for action in ("fullscreen", "switch_window", "show_desktop"):
        tool = registry._groups["window"][action]
        assert tool.name == "window_control", action
        assert registry.resolve_alias(
            "window_control", {"action": action}) == ("window", action)
    assert registry.resolve_alias("window_control", {"action": "maximize"}) == (
        "window", "maximize")
    assert registry._groups["window"]["maximize"] is registry._tools[
        "maximize_window"]
    assert registry.resolve_alias(
        "window_control", {"action": "ungueltig"}) is None

    # media_control bleibt dynamisch; play/pause/... nutzen den alten Handler,
    # play_music bleibt der eigene Musik-Handler (keine Kollision).
    assert registry.get("media_control").name == "media_control"
    assert "action" in registry.get("media_control").parameters
    for action in ("play_pause", "play", "pause", "stop", "next", "previous",
                   "forward", "back", "volume_up", "volume_down", "mute"):
        tool = registry._groups["media"][action]
        assert tool.name == "media_control", action
        assert registry.resolve_alias(
            "media_control", {"action": action}) == ("media", action)
    assert registry._groups["media"]["play_music"] is registry._tools[
        "play_music"]
    assert registry.resolve_alias(
        "media_control", {"action": "forward", "amount": 20}) == (
        "media", "forward")
    assert registry.resolve_alias("media_control") is None
    assert registry.resolve_alias(
        "media_control", {"action": "play_music"}) is None
    ok, _msg = registry.validate("media_control", {"action": "play_music"})
    assert not ok

    # control-Tools, die nicht in den Gruppen sind, bleiben unveraendert.
    assert registry.resolve_alias("pc_control", {"action": "click"}) == (
        "pc_control", "click")
    assert registry.resolve_alias("close_tab", {}) == (
        "browser_control", "close_tab")


# ---------------------------------------------------------------------------
# Ausfuehrung ueber alte Handler + Audit + Bestaetigung pro Action
# ---------------------------------------------------------------------------
def test_group_execution_uses_old_handlers_and_per_action_policy(monkeypatch):
    settings = Settings()
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    entries = _capture_audit(monkeypatch)
    calls = []

    def fake_open(name):
        calls.append(("open", name))
        return True, "geoeffnet"

    def fake_close(name):
        calls.append(("close", name))
        return True, "geschlossen"

    def fake_close_all():
        calls.append(("close_all",))
        return True, "alle geschlossen"

    def fake_list():
        calls.append(("list",))
        return True, "Fenster"

    def fake_mic(state):
        calls.append(("mic", state))
        return True, "Mikrofon"

    def fake_screenshot():
        calls.append(("screenshot",))
        return True, "Screenshot gespeichert"

    for tool_name, fake in (
        ("open_app", fake_open), ("close_app", fake_close),
        ("close_all_apps", fake_close_all), ("list_windows", fake_list),
        ("set_microphone_mute", fake_mic), ("screenshot", fake_screenshot),
    ):
        tool = registry._tools[tool_name]
        monkeypatch.setattr(tool, "func", fake)
        # Alte Verify-Callbacks wuerden echte App-Zustaende pruefen.
        monkeypatch.setattr(tool, "verify", False)

    # Bestaetigung gilt pro Action, nicht pauschal fuer die Gruppe "app".
    assert registry.requires_confirmation(
        "app", {"action": "open", "name": "Rechner"}, "gui") is False
    assert registry.requires_confirmation(
        "app", {"action": "close", "name": "Rechner"}, "gui") is True
    assert registry.requires_confirmation(
        "app", {"action": "close_all"}, "gui") is True
    assert registry.requires_confirmation(
        "volume", {"action": "set_volume", "volume": 10}, "web") is False
    assert registry.requires_confirmation(
        "volume", {"action": "microphone_mute", "state": "on"},
        "web") is True
    assert registry.requires_confirmation(
        "screen", {"action": "analyze_image"}, "web") is False
    assert registry.requires_confirmation(
        "screen", {"action": "set_brightness", "level": 50}, "web") is True

    # app/open: ohne Rueckfrage, old handler open_app, Audit pro Action.
    ok, msg = registry.execute("app", {"action": "open", "name": "Rechner"},
                               source="gui")
    assert ok and calls[-1] == ("open", "Rechner"), (ok, msg)
    done = entries[-1]
    assert done["action"] == "ok" and done["tool"] == "open_app"
    assert done["group"] == "app" and done["tool_action"] == "open"
    assert done["tier"] == TIER_MODIFY
    assert "action" not in calls[-1]

    # app/close: ueber Remote-Quelle ohne Freigabe abgelehnt, mit Freigabe
    # alter close_app-Handler (Bestätigung gilt pro Action, nicht fuer app).
    n_calls = len(calls)
    ok, msg = registry.execute("app", {"action": "close", "name": "Rechner"},
                               source="web")
    assert not ok and "Bestaetigung" in msg
    assert len(calls) == n_calls
    ok, msg = registry.execute("app", {"action": "close", "name": "Rechner"},
                               source="web", confirm_approved=True)
    assert ok and calls[-1] == ("close", "Rechner"), (ok, msg)
    done = entries[-1]
    assert done["action"] == "ok" and done["tool"] == "close_app"
    assert done["group"] == "app" and done["tool_action"] == "close"
    assert done["confirm"] is True and done["tier"] == TIER_MODIFY

    # app/close_all: Stufe 3, Bestaetigung, alter close_all_apps-Handler.
    ok, msg = registry.execute("app", {"action": "close_all"}, source="gui")
    assert not ok and len(calls) == n_calls + 1
    ok, msg = registry.execute("app", {"action": "close_all"}, source="gui",
                               confirm_approved=True)
    assert ok and calls[-1] == ("close_all",), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "close_all_apps" and done["group"] == "app"
    assert done["tool_action"] == "close_all"
    assert done["tier"] == TIER_DESTRUCTIVE and done["confirm"] is True

    # Alter Name laeuft weiter ueber den Alias-Layer.
    ok, msg = registry.execute("open_app", {"name": "Notizen"}, source="gui")
    assert ok and calls[-1] == ("open", "Notizen"), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "open_app" and done["group"] == "app"
    assert done["tool_action"] == "open"

    # window/list: Stufe 1, alter list_windows-Handler.
    ok, msg = registry.execute("window", {"action": "list"}, source="gui")
    assert ok and calls[-1] == ("list",), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "list_windows" and done["group"] == "window"
    assert done["tool_action"] == "list" and done["tier"] == TIER_READ

    # volume/microphone_mute: alter Handler, Audit pro Action.
    ok, msg = registry.execute(
        "volume", {"action": "microphone_mute", "state": "on"}, source="gui")
    assert ok and calls[-1] == ("mic", "on"), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "set_microphone_mute" and done["group"] == "volume"
    assert done["tool_action"] == "microphone_mute"
    assert done["tier"] == TIER_MODIFY

    # screen/screenshot: Stufe 1, alter screenshot-Handler.
    ok, msg = registry.execute("screen", {"action": "screenshot"},
                               source="gui")
    assert ok and calls[-1] == ("screenshot",), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "screenshot" and done["group"] == "screen"
    assert done["tool_action"] == "screenshot" and done["tier"] == TIER_READ


def test_control_group_actions_call_old_system_handlers(monkeypatch):
    registry = ToolRegistry(Settings())
    entries = _capture_audit(monkeypatch)
    calls = []

    def fake_window_control(action):
        calls.append(("window", action))
        return True, f"window:{action}"

    def fake_media_control(action, amount=10):
        calls.append(("media", action, amount))
        return True, f"media:{action}"

    monkeypatch.setattr(system_tools, "window_control", fake_window_control)
    monkeypatch.setattr(system_tools, "media_control", fake_media_control)

    ok, msg = registry.execute("window", {"action": "fullscreen"},
                               source="gui")
    assert ok and calls[-1] == ("window", "fullscreen"), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "window_control" and done["group"] == "window"
    assert done["tool_action"] == "fullscreen"
    assert done["tier"] == TIER_MODIFY

    ok, msg = registry.execute("media", {"action": "forward", "amount": 25},
                               source="gui")
    assert ok and calls[-1] == ("media", "forward", 25), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "media_control" and done["group"] == "media"
    assert done["tool_action"] == "forward"
    assert done["tier"] == TIER_MODIFY

    # Ohne amount nutzt forward den bisherigen Standardwert 10.
    ok, msg = registry.execute("media", {"action": "forward"}, source="gui")
    assert ok and calls[-1] == ("media", "forward", 10), (ok, msg)

    ok, msg = registry.execute("media_control", {"action": "play_pause"},
                               source="gui")
    assert ok and calls[-1] == ("media", "play_pause", 10), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "media_control" and done["group"] == "media"
    assert done["tool_action"] == "play_pause"


# ---------------------------------------------------------------------------
# Agent: Policy-/Anzeige-Aufloesung mit Argumenten (Test-Fakes tolerant)
# ---------------------------------------------------------------------------
def test_agent_tool_for_call_resolves_group_action_and_tolerates_fakes():
    from jarvis.ai.agent import Agent

    registry = ToolRegistry(Settings())
    dummy = SimpleNamespace(registry=registry)
    active = Agent._tool_for_call(dummy, "window", {"action": "list"})
    assert active is registry._tools["list_windows"]
    closing = Agent._tool_for_call(
        dummy, "app", {"action": "close", "name": "Rechner"})
    assert closing is registry._tools["close_app"] and closing.risky is True
    # Ohne Action liefert der Lookup den Wrapper (kein Absturz).
    assert Agent._tool_for_call(dummy, "window", {}) is registry._tools[
        "window"]

    class MultiArgFake:
        def __init__(self):
            self.calls = []

        def get(self, *args):
            self.calls.append(args)
            return "TOOL"

    class OneArgFake:
        def __init__(self):
            self.calls = []

        def get(self, name):
            self.calls.append(name)
            return "TOOL1"

    multi = MultiArgFake()
    assert Agent._tool_for_call(
        SimpleNamespace(registry=multi), "app", {"action": "open"}) == "TOOL"
    assert multi.calls == [("app", {"action": "open"})]

    one = OneArgFake()
    assert Agent._tool_for_call(
        SimpleNamespace(registry=one), "app", {"action": "open"}) == "TOOL1"
    assert one.calls == ["app"]


# ---------------------------------------------------------------------------
# Kompakter Prompt-Pfad und gefilterte Gruppenauswahl
# ---------------------------------------------------------------------------
def test_compact_specs_keep_group_description_and_action_descriptions():
    registry = ToolRegistry(Settings())
    full = {s["name"]: s for s in json.loads(
        registry.specs_json(only=list(VISIBLE_GROUPS)))}
    compact = {s["name"]: s for s in json.loads(
        registry.specs_json(compact=True, only=list(VISIBLE_GROUPS)))}

    for group in VISIBLE_GROUPS:
        assert len(compact[group]["description"]) <= 150
        assert compact[group]["description"] == full[group]["description"]
        cdesc = compact[group]["description"].lower()
        assert "wann benutzen:" in cdesc and "wann nicht:" in cdesc, group
        caction = compact[group]["parameters"]["properties"]["action"]
        faction = full[group]["parameters"]["properties"]["action"]
        assert caction["enum"] == faction["enum"]
        assert set(caction["enum"]) == EXPECTED_ACTIONS[group]
        # Anders als bei normalen Tools wird die action-Beschreibung im
        # Compact-Modus nicht auf 90 Zeichen gekuerzt.
        assert caction["description"] == faction["description"]
        for action in caction["enum"]:
            marker = f"'{action}' ="
            assert marker in caction["description"], (group, action)
            short = caction["description"].split(marker, 1)[1]
            short = short.split(";", 1)[0].strip()
            assert short, (group, action)


def test_select_tools_and_compact_query_cover_group_keywords():
    registry = ToolRegistry(Settings())
    cases = {
        "Lautstärke leiser": {"volume"},
        "Mach bitte Spotify auf": {"app", "media"},
        "Öffne mir Spotify": {"app", "media"},
        "Fenster minimieren": {"window"},
        "Screenshot machen": {"screen"},
        "Musik pause": {"media"},
        "Helligkeit dunkler": {"screen"},
        "Mikrofon stumm": {"volume"},
        "Öffne Chrome": {"app"},
        "Spiele Musik": {"media"},
    }
    for query, expected_groups in cases.items():
        selected = {t.name for t in registry.select_tools(query)}
        groups = selected & set(VISIBLE_GROUPS)
        assert groups == expected_groups, (query, groups)
        specs = {s["name"]: s for s in json.loads(
            registry.specs_json(compact=True, query=query))}
        for group in expected_groups:
            assert group in specs, (query, group)
            spec = specs[group]
            desc = spec["description"].lower()
            assert "wann benutzen:" in desc and "wann nicht:" in desc, (
                query, group)
            action_desc = spec["parameters"]["properties"]["action"][
                "description"]
            for action in EXPECTED_ACTIONS[group]:
                assert f"'{action}' =" in action_desc, (query, group, action)
    # "Wann nicht"-Erwaehnungen (z. B. "Fenster") duerfen nicht alle
    # Gruppen gleichzeitig auswaehlen.
    selected = {t.name for t in registry.select_tools("Fenster minimieren")}
    assert selected & set(VISIBLE_GROUPS) == {"window"}


# ---------------------------------------------------------------------------
# Plattformfilter fuer Enums
# ---------------------------------------------------------------------------
def test_platform_filter_removes_unavailable_actions_from_enum(monkeypatch):
    def make_tool(name, desc):
        return Tool(name=name, description=desc, parameters={}, required=[],
                    func=lambda: (True, "ok"), tier=TIER_MODIFY)

    # Linux-Simulation: click_ui_element (Windows-UIA) fehlt in der Enum.
    monkeypatch.setattr(registry_module, "_tool_available_on_platform",
                        lambda name: name != "click_ui_element")
    registry = ToolRegistry(Settings())
    before_input_click = registry._groups["input"]["click"]
    click_tool = make_tool("click_ui_element", "UI-Element klicken")
    active_tool = make_tool("demo_active", "Demo aktiv")
    wrapper = registry.register_group(
        "demo_ui",
        {"click": click_tool, "active": active_tool},
        visible=True,
        description="Wann benutzen: Demo. Wann nicht: Demo.",
        action_descriptions={"click": "UI klicken", "active": "aktiv lesen"},
    )
    assert wrapper is not None
    schema = wrapper.parameters["action"]
    assert schema["enum"] == ["active"]
    assert "'click'" not in schema["description"]
    assert "'active' = aktiv lesen" in schema["description"]
    assert "click" not in registry._groups["demo_ui"]
    assert registry._groups["demo_ui"]["active"] is active_tool
    assert click_tool.group == "" and click_tool.action == ""
    # Bestehende Zuordnung des Windows-Tools bleibt unberuehrt (Schritt 5:
    # plattformfremde UI-Tools landen nicht in der Gruppe "ui").
    assert registry._groups["input"]["click"] is before_input_click
    assert registry.resolve_alias("click_ui_element") is None
    assert registry.get("click_ui_element") is registry._tools[
        "click_ui_element"]
    ok, msg = registry.validate("demo_ui", {"action": "click"})
    assert not ok and "Unbekannte Aktion" in msg

    # Windows-Simulation: beide Actions sind verfuegbar und im Enum.
    monkeypatch.setattr(registry_module, "_tool_available_on_platform",
                        lambda name: True)
    registry_win = ToolRegistry(Settings())
    click_win = make_tool("click_ui_element", "UI-Element klicken")
    active_win = make_tool("demo_active", "Demo aktiv")
    wrapper_win = registry_win.register_group(
        "demo_ui_win",
        {"click": click_win, "active": active_win},
        visible=True,
        description="Wann benutzen: Demo. Wann nicht: Demo.",
        action_descriptions={"click": "UI klicken", "active": "aktiv lesen"},
    )
    assert wrapper_win is not None
    assert wrapper_win.parameters["action"]["enum"] == ["click", "active"]

    # Sichtbare Gruppe braucht eine Beschreibung; ungueltige Registrierung
    # hinterlaesst keinen Teilzustand.
    fresh = ToolRegistry(Settings())
    t = make_tool("fresh_action", "frisch")
    with pytest.raises(ValueError):
        fresh.register_group("no_desc", {"do": t}, visible=True)
    assert "no_desc" not in fresh._groups
    assert t.group == "" and t.action == ""
    with pytest.raises(ValueError):
        fresh.register_group("empty_desc", {}, visible=True,
                             description="Wann benutzen: x. Wann nicht: y.")


# ---------------------------------------------------------------------------
# Abgrenzung: set_radio (system, Stufe 3), Stimmen, input/browser/pc einzeln
# ---------------------------------------------------------------------------
def test_radio_voice_and_standalone_control_tools():
    registry = ToolRegistry(Settings())
    names = set(registry.names)

    # set_radio gehoert spaeter zu system (Stufe 3), nicht in media.
    assert "radio" not in registry._tools["media"].parameters["action"]["enum"]
    assert "set_radio" not in registry._tools["media"].parameters["action"]["enum"]
    assert registry.resolve_alias("set_radio") == ("system", "radio")
    assert registry._groups["system"]["radio"].tier == TIER_DESTRUCTIVE
    assert registry.tier_of("set_radio") == TIER_DESTRUCTIVE

    # Stimmen bleiben ausserhalb der sichtbaren media-Gruppe, alte Namen
    # bleiben aufrufbar (versteckte Gruppe voice).
    media_enum = set(registry._tools["media"].parameters["action"]["enum"])
    assert not ({"set_voice", "list_voices", "set", "list"} & media_enum)
    assert "voice" not in names
    assert "set_voice" in names and "list_voices" in names
    assert registry.resolve_alias("set_voice") == ("voice", "set")
    assert registry.resolve_alias("list_voices") == ("voice", "list")

    # browser_control, pc_control und input-Tools bleiben einzeln sichtbar;
    # keine sichtbare Gruppe enthaelt ihre Actions.
    standalone = ("browser_control", "pc_control", "click", "type_text",
                  "press_key", "move_mouse", "scroll")
    for name in standalone:
        assert name in names, name
        assert registry.get(name) is not None, name
    for group in VISIBLE_GROUPS:
        enum = set(registry._tools[group].parameters["action"]["enum"])
        assert not ({"click", "type_text", "press_key", "move_mouse",
                     "scroll", "close_tab"} & enum)
    assert "input" not in names
    assert registry.resolve_alias("pc_control", {"action": "click"}) == (
        "pc_control", "click")
    assert registry.resolve_alias("close_tab", {}) == (
        "browser_control", "close_tab")
    assert registry.resolve_alias("click") == ("input", "click")

    # Keine der sichtbaren Gruppen hat einen doppelten Alt-Namen als Alias.
    for group in VISIBLE_GROUPS:
        assert group not in {old for old, _target in TOOL_GROUP_ALIASES.items()}
