"""Tests fuer Schritt 5: Gruppen-Tools Teil 2.

files, system, memory, preset, viewer3d und search sind sichtbare
Gruppen-Tools mit action-Enum (Kurzbeschreibung pro Wert) und Beschreibung
nach dem Schema "Wann benutzen / wann nicht". Die ui-Gruppe erscheint nur auf
Windows. Alte Handler, Policy (Stufe, Bestaetigung, Audit) pro Action,
Presets, Dynamic Bar und Lern-Schleife bleiben mit Gruppen- und alten Namen
funktionsfaehig.
"""
from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, ".")

import pytest

import jarvis.tools.registry as registry_module
from jarvis.config.settings import Settings
from jarvis.tools.registry import (
    TIER_DESTRUCTIVE,
    TIER_MODIFY,
    TIER_READ,
    TOOL_GROUP_ALIASES,
    TOOL_GROUP_DYNAMIC_ALIASES,
    ToolRegistry,
)

NEW_GROUPS = ("files", "system", "memory", "preset", "viewer3d", "search")
STEP4_GROUPS = ("window", "app", "volume", "media", "screen")
ALL_VISIBLE_GROUPS = NEW_GROUPS + STEP4_GROUPS

EXPECTED_ACTIONS = {
    "files": {
        "list", "search", "read", "write", "append", "replace",
        "create_folder", "move", "delete", "copy", "rename", "recycle",
        "empty_recycle", "zip", "unzip", "duplicates", "binary_info",
        "latest", "open_clip", "add_location", "remove_location",
        "list_locations", "recent", "downloads", "download",
    },
    "system": {
        "set_setting", "cancel_shutdown", "info", "battery", "clock",
        "self_check", "list_processes", "find_processes", "kill_process",
        "lock", "power", "theme", "wallpaper", "radio",
        "network", "storage", "bluetooth_list", "bluetooth_connect",
        "bluetooth_disconnect", "updates", "services", "printers",
    },
    "memory": {
        "read_clipboard", "copy_text", "save", "search", "remember",
        "recall", "forget", "take_note", "show_notes",
    },
    "preset": {
        "create", "apply", "delete", "add", "remove", "show", "list",
    },
    "viewer3d": {
        "show", "explode", "hide_part", "isolate_part", "close",
    },
    "search": {"search", "wiki", "research", "weather"},
}

EXPECTED_UNION_PARAMS = {
    "files": {
        "all", "category", "content", "destination", "ext", "find",
        "item_type", "kategorie", "location", "max_results", "min_size",
        "mode", "path", "paths", "query", "replace", "since", "source",
        "zeit", "zielordner", "zippfad", "folder", "limit", "url",
        "filename", "max_mb",
    },
    "system": {
        "delay_min", "device", "enabled", "expected_name", "key", "limit",
        "mode", "name", "path", "pid", "power_mode", "query", "value",
        "folder", "top",
    },
    "memory": {
        "content", "detail", "key_or_topic", "limit", "query", "subject",
        "tags", "text",
    },
    "preset": {"arguments", "name", "nummer", "tool"},
    "viewer3d": {"factor", "mesh_path", "model_name", "part_name"},
    "search": {"city", "max_results", "query", "site"},
}

OLD_TO_GROUP = {
    # files (22)
    "list_files": ("files", "list"),
    "search_files": ("files", "search"),
    "read_file": ("files", "read"),
    "write_file": ("files", "write"),
    "append_file": ("files", "append"),
    "replace_in_file": ("files", "replace"),
    "create_folder": ("files", "create_folder"),
    "move_file": ("files", "move"),
    "delete_file": ("files", "delete"),
    "copy_file": ("files", "copy"),
    "rename_file": ("files", "rename"),
    "move_to_recycle_bin": ("files", "recycle"),
    "empty_recycle_bin": ("files", "empty_recycle"),
    "zip_files": ("files", "zip"),
    "unzip_file": ("files", "unzip"),
    "find_duplicates": ("files", "duplicates"),
    "binary_info": ("files", "binary_info"),
    "get_latest_item": ("files", "latest"),
    "open_clip_or_screenshot": ("files", "open_clip"),
    "add_search_location": ("files", "add_location"),
    "remove_search_location": ("files", "remove_location"),
    "list_search_locations": ("files", "list_locations"),
    # system (14)
    "set_setting": ("system", "set_setting"),
    "cancel_shutdown": ("system", "cancel_shutdown"),
    "system_info": ("system", "info"),
    "battery_status": ("system", "battery"),
    "get_clock": ("system", "clock"),
    "self_check": ("system", "self_check"),
    "list_processes": ("system", "list_processes"),
    "find_processes": ("system", "find_processes"),
    "kill_process": ("system", "kill_process"),
    "lock_computer": ("system", "lock"),
    "power_action": ("system", "power"),
    "set_theme": ("system", "theme"),
    "set_wallpaper": ("system", "wallpaper"),
    "set_radio": ("system", "radio"),
    # memory (9)
    "memory_save": ("memory", "save"),
    "memory_search": ("memory", "search"),
    "remember": ("memory", "remember"),
    "recall": ("memory", "recall"),
    "forget_memory": ("memory", "forget"),
    "take_note": ("memory", "take_note"),
    "show_notes": ("memory", "show_notes"),
    "read_clipboard": ("memory", "read_clipboard"),
    "copy_text": ("memory", "copy_text"),
    # preset (7)
    "create_preset": ("preset", "create"),
    "apply_preset": ("preset", "apply"),
    "delete_preset": ("preset", "delete"),
    "add_to_preset": ("preset", "add"),
    "remove_from_preset": ("preset", "remove"),
    "show_preset": ("preset", "show"),
    "list_presets": ("preset", "list"),
    # viewer3d (5)
    "show_model": ("viewer3d", "show"),
    "explode_model": ("viewer3d", "explode"),
    "hide_part": ("viewer3d", "hide_part"),
    "isolate_part": ("viewer3d", "isolate_part"),
    "close_viewer": ("viewer3d", "close"),
    # search (4)
    "web_search": ("search", "search"),
    "wiki_summary": ("search", "wiki"),
    "research": ("search", "research"),
    "weather": ("search", "weather"),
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


def _set_tool_func(registry, name, fake):
    tool = registry._tools[name]
    tool.func = fake
    tool.verify = False


# ---------------------------------------------------------------------------
# Sichtbare Gruppen-Tools: Enum, Kurzbeschreibungen, Wann benutzen / wann nicht
# ---------------------------------------------------------------------------
def test_visible_group_tools_enum_descriptions_and_params():
    registry = ToolRegistry(Settings())
    names = set(registry.names)
    specs = {s["name"]: s for s in json.loads(
        registry.specs_json(full=True))}
    compact_names = {s["name"] for s in json.loads(
        registry.specs_json(compact=True, full=True))}

    for group in NEW_GROUPS:
        assert group in names, group
        assert group in specs, group
        assert group in compact_names, group
        wrapper = registry.get(group)
        assert wrapper is registry._tools[group], group
        assert wrapper.is_group_wrapper is True, group
        assert wrapper.required == ["action"], group
        schema = wrapper.parameters["action"]
        assert schema["type"] == "string"
        assert len(schema["enum"]) == len(set(schema["enum"])), group
        assert set(schema["enum"]) == EXPECTED_ACTIONS[group], group
        assert "Aktion:" in schema["description"], group
        for action in schema["enum"]:
            marker = f"'{action}' ="
            assert marker in schema["description"], (group, action)
            after = schema["description"].split(marker, 1)[1].split(";", 1)[0]
            assert after.strip(), (group, action)
        params = set(wrapper.parameters) - {"action"}
        assert params == EXPECTED_UNION_PARAMS[group], group
        assert "action" not in registry._merge_group_parameters(
            list(registry._groups[group].items()))
        desc = wrapper.description.lower()
        assert "wann benutzen:" in desc, group
        assert "wann nicht:" in desc, group
        assert len(wrapper.description) <= 150, group
        assert len(specs[group]["description"]) == len(wrapper.description.strip())
        ok, msg = wrapper.func()
        assert ok is False and "braucht eine gueltige Aktion" in msg, group

    # Wrapper-Stufe = hoechste Stufe der Actions, Policy aber pro Action.
    assert registry._tools["files"].tier == TIER_DESTRUCTIVE
    assert registry._tools["system"].tier == TIER_DESTRUCTIVE
    assert registry._tools["memory"].tier == TIER_DESTRUCTIVE
    assert registry._tools["preset"].tier == TIER_MODIFY
    assert registry._tools["viewer3d"].tier == TIER_READ
    assert registry._tools["search"].tier == TIER_READ
    assert registry.tier_of("files", {"action": "read"}) == TIER_READ
    assert registry.tier_of("files", {"action": "write"}) == TIER_MODIFY
    assert registry.tier_of("files", {"action": "delete"}) == TIER_DESTRUCTIVE
    assert registry.tier_of("system", {"action": "info"}) == TIER_READ
    assert registry.tier_of("system", {"action": "radio"}) == TIER_DESTRUCTIVE
    assert registry.tier_of("system", {"action": "kill_process"}) == TIER_DESTRUCTIVE
    assert registry.tier_of("memory", {"action": "forget"}) == TIER_DESTRUCTIVE
    assert registry.tier_of("memory", {"action": "take_note"}) == TIER_MODIFY
    assert registry.tier_of("preset", {"action": "show"}) == TIER_READ
    assert registry.tier_of("preset", {"action": "apply"}) == TIER_MODIFY
    assert registry.tier_of("viewer3d", {"action": "show"}) == TIER_READ
    assert registry.tier_of("search", {"action": "search"}) == TIER_READ


def test_group_validation_errors_and_old_names_visible():
    registry = ToolRegistry(Settings())
    names = set(registry.names)
    spec_names = {s["name"] for s in json.loads(
        registry.specs_json(full=True))}
    for old in OLD_TO_GROUP:
        assert old in names, old
        assert old in spec_names, old
        assert registry.get(old) is not None, old

    for group in NEW_GROUPS:
        ok, msg = registry.validate(group, {})
        assert not ok and "Fehlende Aktion" in msg, group
        ok, msg = registry.validate(group, {"action": "gibtsnicht"})
        assert not ok and "Unbekannte Aktion" in msg, group
        ok, msg = registry.execute(group, {}, source="gui")
        assert not ok and "Fehlende Aktion" in msg, group
        ok, msg = registry.execute(group, {"action": "gibtsnicht"},
                                   source="gui")
        assert not ok and "Unbekannte Aktion" in msg, group

    ok, msg = registry.validate("files", {"action": "read"})
    assert not ok and "path" in msg
    ok, msg = registry.validate("memory", {"action": "copy_text"})
    assert not ok and "text" in msg
    ok, msg = registry.validate("preset", {"action": "add", "name": "x"})
    assert not ok and "tool" in msg
    ok, msg = registry.validate("viewer3d", {"action": "hide_part"})
    assert not ok and "part_name" in msg
    ok, msg = registry.validate("search", {"action": "weather"})
    assert not ok and "city" in msg

    # Arg-Alias der alten Tools gilt auch beim Gruppenaufruf.
    args = {"action": "replace", "path": "/tmp/a",
            "old_string": "alt", "new_string": "neu"}
    ok, msg = registry.validate("files", args)
    assert ok, (ok, msg)
    assert args.get("find") == "alt" and args.get("replace") == "neu"
    assert "old_string" not in args and "new_string" not in args


# ---------------------------------------------------------------------------
# Zuordnung aller alten Tools -> Gruppe/Action; alte Handler bleiben erhalten
# ---------------------------------------------------------------------------
def test_all_old_tools_map_to_group_actions_and_keep_handlers():
    registry = ToolRegistry(Settings())
    counts = {group: 0 for group in NEW_GROUPS}
    for old, (group, action) in OLD_TO_GROUP.items():
        tool = registry.get(old)
        assert tool is not None, old
        assert registry.resolve_alias(old) == (group, action), old
        assert registry._groups[group][action] is tool, old
        assert tool.group == group and tool.action == action, old
        assert registry.tier_of(old) == tool.tier, old
        assert old in registry.names, old
        assert old in registry._aliases, old
        counts[group] += 1
    assert counts == {
        "files": 22, "system": 14, "memory": 9,
        "preset": 7, "viewer3d": 5, "search": 4,
    }
    # set_radio bleibt Stufe 3 und ist in system, nicht in media.
    assert registry._groups["system"]["radio"] is registry._tools["set_radio"]
    assert registry.tier_of("set_radio") == TIER_DESTRUCTIVE
    assert registry.tier_of("system", {"action": "radio"}) == TIER_DESTRUCTIVE
    assert "radio" not in registry._tools["media"].parameters["action"]["enum"]
    # Jeder alte Name aus den Tabellen zeigt auf genau eine Action.
    # Windows-UIA-Namen sind unter Linux eigenstaendige Alt-Tools ohne Gruppe.
    for old, target in TOOL_GROUP_ALIASES.items():
        if target[0] == "ui" and registry.resolve_alias(old) is None:
            assert old in registry.names, old
            assert registry.get(old) is not None, old
            assert registry._tools[old].group == "", old
            continue
        assert registry.resolve_alias(old) == target, old


def test_ui_group_windows_only_and_old_ui_names(monkeypatch):
    registry = ToolRegistry(Settings())
    names = set(registry.names)
    spec_names = {s["name"] for s in json.loads(
        registry.specs_json(full=True))}

    # Linux: ui-Gruppe wird komplett weggelassen (kein Wrapper, keine
    # Gruppe, keine Aliase, kein Enum), alte UI-Namen bleiben als einzelne
    # Alt-Tools fuer Kompatibilitaet vorhanden.
    assert "ui" not in names
    assert "ui" not in spec_names
    assert registry.get("ui") is None
    assert "ui" not in registry._groups
    assert registry.resolve_alias("ui", {"action": "find_ui_element"}) is None
    ok, msg = registry.validate("ui", {"action": "find_ui_element"})
    assert not ok and "Unbekanntes Tool 'ui'" in msg
    ok, msg = registry.execute(
        "ui", {"action": "find_ui_element", "name": "OK"}, source="gui")
    assert not ok and "Unbekanntes Tool 'ui'" in msg
    assert "ui" not in {s["name"] for s in json.loads(
        registry.specs_json(compact=True, full=True))}
    for old in ("get_ui_state", "list_ui_elements", "find_ui_element",
                "click_ui_element", "set_ui_text"):
        assert registry.resolve_alias(old) is None, old
        assert old in names, old
        assert registry.get(old) is None or registry.get(old).group == "", old

    # Windows-Simulation: ui-Gruppe ist sichtbar mit 5 Actions.
    monkeypatch.setattr(registry_module, "_tool_available_on_platform",
                        lambda _name: True)
    reg_win = ToolRegistry(Settings())
    assert "ui" in reg_win.names
    wrapper = reg_win.get("ui")
    assert wrapper is reg_win._tools["ui"]
    enum = wrapper.parameters["action"]["enum"]
    assert len(enum) == 5
    assert set(enum) == {"get_ui_state", "list_ui_elements",
                         "find_ui_element", "click_ui_element", "set_ui_text"}
    desc = wrapper.description.lower()
    assert "wann benutzen:" in desc and "wann nicht:" in desc
    assert len(wrapper.description) <= 150
    for old in enum:
        assert reg_win.resolve_alias(old) == ("ui", old), old
        assert reg_win._groups["ui"][old] is reg_win._tools[old], old


def test_standalone_control_tools_stay_single():
    registry = ToolRegistry(Settings())
    names = set(registry.names)
    grouped_names = {tool.name for actions in registry._groups.values()
                     for tool in actions.values()}
    for name in ("run_command", "notify", "set_focus_mode",
                 "start_guardian", "stop_guardian", "browser_control"):
        assert name in names, name
        assert registry.resolve_alias(name) is None, name
        assert registry._tools[name].group == "", name
        assert registry._tools[name].action == "", name
        assert name not in grouped_names, name
        for group in ALL_VISIBLE_GROUPS:
            enum = registry._tools[group].parameters["action"]["enum"]
            assert name not in enum, (name, group)
    # Web-Bridge-Tools sind einzeln und in keiner Gruppe/Tabelle.
    for name in ("call_control", "call_user", "send_screen_to_phone"):
        assert name not in TOOL_GROUP_ALIASES, name
        assert name not in registry._aliases, name
        assert name not in grouped_names, name
        assert registry.resolve_alias(name) is None, name
    assert "call_control" not in TOOL_GROUP_DYNAMIC_ALIASES
    assert "browser_control" in names


# ---------------------------------------------------------------------------
# Ausfuehrung ueber alte Handler, Policy/Bestaetigung pro Action, Audit
# ---------------------------------------------------------------------------
def test_group_execution_uses_old_handlers_policy_and_audit(monkeypatch):
    settings = Settings()
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    entries = _capture_audit(monkeypatch)
    calls = []

    def fake_file_write(path=None, content=None):
        calls.append(("write_file", path, content))
        return True, "geschrieben"

    def fake_file_delete(path=None):
        calls.append(("delete_file", path))
        return True, "geloescht"

    def fake_take_note(text=None):
        calls.append(("take_note", text))
        return True, "Notiz gespeichert"

    def fake_forget(subject=None):
        calls.append(("forget_memory", subject))
        return True, "vergessen"

    def fake_apply(name=None):
        calls.append(("apply_preset", name))
        return True, "angewendet"

    def fake_show_model(model_name=None, mesh_path=None):
        calls.append(("show_model", model_name, mesh_path))
        return True, "angezeigt"

    def fake_web_search(query=None, site=None):
        calls.append(("web_search", query, site))
        return True, "Treffer"

    def fake_system_info():
        calls.append(("system_info",))
        return True, "System"

    def fake_set_radio(device=None, enabled=None):
        calls.append(("set_radio", device, enabled))
        return True, "Radio"

    for tool_name, fake in (
        ("write_file", fake_file_write), ("delete_file", fake_file_delete),
        ("take_note", fake_take_note), ("forget_memory", fake_forget),
        ("apply_preset", fake_apply), ("show_model", fake_show_model),
        ("web_search", fake_web_search), ("system_info", fake_system_info),
        ("set_radio", fake_set_radio),
    ):
        _set_tool_func(registry, tool_name, fake)

    # files/write: Stufe 2, kein Confirm auf GUI, alter Handler + Audit.
    ok, msg = registry.execute(
        "files", {"action": "write", "path": "/tmp/a", "content": "x"},
        source="gui")
    assert ok and calls[-1] == ("write_file", "/tmp/a", "x"), (ok, msg)
    done = entries[-1]
    assert done["action"] == "ok" and done["tool"] == "write_file"
    assert done["group"] == "files" and done["tool_action"] == "write"
    assert done["tier"] == TIER_MODIFY and done["confirm"] is False

    # files/delete: Stufe 3, ohne Freigabe abgelehnt, mit Freigabe erlaubt.
    before = len(calls)
    ok, msg = registry.execute(
        "files", {"action": "delete", "path": "/tmp/a"}, source="gui")
    assert not ok and "Bestaetigung" in msg and len(calls) == before
    ok, msg = registry.execute(
        "files", {"action": "delete", "path": "/tmp/a"}, source="gui",
        confirm_approved=True)
    assert ok and calls[-1] == ("delete_file", "/tmp/a"), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "delete_file" and done["group"] == "files"
    assert done["tool_action"] == "delete"
    assert done["tier"] == TIER_DESTRUCTIVE and done["confirm"] is True

    # Alter Name write_file laeuft ueber denselben Handler/Alias-Layer.
    ok, msg = registry.execute(
        "write_file", {"path": "/tmp/b", "content": "y"}, source="gui")
    assert ok and calls[-1] == ("write_file", "/tmp/b", "y"), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "write_file" and done["group"] == "files"
    assert done["tool_action"] == "write"

    # memory/take_note (Stufe 2) und forget (Stufe 3 mit Freigabe).
    ok, msg = registry.execute(
        "memory", {"action": "take_note", "text": "Milch"}, source="gui")
    assert ok and calls[-1] == ("take_note", "Milch"), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "take_note" and done["group"] == "memory"
    assert done["tool_action"] == "take_note" and done["tier"] == TIER_MODIFY
    ok, msg = registry.execute(
        "memory", {"action": "forget", "subject": "x"}, source="gui")
    assert not ok and "Bestaetigung" in msg
    ok, msg = registry.execute(
        "memory", {"action": "forget", "subject": "x"}, source="gui",
        confirm_approved=True)
    assert ok and calls[-1] == ("forget_memory", "x"), (ok, msg)
    done = entries[-1]
    assert done["group"] == "memory" and done["tool_action"] == "forget"
    assert done["tier"] == TIER_DESTRUCTIVE and done["confirm"] is True

    # preset/apply, viewer3d/show und search/search: Stufe 1/2, alte Handler.
    ok, msg = registry.execute(
        "preset", {"action": "apply", "name": "kino"}, source="gui")
    assert ok and calls[-1] == ("apply_preset", "kino"), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "apply_preset" and done["group"] == "preset"
    assert done["tool_action"] == "apply" and done["tier"] == TIER_MODIFY

    ok, msg = registry.execute(
        "viewer3d", {"action": "show", "model_name": "motor"},
        source="gui")
    assert ok and calls[-1] == ("show_model", "motor", None), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "show_model" and done["group"] == "viewer3d"
    assert done["tool_action"] == "show" and done["tier"] == TIER_READ

    ok, msg = registry.execute(
        "search", {"action": "search", "query": "Jarvis"}, source="gui")
    assert ok and calls[-1] == ("web_search", "Jarvis", None), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "web_search" and done["group"] == "search"
    assert done["tool_action"] == "search" and done["tier"] == TIER_READ

    # system/info (Stufe 1) und radio (Stufe 3 mit Bestaetigung).
    ok, msg = registry.execute("system", {"action": "info"}, source="gui")
    assert ok and calls[-1] == ("system_info",), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "system_info" and done["group"] == "system"
    assert done["tool_action"] == "info" and done["tier"] == TIER_READ

    ok, msg = registry.execute(
        "system", {"action": "radio", "device": "wlan", "enabled": "off"},
        source="gui")
    assert not ok and "Bestaetigung" in msg
    ok, msg = registry.execute(
        "system", {"action": "radio", "device": "wlan", "enabled": "off"},
        source="gui", confirm_approved=True)
    assert ok and calls[-1] == ("set_radio", "wlan", "off"), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "set_radio" and done["group"] == "system"
    assert done["tool_action"] == "radio" and done["tier"] == TIER_DESTRUCTIVE
    assert done["confirm"] is True


def test_system_power_group_and_legacy_power_action(monkeypatch):
    settings = Settings()
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    entries = _capture_audit(monkeypatch)
    calls = []

    def fake_power(action, delay_min=0):
        calls.append((action, delay_min))
        return True, f"power:{action}"

    _set_tool_func(registry, "power_action", fake_power)
    assert registry._groups["system"]["power"] is registry._tools["power_action"]
    # Bestaetigungstext nennt den echten Zielzustand, nicht den Selektor "power".
    tool = registry._tools["power_action"]
    assert "'shutdown'" in tool.confirmation_text(
        {"action": "power", "power_mode": "shutdown"})
    assert "'power'" not in tool.confirmation_text(
        {"action": "power", "power_mode": "shutdown"})
    assert "'restart'" in tool.confirmation_text(
        {"action": "power", "mode": "restart"})
    assert "'shutdown'" in tool.confirmation_text({"action": "shutdown"})

    # Gruppenaufruf: action='power' + power_mode wird auf den alten Handler
    # power_action(action=<ziel>) abgebildet.
    ok, msg = registry.execute(
        "system", {"action": "power", "power_mode": "restart", "delay_min": 5},
        source="gui")
    assert not ok and "Bestaetigung" in msg and not calls
    ok, msg = registry.execute(
        "system", {"action": "power", "power_mode": "restart", "delay_min": 5},
        source="gui", confirm_approved=True)
    assert ok and calls[-1] == ("restart", 5), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "power_action" and done["group"] == "system"
    assert done["tool_action"] == "power"
    assert done["tier"] == TIER_DESTRUCTIVE and done["confirm"] is True

    # Bequemer Alias mode=... und Synonym standby -> sleep.
    ok, msg = registry.execute(
        "system", {"action": "power", "mode": "standby"}, source="gui",
        confirm_approved=True)
    assert ok and calls[-1] == ("sleep", 0), (ok, msg)

    # Fehlender/ungueltiger Zielzustand wird sauber abgelehnt.
    ok, msg = registry.execute(
        "system", {"action": "power"}, source="gui", confirm_approved=True)
    assert not ok and "power_mode" in msg and len(calls) == 2
    ok, msg = registry.execute(
        "system", {"action": "power", "power_mode": "gibtsnicht"},
        source="gui", confirm_approved=True)
    assert not ok and "power_mode" in msg and len(calls) == 2

    # Alter Aufruf power_action(action='shutdown') bleibt unveraendert.
    ok, msg = registry.execute(
        "power_action", {"action": "shutdown", "delay_min": 120},
        source="gui", confirm_approved=True)
    assert ok and calls[-1] == ("shutdown", 120), (ok, msg)
    done = entries[-1]
    assert done["tool"] == "power_action" and done["tool_action"] == "power"


# ---------------------------------------------------------------------------
# Presets: alle 7 Standard-Presets bleiben validierbar und ausfuehrbar
# ---------------------------------------------------------------------------
def test_all_seven_default_presets_resolve_and_validate():
    registry = ToolRegistry(Settings())
    from jarvis.tools import presets

    assert set(presets._DEFAULTS) == {
        "schlafen", "gaming", "kino", "arbeit", "party", "ruhe", "stromspar",
    }
    old_used = set()
    for preset_name, steps in presets._DEFAULTS.items():
        assert steps, preset_name
        for step in steps:
            old = step["tool"]
            args = dict(step.get("args") or {})
            tool = registry.get(old)
            assert tool is not None, (preset_name, old)
            old_used.add(old)
            if old in OLD_TO_GROUP:
                assert registry.resolve_alias(old) is not None, (preset_name, old)
            elif old in TOOL_GROUP_DYNAMIC_ALIASES:
                assert registry.resolve_alias(old, args) is not None, (
                    preset_name, old)
            ok, msg = registry.validate(old, args)
            assert ok, (preset_name, old, msg)
    # Kern der Presets bleibt ueber den Alias-Layer erreichbar.
    for old in ("power_action", "set_radio", "set_focus_mode", "open_app",
                "window_control", "mute_system", "set_brightness",
                "set_system_volume", "close_all_apps"):
        assert old in old_used or old in registry.names, old
    # set_focus_mode bleibt bewusst eigenstaendig (Stufe 3).
    assert registry.resolve_alias("set_focus_mode") is None
    assert registry.get("set_focus_mode").group == ""
    assert registry.tier_of("set_focus_mode") == TIER_DESTRUCTIVE


def test_preset_group_apply_runs_all_seven_defaults(tmp_path, monkeypatch):
    from jarvis.tools import presets

    monkeypatch.setattr(presets, "data_dir", lambda: str(tmp_path))
    presets.ensure_seed()
    settings = Settings()
    settings.require_confirmation = False
    registry = ToolRegistry(settings)
    calls = []

    def make_fake(name):
        def fake(**kwargs):
            calls.append((name, dict(kwargs)))
            return True, f"{name} ok"
        return fake

    used = {step["tool"] for steps in presets._DEFAULTS.values()
            for step in steps}
    for tool_name in used:
        if tool_name == "window_control":
            continue
        _set_tool_func(registry, tool_name, make_fake(tool_name))
    # Die window-Actions rufen system_tools.window_control intern auf.
    import jarvis.tools.system_tools as system_tools

    def fake_window_control(action):
        calls.append(("window_control", {"action": action}))
        return True, "window_control ok"

    monkeypatch.setattr(system_tools, "window_control", fake_window_control)

    for name in presets._DEFAULTS:
        before = len(calls)
        ok, msg = registry.execute(
            "preset", {"action": "apply", "name": name}, source="gui")
        assert ok, (name, msg)
        expected_steps = len(presets._DEFAULTS[name])
        assert len(calls) - before == expected_steps, (name, calls[before:])

    # Kritische Schritte liefen ueber ihre alten Handler/Actions.
    names = [name for name, _args in calls]
    assert "power_action" in names
    assert names.count("set_radio") == 2
    assert "set_focus_mode" in names
    power_calls = [args for name, args in calls if name == "power_action"]
    assert any(args.get("action") == "shutdown" for args in power_calls)


def test_preset_group_management_and_group_step(tmp_path, monkeypatch):
    from jarvis.tools import presets

    monkeypatch.setattr(presets, "data_dir", lambda: str(tmp_path))
    registry = ToolRegistry(Settings())
    ok, msg = registry.execute(
        "preset", {"action": "create", "name": "testlauf"}, source="gui")
    assert ok, msg
    ok, msg = registry.execute(
        "preset",
        {"action": "add", "name": "testlauf", "tool": "files",
         "arguments": json.dumps({"action": "write", "path": "/tmp/a",
                                  "content": "x"})},
        source="gui")
    assert ok, msg
    ok, msg = registry.execute(
        "preset", {"action": "show", "name": "testlauf"}, source="gui")
    assert ok and "files" in msg, msg
    ok, msg = registry.execute(
        "preset", {"action": "remove", "name": "testlauf", "nummer": 1},
        source="gui")
    assert ok, msg
    ok, msg = registry.execute(
        "preset", {"action": "list"}, source="gui")
    assert ok and "testlauf" in msg, msg
    ok, msg = registry.execute(
        "preset", {"action": "delete", "name": "testlauf"}, source="gui")
    assert ok, msg


# ---------------------------------------------------------------------------
# Lern-Schleife: Lektionen und Skills mit Gruppen- und alten Namen
# ---------------------------------------------------------------------------
@pytest.fixture
def fresh_learning(tmp_path, monkeypatch):
    import jarvis.memory.learning as learning

    old_conn = learning._CONN
    if old_conn is not None:
        try:
            old_conn.close()
        except Exception:
            pass
    monkeypatch.setattr(learning, "data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(learning, "LEARNING_DB",
                        str(tmp_path / "learning.db"))
    learning._CONN = None
    try:
        yield learning
    finally:
        if learning._CONN is not None:
            try:
                learning._CONN.close()
            except Exception:
                pass
        # Die alte Verbindung wurde oben geschlossen; nie eine geschlossene
        # Verbindung an spaetere Tests weiterreichen.
        learning._CONN = None


def test_learning_lessons_match_group_and_old_names(fresh_learning):
    learning = fresh_learning
    learning.record_tool_error(
        "files", {"action": "write", "path": "/tmp/a", "content": "x"},
        "Keine Schreibrechte", "schreibe Datei")
    learning.record_tool_error(
        "open_app", {"name": "Foo"}, "Programm fehlt", "oeffne Foo")

    by_group = learning._active_lessons({"files"})
    assert any("write_file" in item for item in by_group), by_group
    assert any("action" not in item for item in by_group), by_group
    assert any("write_file" in item
               for item in learning._active_lessons({"write_file"}))
    assert not learning._active_lessons({"read_file"})
    assert not learning._active_lessons({"memory"})

    app_lessons = learning._active_lessons({"app"})
    assert any("open_app" in item for item in app_lessons), app_lessons
    assert any("open_app" in item
               for item in learning._active_lessons({"open_app"}))
    assert not any("open_app" in item
                   for item in learning._active_lessons({"files"}))

    # Erfolg ueber die Gruppe loest alt gespeicherte Lektion auf.
    learning.mark_tool_ok("app", {"action": "open", "name": "Foo"})
    assert learning._active_lessons({"app"}) == []
    # Erfolg ueber den alten Namen loest Gruppen-Lektion auf.
    learning.mark_tool_ok("write_file")
    assert learning._active_lessons({"files"}) == []


def test_learning_ui_lessons_and_skills_blocked_on_linux(fresh_learning):
    learning = fresh_learning
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux-Filtertest")
    learning.record_tool_error(
        "list_ui_elements", {"window_title": "Test"}, "UIA fehlt", "ui")
    learning.record_tool_error(
        "ui", {"action": "find_ui_element", "name": "OK"}, "UIA fehlt", "ui")
    assert learning._active_lessons({"list_ui_elements", "ui"}) == []
    assert learning._active_lessons(
        {"list_ui_elements", "ui", "find_ui_element"}) == []
    assert "UIA fehlt" not in learning.prompt_block(
        "ui", tools={"ui", "find_ui_element"})

    learning.record_skill(
        "UI Ablauf testen", [("find_ui_element", {"name": "OK"}),
                             ("click_ui_element", {"name": "OK"})])
    assert learning.suggest_skill("UI Ablauf testen") == ""
    learning.record_skill(
        "UI Gruppe testen", [("ui", {"action": "find_ui_element",
                                     "name": "OK"}),
                             ("ui", {"action": "click_ui_element",
                                     "name": "OK"})])
    assert learning.suggest_skill("UI Gruppe testen") == ""
    # Nicht-UI-Ablaeufe bleiben unter Linux nutzbar.
    learning.record_skill(
        "Datei schreiben und merken",
        [("files", {"action": "write", "path": "/tmp/x", "content": "y"}),
         ("memory", {"action": "take_note", "text": "z"})])
    suggestion = learning.suggest_skill("Datei schreiben und merken")
    assert "files" in suggestion and "memory" in suggestion, suggestion


def test_learning_stored_skills_work_with_old_and_group_steps(fresh_learning):
    learning = fresh_learning
    learning.record_skill(
        "Alter Ablauf Datei", [("write_file", {"path": "/tmp/x",
                                                "content": "y"}),
                               ("read_file", {"path": "/tmp/x"})])
    assert "write_file" in learning.suggest_skill("Alter Ablauf Datei")
    learning.record_skill(
        "Gruppen Ablauf Notiz",
        [("memory", {"action": "take_note", "text": "Notiz"}),
         ("files", {"action": "list", "path": "/tmp"})])
    suggestion = learning.suggest_skill("Gruppen Ablauf Notiz")
    assert "memory" in suggestion and "files" in suggestion, suggestion
    # Gespeicherte Ablaeufe werden in der DB nicht veraendert/zerstoert.
    conn = learning._connect()
    stored = conn.execute(
        "SELECT request, steps FROM skills WHERE request IN (?, ?)",
        ("alter ablauf datei", "gruppen ablauf notiz")).fetchall()
    assert len(stored) == 2
    assert any("write_file" in steps for _request, steps in stored)


# ---------------------------------------------------------------------------
# Dynamische Bar: Gruppen- und alte Namen
# ---------------------------------------------------------------------------
def _finish(controller, name, args=None, ok=True, detail="ok"):
    controller.reset()
    controller.on_tool_started(name, dict(args or {}))
    controller.on_tool_finished(name, ok, detail)


def test_dynamic_bar_handles_group_and_legacy_tool_names():
    from PySide6.QtCore import QCoreApplication
    from jarvis.gui.dynamic_bar import BarState
    from jarvis.gui.dynamic_bar.controller import DynamicBarController

    app = QCoreApplication.instance() or QCoreApplication([])
    controller = DynamicBarController(bar=None, settings=Settings())
    requests = []
    controller._request_system_volume = lambda: requests.append(True)

    # app/open und app/start starten die App-Anzeige, open_url bestaetigt.
    controller.reset()
    controller.on_tool_started("app", {"action": "open", "name": "Spotify"})
    assert controller.state == BarState.APP_LAUNCH
    assert controller.view.title == "Spotify"
    controller.on_tool_finished("app", True, "gestartet")
    assert controller.state == BarState.APP_LAUNCH
    _finish(controller, "app", {"action": "open", "name": "Foo"}, ok=False,
            detail="fehlt")
    assert controller.state == BarState.ERROR
    _finish(controller, "app", {"action": "open_url", "url": "https://x"})
    assert controller.state == BarState.SUCCESS
    assert controller.view.title == "Webseite geöffnet"
    # Alte Namen weiter unterstuetzt.
    _finish(controller, "open_app", {"name": "Notizen"})
    assert controller.state == BarState.APP_LAUNCH
    assert controller.view.title == "Notizen"

    # Lautstaerke: Gruppe volume und alte Namen loesen echte Messung aus.
    requests.clear()
    _finish(controller, "volume", {"action": "set_volume", "volume": 30})
    assert requests, "volume/set_volume muss Lautstaerke messen"
    _finish(controller, "volume", {"action": "mute"})
    assert len(requests) == 2
    _finish(controller, "set_system_volume", {"volume": 20})
    assert len(requests) == 3
    _finish(controller, "volume", {"action": "get_volume"})
    assert len(requests) == 3 and controller.state == BarState.IDLE

    # media-Gruppe: Steuerung, Lautstaerke-Actions und play_music.
    requests.clear()
    _finish(controller, "media", {"action": "play_pause"})
    assert controller.state == BarState.SUCCESS
    assert controller.view.title == "Wiedergabe gesteuert"
    _finish(controller, "media", {"action": "volume_up"})
    assert requests == [True]
    _finish(controller, "media", {"action": "play_music", "query": "Test"})
    assert controller.state == BarState.SUCCESS
    assert controller.view.title == "Wiedergabe gestartet"
    _finish(controller, "media", {"action": "seek", "seconds": 10})
    assert controller.state == BarState.SUCCESS
    _finish(controller, "media_control", {"action": "play_pause"})
    assert controller.view.title == "Wiedergabe gesteuert"

    # files: schreibende Actions bestaetigen, lesende bleiben ruhig.
    for action, title in (
        ("copy", "Datei kopiert"), ("rename", "Datei umbenannt"),
        ("recycle", "In den Papierkorb verschoben"),
        ("zip", "ZIP erstellt"), ("unzip", "ZIP entpackt"),
        ("create_folder", "Ordner erstellt"),
        ("write", "Datei geschrieben"), ("append", "Datei ergänzt"),
    ):
        _finish(controller, "files", {"action": action})
        assert controller.state == BarState.SUCCESS, action
        assert controller.view.title == title, (action, controller.view.title)
    for action in ("list", "read", "search", "latest"):
        _finish(controller, "files", {"action": action})
        assert controller.state == BarState.IDLE, action
    _finish(controller, "files", {"action": "write"}, ok=False,
            detail="kein Platz")
    assert controller.state == BarState.ERROR

    # memory, system, screen und window mit Gruppen-Actions.
    _finish(controller, "memory",
            {"action": "take_note", "text": "Test"})
    assert controller.state == BarState.SUCCESS
    assert controller.view.title == "Notiz gespeichert"
    _finish(controller, "memory", {"action": "remember"})
    assert controller.state == BarState.IDLE
    for action, title in (
        ("lock", "PC gesperrt"), ("power", "Systemaktion ausgeführt"),
        ("wallpaper", "Hintergrund geändert"), ("theme", "Theme geändert"),
    ):
        _finish(controller, "system", {"action": action})
        assert controller.state == BarState.SUCCESS, action
        assert controller.view.title == title, (action, controller.view.title)
    _finish(controller, "system", {"action": "info"})
    assert controller.state == BarState.IDLE
    _finish(controller, "screen", {"action": "screenshot"})
    assert controller.state == BarState.SUCCESS
    assert controller.view.title == "Screenshot gespeichert"
    _finish(controller, "screen", {"action": "set_brightness", "level": 50})
    assert controller.state == BarState.SUCCESS
    assert controller.view.title == "Helligkeit gesetzt"
    _finish(controller, "window", {"action": "maximize"})
    assert controller.state == BarState.SUCCESS
    assert controller.view.title == "Fenster angepasst"
    _finish(controller, "window", {"action": "list"})
    assert controller.state == BarState.IDLE
    # Alte Namen bleiben unveraendert: screenshot, take_note, notify, window_control.
    _finish(controller, "screenshot")
    assert controller.state == BarState.SUCCESS
    assert controller.view.title == "Screenshot gespeichert"
    _finish(controller, "take_note", {"text": "x"})
    assert controller.view.title == "Notiz gespeichert"
    _finish(controller, "window_control", {"action": "fullscreen"})
    assert controller.view.title == "Fenster angepasst"
    controller.reset()
    controller.on_tool_started("notify", {"title": "Hinweis",
                                          "text": "Akku schwach"})
    controller.on_tool_finished("notify", True, "angezeigt")
    assert controller.state == BarState.NOTIFICATION
    assert controller.view.title == "Hinweis"
    assert controller.view.detail == "Akku schwach"

    # Parallele Aufrufe derselben Gruppe behalten ihre Argumente (FIFO).
    controller.reset()
    controller.on_tool_started("files", {"action": "write"})
    controller.on_tool_started("files", {"action": "list"})
    controller.on_tool_finished("files", True, "geschrieben")
    assert controller.state == BarState.SUCCESS
    assert controller.view.title == "Datei geschrieben"
    # Die lesende list-Action erzeugt keinen neuen Flash und keine Fehlanzeige.
    controller.on_tool_finished("files", True, "gelistet")
    assert controller.view.title == "Datei geschrieben"
    assert controller._last_args == {}

    # app/start mit program zeigt den Programmnamen statt "Anwendung".
    _finish(controller, "app", {"action": "start", "program": "foo"})
    assert controller.state == BarState.APP_LAUNCH
    assert controller.view.title == "foo"


# ---------------------------------------------------------------------------
# Agent: Gruppenaufrufe in Erfolgs-Wache, Bau-Fortschritt und Dateipfaden
# ---------------------------------------------------------------------------
def test_agent_group_calls_track_build_guard_and_paths(monkeypatch):
    from PySide6.QtCore import QCoreApplication
    import jarvis.ai.agent as agent_module
    from jarvis.ai.agent import Agent
    import jarvis.memory.learning as learning

    QCoreApplication.instance() or QCoreApplication([])
    learning_calls = []
    monkeypatch.setattr(
        learning, "mark_tool_ok",
        lambda name, args=None: learning_calls.append(("ok", name, args)))
    monkeypatch.setattr(
        learning, "record_tool_error",
        lambda name, args, error, request="": learning_calls.append(
            ("err", name, args)))
    monkeypatch.setattr(learning, "record_skill", lambda *a, **k: None)

    class DummyClient:
        api_key = ""

        def set_cancel_event(self, event):
            pass

        def warmup(self):
            pass

    settings = Settings()
    registry = ToolRegistry(settings)
    agent = Agent(DummyClient(), registry, settings)

    assert agent_module._canonical_tool_name(
        "files", {"action": "write"}) == "write_file"
    assert agent_module._canonical_tool_name(
        "files", {"action": "list"}) == "list_files"
    assert agent_module._canonical_tool_name(
        "app", {"action": "open_path"}) == "open_path"
    assert agent_module._canonical_tool_name(
        "window", {"action": "fullscreen"}) == "window_control"
    assert agent_module._canonical_tool_name(
        "media", {"action": "play_pause"}) == "media_control"
    assert agent_module._canonical_tool_name(
        "search", {"action": "weather"}) == "weather"
    assert agent_module._canonical_tool_name("write_file") == "write_file"

    # Erfolgs-Wache akzeptiert korrekte Gruppen-Erfolge.
    answer = "Ich habe die Datei geschrieben."
    ok = set()
    agent_module._record_ok_tool(
        ok, "files", {"action": "write", "path": "x.html",
                      "content": "<html>"})
    assert "files" in ok and "write_file" in ok
    assert agent._guard_truthful_answer(
        answer, "schreibe x.html", ok, None) == answer
    # Ohne Erfolg continues die Wache zu greifen.
    assert agent._guard_truthful_answer(
        answer, "schreibe x.html", set(), None) != answer

    opened = set()
    agent_module._record_ok_tool(
        opened, "app", {"action": "open_path", "path": "/tmp/x"})
    open_answer = "Die Datei wurde geöffnet."
    assert agent._guard_truthful_answer(
        open_answer, "öffne /tmp/x", opened, None) == open_answer
    failure = agent_module._failure_entry(
        "app", {"action": "open_path"}, "Datei fehlt")
    assert failure[0] == "open_path"
    assert "nicht geklappt" in agent._guard_truthful_answer(
        open_answer, "öffne /tmp/x", set(), failure).lower()

    # Bau-Fortschritt zaehlt auch Gruppen-Schreibaufrufe.
    agent._build_chars = 0
    agent._build_text = ""
    agent._build_html = False
    agent._build_last_path = ""
    executed = []
    agent._track_tool(
        "files", {"action": "write", "path": "x.html",
                  "content": "<html>"},
        True, "ok", "baue Seite", executed)
    assert agent._build_chars == len("<html>") and agent._build_html is True
    assert agent._build_last_path == "x.html"
    assert learning_calls[-1] == (
        "ok", "files", {"action": "write", "path": "x.html",
                        "content": "<html>"})
    agent._track_tool(
        "files", {"action": "append", "path": "x.html",
                  "content": "</html>"},
        True, "ok", "baue Seite", executed)
    assert agent._build_chars == len("<html></html>")
    assert agent._build_last_path == "x.html"
    assert executed == [
        ("files", {"action": "write", "path": "x.html",
                   "content": "<html>"}),
        ("files", {"action": "append", "path": "x.html",
                   "content": "</html>"}),
    ]

    # Pfad aus Gruppen-Aufruf im Verlauf erkennen.
    history = [{"role": "assistant", "content": json.dumps({
        "tool": "files",
        "arguments": {"action": "write", "path": "/tmp/bericht.pdf"},
    })}]
    assert agent._last_mentioned_path(history) == "/tmp/bericht.pdf"

    # Parallele Dateilisten-Ausgaben werden wie alte list_files formatiert.
    results = [("files", True, "Datei gefunden: /tmp/a.txt (10 B)"),
               ("memory", True, "Notiz gespeichert")]
    calls = [{"arguments": {"action": "list", "path": "/tmp"}},
             {"arguments": {"action": "take_note", "text": "x"}}]
    combined = agent._combine_tool_results(results, calls)
    assert "/tmp/a.txt" in combined and "Notiz gespeichert" in combined


# ---------------------------------------------------------------------------
# Kompakte Specs und Gruppenauswahl fuer die neuen Stichworte
# ---------------------------------------------------------------------------
def test_compact_specs_and_select_tools_cover_new_groups():
    registry = ToolRegistry(Settings())
    full = {s["name"]: s for s in json.loads(
        registry.specs_json(only=list(NEW_GROUPS)))}
    compact = {s["name"]: s for s in json.loads(
        registry.specs_json(compact=True, only=list(NEW_GROUPS)))}
    for group in NEW_GROUPS:
        assert compact[group]["description"] == full[group]["description"]
        assert len(compact[group]["description"]) <= 150
        caction = compact[group]["parameters"]["properties"]["action"]
        faction = full[group]["parameters"]["properties"]["action"]
        assert caction["enum"] == faction["enum"]
        assert caction["description"] == faction["description"]
        for action in caction["enum"]:
            assert f"'{action}' =" in caction["description"], (group, action)

    cases = {
        "Datei schreiben": {"files"},
        "Ordner erstellen": {"files"},
        "Systeminfo": {"system"},
        "Akku leer": {"system"},
        "Uhrzeit": {"system"},
        "Prozesse anzeigen": {"system"},
        "merke dir das": {"memory"},
        "Notiz speichern": {"memory"},
        "Zwischenablage lesen": {"memory"},
        "Preset schlafen": {"preset"},
        "Modell zerlegen": {"viewer3d"},
        "Suche im Web": {"search"},
        "Wetter Berlin": {"search"},
        "recherchiere": {"search"},
    }
    for query, expected_groups in cases.items():
        selected = {t.name for t in registry.select_tools(query)}
        groups = selected & set(ALL_VISIBLE_GROUPS)
        assert groups == expected_groups, (query, groups)
        specs = {s["name"]: s for s in json.loads(
            registry.specs_json(compact=True, query=query))}
        for group in expected_groups:
            assert group in specs, (query, group)
            desc = specs[group]["description"].lower()
            assert "wann benutzen:" in desc and "wann nicht:" in desc
            action_desc = specs[group]["parameters"]["properties"]["action"][
                "description"]
            for action in EXPECTED_ACTIONS[group]:
                assert f"'{action}' =" in action_desc, (query, group, action)
