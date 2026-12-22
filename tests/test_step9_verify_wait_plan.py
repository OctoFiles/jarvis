"""Tests fuer Schritt 9: verify, wait_for und plan.

Keine echten Fenster-/Systemaktionen: Fenster, Dateipfade, UI-Suche und
Lautstaerke werden gemockt. Audit-Schreibzugriffe sind fuer diese Tests
deaktiviert, damit kein echtes actions.log veraendert wird.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

os.environ.setdefault("JARVIS_ROOT", tempfile.mkdtemp(prefix="jarvis_step9_test_"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, ".")

import pytest


@pytest.fixture
def registry(monkeypatch):
    from jarvis.config.settings import Settings
    from jarvis.tools import registry as registry_module
    from jarvis.tools.registry import ToolRegistry

    monkeypatch.setattr(registry_module, "write_action_audit",
                        lambda *args, **kwargs: True)
    return ToolRegistry(Settings())


def test_step9_tools_registered_with_tier_and_descriptions(registry) -> None:
    from jarvis.tools.registry import CORE_TOOL_NAMES, TIER_READ

    for name in ("verify", "wait_for", "plan"):
        tool = registry.get(name)
        assert tool is not None, name
        assert tool.name == name
        assert tool.tier == TIER_READ, (name, tool.tier)
        assert getattr(tool, "verify", False) is False
        assert "Wann benutzen" in tool.description, tool.description
        assert "Wann nicht" in tool.description, tool.description
        assert len(tool.description) <= 150, (name, len(tool.description))
        assert name in CORE_TOOL_NAMES

    specs = json.loads(registry.specs_json(compact=True, query=""))
    by_name = {spec["name"]: spec for spec in specs}
    for name in ("verify", "wait_for", "plan"):
        assert name in by_name, sorted(by_name)
        desc = by_name[name]["description"]
        assert "Wann benutzen" in desc and "Wann nicht" in desc, desc

    # Pflichtparameter werden ueber das Schema geprueft.
    ok, message = registry.execute("verify", {}, source="gui")
    assert not ok and "kind" in message, (ok, message)
    ok, message = registry.execute("wait_for", {"kind": "window"}, source="gui")
    assert not ok and "name" in message, (ok, message)
    ok, message = registry.execute("plan", {}, source="gui")
    assert not ok and "action" in message, (ok, message)

    # Kern-Tools sind auch bei unklaren Anfragen und Aktionshinweisen dabei.
    for query in ("", "plane die Aufgabe", "prüfe ob das Fenster offen ist",
                  "warte auf das Fenster"):
        assert registry.needs_tools(query), query
        names = {tool.name for tool in registry.select_tools(query)}
        assert {"verify", "wait_for", "plan"} <= names, (query, sorted(names))


def test_verify_window_open_active_unavailable_and_hook(registry, monkeypatch) -> None:
    from jarvis.tools import registry as registry_module
    from jarvis.tools import verify_tools

    seen = []

    def fake_probe(candidate):
        seen.append(candidate)
        return "chrome" in candidate.lower()

    monkeypatch.setattr(verify_tools, "_window_exists_probe", fake_probe)
    ok, message = registry.execute(
        "verify", {"kind": "window", "name": "Chrome"}, source="gui")
    assert ok and "Bestaetigt" in message and "Chrome" in message, message
    assert seen

    ok, message = registry.execute(
        "verify", {"kind": "window", "name": "Mozilla Thunderbird"},
        source="gui")
    assert not ok and "Nicht bestaetigt" in message, message
    assert "nicht_erkennbar" in message

    monkeypatch.setattr(
        verify_tools, "_active_window_matches",
        lambda candidates: (True, "ok")
        if any("chrome" in c.lower() for c in candidates)
        else (False, "nicht_erkennbar"))
    ok, message = registry.execute(
        "verify", {"kind": "window", "name": "Chrome", "active": True},
        source="gui")
    assert ok and "aktiv" in message, message
    ok, message = registry.execute(
        "verify", {"kind": "window", "name": "Firefox", "active": True},
        source="gui")
    assert not ok and "nicht aktiv" in message, message

    monkeypatch.setattr(verify_tools, "_window_exists_probe", lambda c: None)
    monkeypatch.setattr(verify_tools, "_visible_window_titles", lambda: [])
    monkeypatch.setattr(verify_tools.platform_compat,
                        "window_list_available", lambda: False)
    ok, message = registry.execute(
        "verify", {"kind": "window", "name": "Chrome"}, source="gui")
    assert not ok and "nicht_verifizierbar" in message, message

    # Der bestehende open_app-Verify-Hook nutzt dieselbe Logik.
    assert any(c.lower() == "chrome"
               for c in registry_module._open_app_verify_candidates("Chrome"))
    ok, state = registry_module._verify_open_app_state("", {"name": "Chrome"})
    assert ok and state == "ok", (ok, state)
    assert registry._tools["open_app"].verify_check is registry_module._verify_open_app_state


def test_verify_file_and_volume(registry, monkeypatch, tmp_path) -> None:
    from jarvis.tools import app_control_extra, file_tools

    monkeypatch.setattr(file_tools, "workspace_dir", lambda: tmp_path)
    target = tmp_path / "bericht.txt"
    target.write_text("ok", encoding="utf-8")
    ok, message = registry.execute(
        "verify", {"kind": "file", "path": "bericht.txt"}, source="gui")
    assert ok and "Datei vorhanden" in message, message
    # Auch Ordner und Dateitypen ausserhalb der Lese-/Schreib-Allowlist
    # duerfen per Existenzpruefung bestaetigt werden.
    folder = tmp_path / "unterordner"
    folder.mkdir()
    ok, message = registry.execute(
        "verify", {"kind": "file", "path": "unterordner"}, source="gui")
    assert ok and "Ordner vorhanden" in message, message
    pdf = tmp_path / "bericht.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    ok, message = registry.execute(
        "verify", {"kind": "file", "path": "bericht.pdf"}, source="gui")
    assert ok and "Datei vorhanden" in message, message
    ok, message = registry.execute(
        "verify", {"kind": "file", "path": "fehlt.pdf"}, source="gui")
    assert not ok and "nicht gefunden" in message, message
    ok, message = registry.execute(
        "verify", {"kind": "file", "path": "fehlt.txt"}, source="gui")
    assert not ok and "nicht gefunden" in message, message
    ok, message = registry.execute(
        "verify", {"kind": "file", "path": "../ausserhalb.txt"}, source="gui")
    assert not ok and "Zugriff verweigert" in message, message
    ok, message = registry.execute(
        "verify", {"kind": "file", "path": ""}, source="gui")
    assert not ok and "path" in message, message

    monkeypatch.setattr(app_control_extra, "get_system_volume",
                        lambda: (True, "System-Lautstaerke: 30%."))
    ok, message = registry.execute(
        "verify", {"kind": "volume", "expected": 30}, source="gui")
    assert ok and "30%" in message, message
    ok, message = registry.execute(
        "verify", {"kind": "volume", "expected": 45}, source="gui")
    assert not ok and "30%" in message and "45" in message, message

    monkeypatch.setattr(app_control_extra, "get_system_volume",
                        lambda: (True, "System-Lautstaerke: 30% [stumm]."))
    ok, message = registry.execute(
        "verify", {"kind": "volume", "expected": 30}, source="gui")
    assert not ok and "stumm" in message, message

    monkeypatch.setattr(app_control_extra, "get_system_volume",
                        lambda: (True, "System-Lautstaerke: 31%."))
    ok, message = registry.execute(
        "verify", {"kind": "volume", "expected": 30, "tolerance": 2},
        source="gui")
    assert ok and "31%" in message, message

    monkeypatch.setattr(app_control_extra, "get_system_volume",
                        lambda: (False, "pactl fehlt"))
    ok, message = registry.execute(
        "verify", {"kind": "volume", "expected": 30}, source="gui")
    assert not ok and "nicht_verifizierbar" in message, message

    ok, message = registry.execute(
        "verify", {"kind": "unbekannt"}, source="gui")
    assert not ok and "window" in message and "file" in message, message
    from jarvis.tools import verify_tools
    ok, message = verify_tools.verify(kind="unbekannt")
    assert not ok and "Unbekannter kind" in message, message


def test_wait_for_window_polls_until_found_timeout_unavailable(
        registry, monkeypatch) -> None:
    from jarvis.tools import verify_tools

    monkeypatch.setattr(verify_tools, "WAIT_POLL_INTERVAL", 0.005)
    responses = iter([(False, "nicht_erkennbar"),
                      (False, "nicht_erkennbar"),
                      (True, "ok")])
    calls = {"n": 0}

    def fake_window_state(name, active=False):
        calls["n"] += 1
        return next(responses, (False, "nicht_erkennbar"))

    monkeypatch.setattr(verify_tools, "verify_window_state", fake_window_state)
    ok, message = registry.execute(
        "wait_for", {"kind": "window", "name": "Chrome", "timeout": 0.5},
        source="gui")
    assert ok and "gefunden" in message and calls["n"] == 3, (ok, message, calls)

    monkeypatch.setattr(
        verify_tools, "verify_window_state",
        lambda name, active=False: (False, "nicht_erkennbar"))
    started = time.monotonic()
    ok, message = registry.execute(
        "wait_for", {"kind": "window", "name": "Nirgendwo", "timeout": 0.03},
        source="gui")
    assert not ok and "Timeout" in message, message
    assert time.monotonic() - started < 1.0

    monkeypatch.setattr(
        verify_tools, "verify_window_state",
        lambda name, active=False: (False, "nicht_verifizierbar"))
    started = time.monotonic()
    ok, message = registry.execute(
        "wait_for", {"kind": "window", "name": "Chrome", "timeout": 5},
        source="gui")
    assert not ok and "nicht verfuegbar" in message, message
    assert time.monotonic() - started < 0.5


def test_wait_for_ui_element_success_timeout_unavailable(
        registry, monkeypatch) -> None:
    from jarvis.tools import ui_automation, verify_tools

    monkeypatch.setattr(verify_tools, "WAIT_POLL_INTERVAL", 0.005)
    responses = iter([
        (True, "Kein UI-Element mit dem Namen 'OK' in Fenster 'Dialog' gefunden."),
        (True, "1 Treffer fuer 'OK' in Fenster 'Dialog':\nButton 'OK'"),
    ])
    calls = []

    def fake_find(name="", window_title="", **kwargs):
        calls.append((name, window_title))
        return next(responses, (True, "Kein UI-Element mit dem Namen 'OK' gefunden."))

    monkeypatch.setattr(ui_automation, "find_ui_element", fake_find)
    ok, message = registry.execute(
        "wait_for",
        {"kind": "ui_element", "name": "OK", "window_title": "Dialog",
         "timeout": 0.5},
        source="gui")
    assert ok and "UI-Element" in message, message
    assert len(calls) == 2 and calls[0] == ("OK", "Dialog"), calls

    monkeypatch.setattr(
        ui_automation, "find_ui_element",
        lambda name="", window_title="": (
            True, "Kein UI-Element mit dem Namen 'OK' gefunden."))
    started = time.monotonic()
    ok, message = registry.execute(
        "wait_for", {"kind": "ui_element", "name": "OK", "timeout": 0.03},
        source="gui")
    assert not ok and "Timeout" in message, message
    assert time.monotonic() - started < 1.0

    monkeypatch.setattr(
        ui_automation, "find_ui_element",
        lambda name="", window_title="": (
            False, "UI-Automation nicht verfuegbar (uiautomation): fehlt"))
    started = time.monotonic()
    ok, message = registry.execute(
        "wait_for", {"kind": "ui_element", "name": "OK", "timeout": 5},
        source="gui")
    assert not ok and "nicht verfuegbar" in message, message
    assert "nicht_verifizierbar" in message
    assert time.monotonic() - started < 0.5

    monkeypatch.setattr(
        ui_automation, "find_ui_element",
        lambda name="", window_title="": (
            False, "UI-Element-Suche fehlgeschlagen: COM kaputt"))
    started = time.monotonic()
    ok, message = registry.execute(
        "wait_for", {"kind": "ui_element", "name": "OK", "timeout": 5},
        source="gui")
    assert not ok and "fehlgeschlagen" in message, message
    assert time.monotonic() - started < 0.5


def test_plan_flow_via_registry(registry) -> None:
    ok, message = registry.execute(
        "plan",
        {"action": "create", "goal": "Chrome einrichten",
         "steps": ["Chrome oeffnen", "Fenster pruefen", "Lautstaerke setzen"]},
        source="gui")
    assert ok and "Plan: Chrome einrichten" in message, message
    assert "[ ] 1. Chrome oeffnen" in message
    assert "(0/3 erledigt" in message

    ok, message = registry.execute(
        "plan", {"action": "start", "step": 1}, source="gui")
    assert ok and "[>] 1. Chrome oeffnen" in message, message

    ok, message = registry.execute(
        "plan", {"action": "done", "step": 1, "note": "offen"}, source="gui")
    assert ok and "[x] 1. Chrome oeffnen" in message, message
    assert "1/3 erledigt" in message and "Notiz: offen" in message
    assert "Naechster Schritt: 2. Fenster pruefen" in message

    ok, message = registry.execute(
        "plan", {"action": "fail", "step": 2}, source="gui")
    assert ok and "[!] 2. Fenster pruefen" in message, message
    assert "fehlgeschlagen" in message

    ok, message = registry.execute(
        "plan", {"action": "skip", "step": 2}, source="gui")
    assert ok and "[-] 2. Fenster pruefen" in message, message

    ok, message = registry.execute(
        "plan", {"action": "status"}, source="gui")
    assert ok and "[x] 1." in message and "[-] 2." in message, message
    assert "[ ] 3." in message

    ok, message = registry.execute(
        "plan", {"action": "done", "step": 3}, source="gui")
    assert ok and "Plan abgeschlossen" in message, message
    assert "(2/3 erledigt" in message

    ok, message = registry.execute(
        "plan", {"action": "reset"}, source="gui")
    assert ok and "geloescht" in message, message
    ok, message = registry.execute(
        "plan", {"action": "status"}, source="gui")
    assert ok and "Kein aktiver Plan" in message, message

    # Fehlerfaelle
    ok, message = registry.execute(
        "plan", {"action": "done", "step": 1}, source="gui")
    assert not ok and "Noch kein Plan" in message, message
    ok, message = registry.execute(
        "plan", {"action": "create", "goal": "", "steps": ["A"]}, source="gui")
    assert not ok and "Ziel" in message, message
    ok, message = registry.execute(
        "plan", {"action": "create", "goal": "X", "steps": []}, source="gui")
    assert not ok and "Schritt" in message, message
    ok, message = registry.execute(
        "plan", {"action": "quatsch"}, source="gui")
    assert not ok and "action" in message, message

    # Schritte als Text mit Nummerierung werden akzeptiert.
    ok, message = registry.execute(
        "plan", {"action": "create", "goal": "Kurz", "steps": "1. A; 2. B"},
        source="gui")
    assert ok and "[ ] 1. A" in message and "[ ] 2. B" in message, message
    ok, message = registry.execute(
        "plan", {"action": "done", "step": 9}, source="gui")
    assert not ok and "existiert nicht" in message, message


def test_task_plan_direct_limits_and_summary() -> None:
    from jarvis.ai.task_mode import PLAN_MAX_STEPS, TaskPlan
    from jarvis.tools.task_plan import TaskPlan as NeutralTaskPlan

    assert TaskPlan is NeutralTaskPlan
    plan = TaskPlan()
    ok, message = plan.create("Ziel", "\n".join(
        f"Schritt {i}" for i in range(1, 4)))
    assert ok and plan.summary()["total"] == 3, message

    ok, _ = plan.update("start", 2)
    assert ok and plan.steps[1].status == "active"
    ok, _ = plan.update("start", 3)
    assert ok and plan.steps[1].status == "open"
    assert plan.steps[2].status == "active"
    ok, _ = plan.update("done", 3)
    assert ok and plan.summary()["done"] == 1
    assert plan.summary()["percent"] == 33

    too_many = [f"S{i}" for i in range(PLAN_MAX_STEPS + 1)]
    ok, message = plan.create("Zu viel", too_many)
    assert not ok and "Maximal" in message, message
    # Fehler laesst den bestehenden Plan unveraendert.
    assert plan.summary()["total"] == 3
    assert plan.summary()["done"] == 1

    ok, message = plan.apply("quatsch")
    assert not ok and "Unbekannte Plan-Aktion" in message, message
