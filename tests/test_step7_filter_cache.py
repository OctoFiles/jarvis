"""Tests fuer Schritt 7: Gruppen-Filterung und Prefix-Cache-Reihenfolge.

- Unklare/leere Anfragen bekommen nur Kern-Tools + Kern-Gruppen statt der
  Vollauswahl.
- Gruppen-Auswahl sendet keine doppelten Einzel-Tools aus sichtbaren Gruppen.
- Der System-Prompt steht statisch vorn (Persona, Tool-Specs, Regeln) und
  haengt Veraenderliches (# Jetzt, Laufzeit, Gedaechtnis, Lernblock) hinten an.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

os.environ.setdefault("JARVIS_ROOT", tempfile.mkdtemp(prefix="jarvis_step7_test_"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, ".")


def _registry():
    from jarvis.config.settings import Settings
    from jarvis.tools.registry import ToolRegistry

    return ToolRegistry(Settings())


def _visible_groups(registry):
    return {name for name in registry.names
            if getattr(registry._tools[name], "is_group_wrapper", False)}


def _group_children(registry):
    from jarvis.tools.registry import CORE_TOOL_NAMES

    children = set()
    for group in _visible_groups(registry):
        for tool in registry._groups[group].values():
            if tool.name not in CORE_TOOL_NAMES:
                children.add(tool.name)
    return children


def test_unclear_queries_use_core_groups_instead_of_full_selection() -> None:
    from jarvis.tools.registry import CORE_GROUP_NAMES

    registry = _registry()
    for query in ("", "Hm, mach das irgendwie anders",
                  "Hm, mach das irgendwie weiter"):
        tools = registry.select_tools(query)
        names = {t.name for t in tools}
        groups = names & _visible_groups(registry)
        assert set(CORE_GROUP_NAMES) <= groups, (query, groups)
        assert "preset" not in groups and "viewer3d" not in groups, groups
        assert "maps" in names, (query, sorted(names))
        assert len(names) < len(registry.names) // 2, (query, len(names))
        specs = {s["name"] for s in json.loads(
            registry.specs_json(compact=True, query=query))}
        assert set(CORE_GROUP_NAMES) <= specs, (query, specs)
        assert "preset" not in specs and "viewer3d" not in specs
        assert "maps" in specs
        # Keine alten Einzel-Tools aus sichtbaren Gruppen in der Auswahl.
        assert not (specs & _group_children(registry)), specs


def test_group_selection_has_no_duplicate_child_tools() -> None:
    registry = _registry()
    visible = _visible_groups(registry)
    children = _group_children(registry)
    cases = {
        "Mach die Lautstärke auf 30": {"volume"},
        "Öffne Chrome": {"app"},
        "Lies den Bildschirm vor": {"screen"},
        "Suche meine letzte PDF und fasse sie zusammen": {"files", "search"},
        "Nächster Titel": {"media"},
        "Mach irgendwas mit Titel": {"media"},
        "Wie komme ich zum nächsten Supermarkt?": set(),
    }
    for query, expected_groups in cases.items():
        names = {t.name for t in registry.select_tools(query)}
        assert names & visible == expected_groups, (query, names & visible)
        assert not (names & children), (query, sorted(names & children))
        assert len(names) < len(registry.names) // 2, (query, len(names))
    # Karten bleiben als eigenstaendiges Werkzeug erhalten.
    assert "maps" in {t.name for t in registry.select_tools(
        "Wie komme ich zum nächsten Supermarkt?")}

    # Filter-Schalter aus: specs_json(full=True) liefert weiterhin alles.
    full = {s["name"] for s in json.loads(
        registry.specs_json(compact=True, full=True))}
    assert {"files", "preset", "viewer3d", "set_system_volume"} <= full
    filtered = {s["name"] for s in json.loads(
        registry.specs_json(compact=True, query=""))}
    assert "preset" not in filtered and "set_system_volume" not in filtered


def _fake_dynamic(monkeypatch, mem: str, learn: str):
    from jarvis.ai import system_prompt as sp

    monkeypatch.setattr(sp, "memory_context_text", lambda q: mem)
    monkeypatch.setattr(
        sp, "learning_prompt_block",
        lambda q, tool_names=None: "# Lernen\n- " + learn)


def test_static_prompt_prefix_stays_equal_before_dynamic_tail(monkeypatch) -> None:
    from jarvis.ai.system_prompt import build_system_prompt

    specs = json.dumps([
        {"name": "open_app", "description": "App oeffnen",
         "parameters": {"required": [], "properties": {}}},
    ], ensure_ascii=False)

    prompts = []
    for mem, learn, rt in (
        ("MEMORY-ALPHA", "Alpha-Lektion", "\n\n# Laufzeit\n- Modell A"),
        ("MEMORY-BETA", "Beta-Lektion", "\n\n# Laufzeit\n- Modell B"),
    ):
        _fake_dynamic(monkeypatch, mem, learn)
        prompts.append(build_system_prompt(
            specs, user_query="Test Alpha" if "ALPHA" in mem else "Test Beta",
            tools_enabled=True, compact=True, runtime=rt))
    p1, p2 = prompts
    i1, i2 = p1.index("\n\n# Jetzt"), p2.index("\n\n# Jetzt")
    assert p1[:i1] == p2[:i2]
    assert p1.index("# Tools") < p1.index("# Regeln") < i1
    assert p1.index('"open_app"') < p1.index("# Regeln")
    # "# Laufzeit" steht auch statisch in den Regeln; der echte Laufzeitblock
    # (Modellname) kommt erst nach # Jetzt.
    assert i1 < p1.index("Modell A")
    # Schritt 11: Gedaechtnis steht als letzter Block am Prompt-Ende (Cache).
    assert p1.index("Alpha-Lektion") < p1.index("# Gedaechtnis")
    assert p1.rstrip().endswith("MEMORY-ALPHA")
    assert "MEMORY-BETA" not in p1 and "Modell A" not in p2

    # Auch der volle (nicht kompakte) Prompt haelt Dynamisches hinten.
    full1 = None
    _fake_dynamic(monkeypatch, "MEMORY-ALPHA", "Alpha-Lektion")
    full1 = build_system_prompt(
        specs, user_query="Test Alpha", tools_enabled=True, compact=False,
        runtime="\n\n# Laufzeit\n- Modell A", auto_approve=True)
    full2 = None
    _fake_dynamic(monkeypatch, "MEMORY-BETA", "Beta-Lektion")
    full2 = build_system_prompt(
        specs, user_query="Test Beta", tools_enabled=True, compact=False,
        runtime="\n\n# Laufzeit\n- Modell B", auto_approve=False)
    j1, j2 = full1.index("\n\n# Jetzt"), full2.index("\n\n# Jetzt")
    assert full1[:j1] == full2[:j2]
    assert full1.index("# Regeln") < j1
    assert j1 < full1.index("Modell A")
    assert full1.index("Rueckfragen sind abgeschaltet") > j1

    # Bau-Modus: Regeln/Tool-Specs vorn, Gedaechtnis/Lernen hinten.
    _fake_dynamic(monkeypatch, "MEMORY-ALPHA", "Alpha-Lektion")
    built = build_system_prompt(
        specs, user_query="Test Alpha", tools_enabled=True, build_mode=True)
    assert built.index("# Regeln") < built.index("MEMORY-ALPHA")


def test_small_talk_thinking_rule_moves_to_dynamic_tail() -> None:
    from jarvis.ai.system_prompt import build_system_prompt, runtime_block
    from jarvis.config.settings import Settings

    rt = runtime_block(Settings())
    without = build_system_prompt("", user_query="Wie geht es dir?",
                                  tools_enabled=False, runtime=rt)
    allowed = build_system_prompt("", user_query="Wie geht es dir?",
                                  tools_enabled=False, runtime=rt,
                                  allow_thinking=True)
    assert "ohne <thinking>" in without
    assert "ohne <thinking>" not in allowed
    assert without.index("ohne <thinking>") > without.index("# Jetzt")
    assert without.index("# Laufzeit") > without.index("# Jetzt")
