"""Tests fuer Schritt 3: Alias-Layer (alte Namen -> (Gruppe, action)).

* Alte Tool-Namen werden in get(), validate() und execute() auf (Gruppe,
  action) aufgeloest; die Gruppen selbst bleiben fuer das Modell unsichtbar.
* Rechte, Stufe, Bestaetigung und Audit-Log gelten pro Action, nicht
  pauschal pro Gruppe.
* Bestehende Aufrufer (u.a. Presets, command_fallback,
  context_pipeline, task_mode, Telegram) nutzen weiter alte Namen.
"""
from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

import pytest

import jarvis.tools.registry as registry_module
from jarvis.config.settings import Settings
from jarvis.tools.registry import (
    TIER_DESTRUCTIVE,
    TIER_MODIFY,
    TIER_READ,
    TOOL_GROUP_ALIASES,
    Tool,
    ToolRegistry,
    audit_redact_args,
)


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
# Eingebaute alte Namen: Aufloesung, Sichtbarkeit, Policy pro Action
# ---------------------------------------------------------------------------
def test_builtin_tools_resolve_to_groups_with_per_action_policy():
    registry = ToolRegistry(Settings())
    names = set(registry.names)

    expected = {
        "read_file": ("files", "read", TIER_READ),
        "write_file": ("files", "write", TIER_MODIFY),
        "delete_file": ("files", "delete", TIER_DESTRUCTIVE),
        "open_app": ("app", "open", TIER_MODIFY),
        "open_url": ("app", "open_url", TIER_MODIFY),
        "set_system_volume": ("volume", "set_volume", TIER_MODIFY),
        "play_music": ("media", "play_music", TIER_MODIFY),
        "screenshot": ("screen", "screenshot", TIER_READ),
        "maximize_window": ("window", "maximize", TIER_MODIFY),
        "set_setting": ("system", "set_setting", TIER_DESTRUCTIVE),
        "set_radio": ("system", "radio", TIER_DESTRUCTIVE),
        "create_tool": ("workshop", "create_tool", TIER_DESTRUCTIVE),
    }
    for old, (group, action, tier) in expected.items():
        tool = registry.get(old)
        assert tool is not None, old
        assert tool.group == group and tool.action == action, old
        assert tool.tier == tier, old
        assert registry.resolve_alias(old) == (group, action), old
        assert registry.tier_of(old) == tier, old
        assert registry._groups[group][action] is tool, old

    # Nicht in der Systemgruppe der Schritt-5-Auswahl: bleibt Einzel-Tool.
    assert registry.get("run_command").group == ""
    assert registry.get("run_command").action == ""

    # Jedes sichtbare Werkzeug ist einer Gruppe/Action zugeordnet, ein
    # Gruppen-Wrapper, ein Multi-Action-Werkzeug oder ein bewusst eigen-
    # staendiges Alt-Tool (z.B. run_command, das nicht in der Systemgruppe ist).
    for name in names:
        tool = registry.get(name)
        assert tool is not None, name
        if name in TOOL_GROUP_ALIASES:
            continue
        if getattr(tool, "is_group_wrapper", False):
            assert "action" in tool.parameters, name
        elif "action" in tool.parameters:
            continue
        else:
            assert not tool.group and not tool.action, name
            assert registry.resolve_alias(name) is None, name

    # Schritt 4: window, app, volume, media, screen sind sichtbar. Alle
    # uebrigen Gruppen bleiben intern und erscheinen nicht fuer das Modell.
    visible_groups = {
        "window", "app", "volume", "media", "screen",
        "files", "system", "memory", "preset", "viewer3d", "search",
    }
    all_group_names = {g for g, _a in TOOL_GROUP_ALIASES.values()}
    group_names = all_group_names - visible_groups
    assert visible_groups <= names
    assert not (group_names & names)
    spec_names = {s["name"] for s in json.loads(
        registry.specs_json(full=True))}
    compact_names = {s["name"] for s in json.loads(
        registry.specs_json(compact=True, full=True))}
    assert not (group_names & spec_names)
    assert not (group_names & compact_names)
    assert all(t.name not in group_names
               for t in registry.select_tools("Dateien lesen schreiben"))
    # Gruppen-Aufruf intern moeglich, ohne die Gruppe sichtbar zu machen.
    assert registry.get("workshop") is None
    assert registry.get("workshop", {"action": "create_tool"}) is registry._tools[
        "create_tool"]
    # Bestehende Modell-Aliase laufen weiter ueber den Alias-Layer.
    assert registry.get("list_dir") is registry._tools["list_files"]
    assert registry.resolve_alias("pc_control", {"action": "click"}) == (
        "pc_control", "click")
    assert registry.resolve_alias("close_tab", {}) == (
        "browser_control", "close_tab")
    if "maps" in names:
        assert registry.resolve_alias("get_location", {}) == (
            "maps", "geocode")
        assert registry.resolve_alias("karten", {"action": "route"}) == (
            "maps", "route")

    # Gleiche Gruppe "files", aber Policy pro Action (nicht pro Gruppe).
    gate = Settings()
    gate.require_confirmation = True
    reg = ToolRegistry(gate)
    assert reg.requires_confirmation("read_file", {"path": "x"}, "gui") is False
    assert reg.requires_confirmation("read_file", {"path": "x"}, "web") is False
    assert reg.requires_confirmation("write_file",
                                     {"path": "x", "content": "y"}, "gui") is False
    assert reg.requires_confirmation("write_file",
                                     {"path": "x", "content": "y"}, "web") is True
    assert reg.requires_confirmation("delete_file", {"path": "x"}, "gui") is True


# ---------------------------------------------------------------------------
# Synthetische Gruppe: alte Namen ohne sichtbares Tool + Policy pro Action
# ---------------------------------------------------------------------------
def _make_demo_registry(monkeypatch):
    settings = Settings()
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    entries = _capture_audit(monkeypatch)
    calls = []

    def read_tool(path):
        calls.append(("read", {"path": path}))
        return True, f"read:{path}"

    def write_tool(path, content):
        calls.append(("write", {"path": path, "content": content}))
        return True, f"write:{path}"

    def delete_tool(path):
        calls.append(("delete", {"path": path}))
        return True, f"delete:{path}"

    t_read = Tool(name="legacy_doc_read", description="",
                  parameters={"path": {"type": "string"}}, required=["path"],
                  func=read_tool, tier=TIER_READ)
    t_write = Tool(name="legacy_doc_write", description="",
                   parameters={"path": {"type": "string"},
                               "content": {"type": "string"}},
                   required=["path", "content"], func=write_tool,
                   tier=TIER_MODIFY)
    t_delete = Tool(name="legacy_doc_delete", description="",
                    parameters={"path": {"type": "string"}}, required=["path"],
                    func=delete_tool, tier=TIER_DESTRUCTIVE, risky=True,
                    confirm_template=lambda a: "delete " + str(a.get("path")))
    registry.register_group(
        "legacy_docs",
        {"read": t_read, "write": t_write, "delete": t_delete},
        aliases={"old_doc_read": "read"},
    )
    return registry, entries, calls


def test_group_resolution_validation_and_per_action_audit(monkeypatch):
    registry, entries, calls = _make_demo_registry(monkeypatch)
    before_names = list(registry.names)
    assert "legacy_docs" not in registry.names
    assert "legacy_doc_read" not in registry.names

    # Aufloesung in get()/resolve_alias() - auch fuer Aliase ohne sichtbares Tool.
    assert registry.resolve_alias("legacy_doc_read") == ("legacy_docs", "read")
    assert registry.resolve_alias("old_doc_read") == ("legacy_docs", "read")
    assert registry.resolve_alias("legacy_doc_delete") == ("legacy_docs", "delete")
    assert registry.resolve_alias("legacy_docs", {"action": "write"}) == (
        "legacy_docs", "write")
    assert registry.get("legacy_doc_read").tier == TIER_READ
    assert registry.get("legacy_doc_write").tier == TIER_MODIFY
    assert registry.get("legacy_doc_delete").tier == TIER_DESTRUCTIVE
    assert registry.tier_of("legacy_doc_read") == TIER_READ
    assert registry.tier_of("legacy_doc_write") == TIER_MODIFY
    assert registry.tier_of("legacy_doc_delete") == TIER_DESTRUCTIVE
    assert registry.get("legacy_docs") is None
    assert registry.get("legacy_docs", {"action": "read"}).tier == TIER_READ

    # Validierung pro Action: alte Namen und Gruppenaufruf nutzen das
    # Parameterschema der jeweiligen Action.
    assert registry.validate("legacy_doc_read", {"path": "a"}) == (True, "")
    assert registry.validate("old_doc_read", {"path": "a"}) == (True, "")
    assert registry.validate("legacy_doc_read", {})[0] is False
    assert registry.validate("legacy_docs", {"action": "read", "path": "a"}) == (
        True, "")
    ok, msg = registry.validate("legacy_docs", {"action": "write", "path": "a"})
    assert not ok and "content" in msg
    ok, msg = registry.validate("legacy_docs", {"action": "read"})
    assert not ok and "path" in msg
    ok, msg = registry.validate("legacy_docs", {"action": "nope"})
    assert not ok and "Unbekannte Aktion" in msg
    ok, msg = registry.validate("legacy_docs", {})
    assert not ok and "Fehlende Aktion" in msg

    # Bestaetigung pro Action (nicht pro Gruppe).
    assert registry.requires_confirmation("legacy_doc_read", {"path": "a"}, "web") is False
    assert registry.requires_confirmation("legacy_doc_write",
                                          {"path": "a", "content": "b"}, "gui") is False
    assert registry.requires_confirmation("legacy_doc_write",
                                          {"path": "a", "content": "b"}, "web") is True
    assert registry.requires_confirmation("legacy_doc_delete", {"path": "a"}, "gui") is True
    assert registry.get("legacy_doc_delete").confirmation_text({"path": "d.txt"}) == (
        "delete d.txt")

    # execute ueber alten Namen: Lesen lokal, Audit pro Action.
    ok, _msg = registry.execute("legacy_doc_read", {"path": "a.txt"}, source="gui")
    assert ok and calls[-1] == ("read", {"path": "a.txt"})
    started = [e for e in entries
               if e["action"] == "started" and e["tool"] == "legacy_doc_read"][-1]
    assert started["tier"] == TIER_READ
    assert started["group"] == "legacy_docs"
    assert started["tool_action"] == "read"
    assert started["confirm"] is False
    done = entries[-1]
    assert done["action"] == "ok" and done["tool"] == "legacy_doc_read"
    assert done["tier"] == TIER_READ and done["group"] == "legacy_docs"
    assert done["tool_action"] == "read" and done["confirm"] is False

    # Schreiben lokal (Stufe 2 ohne Rueckfrage) - anderer Audit-Eintrag.
    ok, _msg = registry.execute("legacy_doc_write",
                                {"path": "b.txt", "content": "hi"}, source="gui")
    assert ok and calls[-1] == ("write", {"path": "b.txt", "content": "hi"})
    assert entries[-1]["tier"] == TIER_MODIFY
    assert entries[-1]["tool_action"] == "write"
    assert entries[-1]["group"] == "legacy_docs"

    # Lesen ueber Remote ohne Bestaetigung erlaubt (Stufe 1).
    ok, _msg = registry.execute("old_doc_read", {"path": "r.txt"}, source="web")
    assert ok and calls[-1] == ("read", {"path": "r.txt"})
    assert entries[-1]["tier"] == TIER_READ
    assert entries[-1]["tool_action"] == "read"

    # Schreiben ueber Web: ohne Bestaetigung verweigert, mit Freigabe erlaubt.
    n_calls = len(calls)
    ok, msg = registry.execute("legacy_doc_write",
                               {"path": "c.txt", "content": "x"}, source="web")
    assert not ok and "Bestaetigung" in msg and len(calls) == n_calls
    denied = entries[-1]
    assert denied["action"] == "denied" and denied["tier"] == TIER_MODIFY
    assert denied["group"] == "legacy_docs"
    assert denied["tool_action"] == "write" and denied["confirm"] is False
    ok, _msg = registry.execute("legacy_doc_write",
                                {"path": "c.txt", "content": "x"}, source="web",
                                confirm_approved=True)
    assert ok and calls[-1] == ("write", {"path": "c.txt", "content": "x"})
    assert entries[-1]["action"] == "ok" and entries[-1]["confirm"] is True

    # Loeschen (Stufe 3): lokal ohne Freigabe verweigert, mit Freigabe erlaubt.
    n_calls = len(calls)
    ok, msg = registry.execute("legacy_doc_delete", {"path": "d.txt"}, source="gui")
    assert not ok and "Stufe 3" in msg and len(calls) == n_calls
    denied = entries[-1]
    assert denied["action"] == "denied" and denied["tier"] == TIER_DESTRUCTIVE
    assert denied["tool_action"] == "delete" and denied["group"] == "legacy_docs"
    ok, _msg = registry.execute("legacy_doc_delete", {"path": "d.txt"},
                                source="gui", confirm_approved=True)
    assert ok and calls[-1] == ("delete", {"path": "d.txt"})
    assert entries[-1]["action"] == "ok" and entries[-1]["tier"] == TIER_DESTRUCTIVE
    assert entries[-1]["confirm"] is True
    assert entries[-1]["tool"] == "legacy_doc_delete"

    # Gruppenaufruf direkt: action wird aufgeloest und nicht an die
    # Action-Funktion weitergegeben (sonst TypeError).
    ok, _msg = registry.execute("legacy_docs",
                                {"action": "read", "path": "g.txt"}, source="gui")
    assert ok and calls[-1] == ("read", {"path": "g.txt"})
    assert entries[-1]["tool"] == "legacy_doc_read"
    assert entries[-1]["group"] == "legacy_docs"
    assert entries[-1]["tool_action"] == "read"
    assert "action" not in calls[-1][1]
    n_calls = len(calls)
    ok, _msg = registry.execute("legacy_docs",
                                {"action": "delete", "path": "g.txt"}, source="gui")
    assert not ok and len(calls) == n_calls
    assert entries[-1]["tier"] == TIER_DESTRUCTIVE
    assert entries[-1]["tool_action"] == "delete"

    # Unbekannte/fehlende Aktion wird abgelehnt und pro Action protokolliert.
    ok, msg = registry.execute("legacy_docs", {"action": "nope"}, source="gui")
    assert not ok and "Unbekannte Aktion" in msg and len(calls) == n_calls
    assert entries[-1]["action"] == "failed"
    assert entries[-1]["group"] == "legacy_docs"
    assert entries[-1]["tool_action"] == "nope"
    ok, msg = registry.execute("legacy_docs", {}, source="gui")
    assert not ok and "Fehlende Aktion" in msg and len(calls) == n_calls
    assert entries[-1]["action"] == "failed"
    assert entries[-1]["tool_action"] is None

    # Auch eine nachtraegliche Audit-Meldung (z.B. Ablehnung im Agenten)
    # wird ohne explizite Gruppe/Action korrekt pro Action ergaenzt.
    registry.audit(action="denied", source="gui", tool="legacy_doc_delete",
                   args={"path": "x"}, ok=False,
                   error="Bestaetigung abgelehnt", confirm=False)
    last = entries[-1]
    assert last["group"] == "legacy_docs"
    assert last["tool_action"] == "delete"
    assert last["tier"] == TIER_DESTRUCTIVE

    # Sichtbarkeit bleibt unveraendert: keine neuen Gruppen-/Alias-Tools
    # tauchen fuer das Modell auf.
    assert registry.names == before_names
    spec_names = {s["name"] for s in json.loads(
        registry.specs_json(full=True))}
    assert not ({"legacy_docs", "legacy_doc_read", "legacy_doc_write",
                 "legacy_doc_delete", "old_doc_read"} & spec_names)


def test_no_confirm_is_checked_per_action(monkeypatch):
    monkeypatch.setattr(
        registry_module, "NO_CONFIRM_TOOLS",
        registry_module.NO_CONFIRM_TOOLS | {"legacy_direct"},
    )
    settings = Settings()
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    _capture_audit(monkeypatch)
    calls = []

    def direct():
        calls.append("direct")
        return True, "direct ok"

    def other():
        calls.append("other")
        return True, "other ok"

    direct_tool = Tool(name="legacy_direct", description="", parameters={},
                       required=[], func=direct, tier=TIER_MODIFY)
    other_tool = Tool(name="legacy_other", description="", parameters={},
                      required=[], func=other, tier=TIER_MODIFY)
    registry.register_group("direct_demo",
                            {"direct": direct_tool, "other": other_tool})

    assert registry.requires_confirmation("legacy_direct", {}, "web") is False
    assert registry.requires_confirmation("legacy_other", {}, "web") is True
    ok, msg = registry.execute("legacy_direct", {}, source="web")
    assert ok and calls == ["direct"], (ok, msg)
    ok, msg = registry.execute("legacy_other", {}, source="web")
    assert not ok and "Bestaetigung" in msg and calls == ["direct"]


def test_real_old_tool_execute_uses_action_policy_and_audit(tmp_path, monkeypatch):
    settings = Settings()
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    entries = _capture_audit(monkeypatch)

    # Alter Name (get_clock) wird ueber die Gruppe "system" ausgefuehrt.
    ok, msg = registry.execute("get_clock", {}, source="gui")
    assert ok and "Uhr" in msg, (ok, msg)
    done = entries[-1]
    assert done["action"] == "ok" and done["tool"] == "get_clock"
    assert done["group"] == "system" and done["tool_action"] == "clock"
    assert done["tier"] == TIER_READ

    # Gruppenaufruf direkt: action wird aufgeloest und nicht weitergegeben.
    ok, msg = registry.execute("system", {"action": "clock"}, source="gui")
    assert ok and "Uhr" in msg, (ok, msg)
    done = entries[-1]
    assert done["action"] == "ok" and done["tool"] == "get_clock"
    assert done["group"] == "system" and done["tool_action"] == "clock"
    assert done["tier"] == TIER_READ

    # Loeschen ohne Freigabe wird vor der Ausfuehrung pro Action verweigert.
    n_entries = len(entries)
    ok, msg = registry.execute("delete_file", {"path": str(tmp_path / "x.txt")},
                               source="gui")
    assert not ok and "Stufe 3" in msg, (ok, msg)
    assert any(e["action"] == "denied" and e["tool"] == "delete_file"
               and e["group"] == "files" and e["tool_action"] == "delete"
               and e["tier"] == TIER_DESTRUCTIVE
               for e in entries[n_entries:])

    # Nicht-Objekt-Argumente werden sauber abgelehnt und sicher protokolliert.
    ok, msg = registry.execute("get_clock", ["bad"], source="gui")  # type: ignore[arg-type]
    assert not ok and "JSON-Objekt" in msg, (ok, msg)
    assert audit_redact_args(["bad"]) == {"arguments": "['bad']"}


def test_group_call_applies_action_arg_aliases_and_rejects_bad_action():
    registry = ToolRegistry(Settings())
    # Gruppenaufruf hat dieselbe Parameter-Normalisierung wie der alte Name.
    args = {"action": "replace", "path": "x",
            "old_string": "a", "new_string": "b"}
    ok, msg = registry.validate("files", args)
    assert ok, (ok, msg)
    assert args["find"] == "a" and args["replace"] == "b"
    assert "old_string" not in args and "new_string" not in args
    args = {"action": "focus", "query": "Chrome"}
    ok, msg = registry.validate("window", args)
    assert ok, (ok, msg)
    assert args["title"] == "Chrome" and "query" not in args
    res = registry.resolve("files", {"action": "replace", "path": "x",
                                     "old_string": "a", "new_string": "b"})
    assert res.args["find"] == "a" and res.args["replace"] == "b"
    # Ungueltige Action wird vom Resolver nicht als gueltiges Paar gemeldet.
    assert registry.resolve_alias("pc_control", {"action": "click"}) == (
        "pc_control", "click")
    assert registry.resolve_alias("pc_control", {"action": "ungueltig"}) is None
    ok, msg = registry.validate("pc_control", {"action": "ungueltig"})
    assert not ok and "action" in msg


def test_group_action_name_alone_does_not_bypass_confirmation():
    # "click" steht in NO_CONFIRM_TOOLS (fuer das Alt-Tool) - eine neue
    # Gruppen-Action mit gleichem Namen darf die Rueckfrage nicht umgehen.
    assert "click" in registry_module.NO_CONFIRM_TOOLS
    settings = Settings()
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    danger = Tool(name="danger_tool", description="", parameters={},
                  required=[], func=lambda: (True, "ok"),
                  tier=TIER_DESTRUCTIVE, risky=True)
    registry.register_group("danger_group", {"click": danger})
    assert registry.requires_confirmation("danger_tool", {}, "gui") is True
    assert registry.requires_confirmation(
        "danger_group", {"action": "click"}, "gui") is True
    # Bestehendes Alt-Tool bleibt wie bisher ohne Rueckfrage.
    assert registry.requires_confirmation("click", {}, "gui") is False


def test_group_registration_errors_and_unregister_cleanup(monkeypatch):
    registry = ToolRegistry(Settings())
    _capture_audit(monkeypatch)
    t = Tool(name="legacy_cleanup", description="", parameters={}, required=[],
             func=lambda: (True, "ok"), tier=TIER_READ)
    registry._add(t)
    registry.register_group("cleanup_group", {"get": t})
    assert registry.resolve_alias("legacy_cleanup") == ("cleanup_group", "get")
    assert registry.get("legacy_cleanup") is t

    with pytest.raises(ValueError):
        registry.register_group("bad", {"x": "kein Tool"})
    with pytest.raises(ValueError):
        registry.register_alias("something", "cleanup_group", "missing")
    with pytest.raises(ValueError):
        registry.register_alias("", "cleanup_group", "get")

    # Ungueltiger Alias bricht vor jeder Aenderung ab (kein Teilzustand).
    t2 = Tool(name="partial_tool", description="", parameters={}, required=[],
              func=lambda: (True, "ok"), tier=TIER_READ)
    with pytest.raises(ValueError):
        registry.register_group("partial_group", {"get": t2},
                                aliases={"x": "missing"})
    assert "partial_group" not in registry._groups
    assert "partial_tool" not in registry._aliases
    assert t2.group == "" and t2.action == ""

    registry.unregister("legacy_cleanup")
    assert registry.get("legacy_cleanup") is None
    assert registry.resolve_alias("legacy_cleanup") is None
    assert registry.validate("legacy_cleanup", {})[0] is False
    ok, msg = registry.execute("legacy_cleanup", {}, source="gui")
    assert not ok and "Unbekanntes Tool" in msg


# ---------------------------------------------------------------------------
# Bestehende Aufrufer nutzen weiter alte Namen
# ---------------------------------------------------------------------------
def test_old_names_still_available_for_existing_components():
    registry = ToolRegistry(Settings())
    from jarvis.ai import task_mode
    from jarvis.ai.command_fallback import detect_command, detect_fast_command
    from jarvis.tools import context_pipeline, presets

    preset_tools = {
        step.get("tool")
        for steps in presets._DEFAULTS.values()
        for step in steps
        if isinstance(step, dict) and step.get("tool")
    }
    assert preset_tools
    for name in (preset_tools | set(task_mode.BUILD_TOOLS)
                 | set(context_pipeline._KNOWN_TOOLS)):
        tool = registry.get(name)
        assert tool is not None, name
        if registry.resolve_alias(name) is None:
            # Multi-Action-Tools brauchen action; eigenstaendige Alt-Tools
            # (z.B. set_focus_mode) bleiben ungruppiert und ohne action.
            assert ("action" in tool.parameters
                    or (not tool.group and not tool.action)), name
            if tool.group or tool.action or "action" in tool.parameters:
                actions = ((tool.parameters.get("action") or {}).get("enum")
                           or ["click"])
                assert registry.resolve_alias(
                    name, {"action": actions[0]}) is not None, name

    for text, expected_tool in (
        ("Mach die Lautstärke auf 30", "set_system_volume"),
        ("Mach Pause", "media_control"),
    ):
        cmd = detect_fast_command(text)
        assert cmd and cmd[0] == expected_tool, (text, cmd)
        assert registry.get(cmd[0]) is not None
        args = dict(cmd[1])
        ok, msg = registry.validate(cmd[0], args)
        assert ok, (cmd, msg)

    cmd = detect_command("Öffne Chrome")
    assert cmd and cmd[0] == "open_app", cmd
    assert registry.get(cmd[0]) is not None
    args = dict(cmd[1])
    ok, msg = registry.validate(cmd[0], args)
    assert ok, (cmd, msg)

    # Telegram-Quelle: alter Name bleibt gueltig und fragt pro Action nach.
    gate = Settings()
    gate.require_confirmation = True
    reg = ToolRegistry(gate)
    assert reg.resolve_alias("write_file") == ("files", "write")
    assert reg.get("write_file") is not None
    assert reg.requires_confirmation("write_file",
                                     {"path": "x", "content": "y"},
                                     "telegram") is True
    assert reg.requires_confirmation("read_file", {"path": "x"},
                                     "telegram") is False
