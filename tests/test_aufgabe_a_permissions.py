"""Aufgabe A: zentrale Rechte-Einstellung 'nur lesen' fuer ALLE Quellen.

Prueft:
* Je Modus (1/2/3) Lese-, Aenderungs- und Zerstoerungsaktion ueber alle Quellen
  (gui, call, web, telegram, satellite) und Gruppen-Tools pro Action.
* Bestaetigung hebt eine gesperrte Stufe NICHT auf.
* Schnellpfad-Timer und Lern-Schleife respektieren die Grenze.
* Prompt/Runtime-Block nennt den echten Modus und die erlaubten Stufen.
* Aenderung wirkt ohne Neustart; Config wird nur im Temp-Root geschrieben.
* Migration alter Configs: remote_*_max_tier=1 wird zur globalen Stufe 1.

Lauf:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python tests/test_aufgabe_a_permissions.py
"""
import json
import os
import sys
import tempfile
import threading
from unittest import mock

ROOT = tempfile.mkdtemp(prefix="jarvis_aufgabe_a_")
os.environ["JARVIS_ROOT"] = ROOT
sys.path.insert(0, ".")

from jarvis.config.settings import Settings, config_path
from jarvis.tools.registry import (
    Tool, ToolRegistry, TOOL_TIERS,
    TIER_READ, TIER_MODIFY, TIER_DESTRUCTIVE,
)
from jarvis.ai.system_prompt import runtime_block

SOURCES = ("gui", "call", "web", "telegram", "satellite")


def probe(name, tier, func=None):
    return Tool(name=name, description="d", parameters={}, required=[],
                func=func or (lambda: (True, "ok")), tier=tier)


T1 = probe("__a_t1__", TIER_READ)
T2 = probe("__a_t2__", TIER_MODIFY)
T3 = probe("__a_t3__", TIER_DESTRUCTIVE)


def registry_for(settings):
    reg = ToolRegistry(settings)
    for p in (T1, T2, T3):
        reg._add(p)
    return reg


# ---------------------------------------------------------------------------
# 1) Config nur im Temp-Root + Migration alter 'nur lesen'-Configs
# ---------------------------------------------------------------------------
assert os.path.abspath(config_path()).startswith(os.path.abspath(ROOT))
os.makedirs(os.path.dirname(config_path()), exist_ok=True)
with open(config_path(), "w", encoding="utf-8") as fh:
    json.dump({
        "require_confirmation": False,
        "remote_web_max_tier": 1,
        "remote_telegram_max_tier": 1,
        "remote_satellite_max_tier": 1,
    }, fh)
loaded = Settings.load()
assert loaded.permission_max_tier == 1, loaded.permission_max_tier
assert loaded.remote_web_max_tier == 1

with open(config_path(), "w", encoding="utf-8") as fh:
    json.dump({"require_confirmation": False, "permission_max_tier": 2,
               "remote_web_max_tier": 3, "remote_telegram_max_tier": 3,
               "remote_satellite_max_tier": 3}, fh)
loaded = Settings.load()
assert loaded.permission_max_tier == 2


# ---------------------------------------------------------------------------
# 2) Je Modus: Lese-, Aenderungs-, Zerstoerungsaktion ueber alle Quellen
# ---------------------------------------------------------------------------
for mode in (1, 2, 3):
    s = Settings()
    s.permission_max_tier = mode
    s.require_confirmation = False
    for key in ("remote_web_max_tier", "remote_telegram_max_tier",
                "remote_satellite_max_tier"):
        setattr(s, key, 3)
    reg = registry_for(s)
    for src in SOURCES:
        for p in (T1, T2, T3):
            ok, msg = reg.execute(p.name, {}, source=src)
            expected = p.tier <= mode
            assert ok is expected, (mode, src, p.name, ok, msg)
            if not expected:
                assert "gesperrt" in msg and "Jarvis-Rechte" in msg, msg
                # Bestaetigung darf die harte Grenze nie aufheben.
                ok2, msg2 = reg.execute(p.name, {}, source=src,
                                        confirm_approved=True)
                assert not ok2, (mode, src, p.name, msg2)
                assert "gesperrt" in msg2, msg2
                assert reg.requires_confirmation(p.name, {}, src) is False
            else:
                # Innerhalb der Grenze: mit Schalter aus keine Rueckfrage.
                assert reg.requires_confirmation(p.name, {}, src) is False


# ---------------------------------------------------------------------------
# 3) Gruppen-Tools pro Action (files: read/write/delete)
# ---------------------------------------------------------------------------
s = Settings()
s.require_confirmation = False
s.permission_max_tier = 1
reg = registry_for(s)
for action, expected_name, expected_tier in (
        ("read", "read_file", TIER_READ),
        ("write", "write_file", TIER_MODIFY),
        ("delete", "delete_file", TIER_DESTRUCTIVE)):
    res = reg._resolve_call("files", {"action": action, "path": "x"})
    assert res.tool is not None and not res.error, (action, res)
    assert res.tool.name == expected_name, (action, res.tool.name)
    assert res.tool.tier == expected_tier, (action, res.tool.tier)
    denial = reg._permission_denial(res.tool, "gui", False, action=res.action)
    if expected_tier == TIER_READ:
        assert denial is None, denial
    else:
        assert denial and "gesperrt" in denial, denial

# Echte Ausfuehrung im Temp-Arbeitsordner: read erlaubt, write/delete gesperrt.
from jarvis.tools.file_tools import resolve_path as _resolve_path
rel = "_aufgabe_a_group_test.txt"
tmp_file = str(_resolve_path(rel))
with open(tmp_file, "w", encoding="utf-8") as fh:
    fh.write("hallo")
ok, msg = reg.execute("files", {"action": "read", "path": rel}, source="gui")
assert ok, msg
for action, args in (("write", {"path": rel, "content": "neu"}),
                     ("delete", {"path": rel})):
    for src in ("gui", "web"):
        ok, msg = reg.execute("files", {"action": action, **args}, source=src)
        assert not ok and "gesperrt" in msg, (action, src, ok, msg)
assert os.path.isfile(tmp_file), "Datei wurde trotz Sperre veraendert"

# Modus 2: write erlaubt, delete gesperrt; Modus 3: delete erlaubt.
s.permission_max_tier = 2
for key in ("remote_web_max_tier", "remote_telegram_max_tier",
            "remote_satellite_max_tier"):
    setattr(s, key, 3)
reg = ToolRegistry(s)
rel2 = "_aufgabe_a_group_test2.txt"
tmp2 = str(_resolve_path(rel2))
with open(tmp2, "w", encoding="utf-8") as fh:
    fh.write("alt")
ok, msg = reg.execute("files", {"action": "write", "path": rel2,
                                "content": "neu"}, source="web")
assert ok, msg
with open(tmp2, encoding="utf-8") as fh:
    assert fh.read() == "neu"
ok, msg = reg.execute("files", {"action": "delete", "path": rel2}, source="web")
assert not ok and "gesperrt" in msg, (ok, msg)
s.permission_max_tier = 3
ok, msg = reg.execute("files", {"action": "delete", "path": rel2}, source="web")
assert ok, msg
assert not os.path.exists(tmp2)
try:
    os.remove(tmp_file)
except OSError:
    pass


# ---------------------------------------------------------------------------
# 4) Ohne Neustart: dieselbe Settings-Instanz wirkt sofort
# ---------------------------------------------------------------------------
s = Settings()
s.require_confirmation = False
reg = registry_for(s)
s.update(permission_max_tier=1)
ok, msg = reg.execute(T2.name, {}, source="gui")
assert not ok and "gesperrt" in msg, (ok, msg)
s.update(permission_max_tier=2)
ok, msg = reg.execute(T2.name, {}, source="gui")
assert ok, msg
ok, msg = reg.execute(T3.name, {}, source="gui")
assert not ok and "gesperrt" in msg, (ok, msg)
s.update(permission_max_tier=3)
ok, msg = reg.execute(T3.name, {}, source="gui")
assert ok, msg


# ---------------------------------------------------------------------------
# 5) Schnellpfad-Timer + Lern-Schleife respektieren die Grenze
# ---------------------------------------------------------------------------
from jarvis.ai.agent import Agent

s = Settings()
s.require_confirmation = False
s.permission_max_tier = 1
reg = ToolRegistry(s)
fake = Agent.__new__(Agent)
fake.registry = reg
fake.settings = s
fake._state_lock = threading.Lock()
fake._current_source = "gui"
fake._busy = False
fake._last_tool_step = None
fake._last_tool_at = 0.0
fake._last_request = ""
msg = Agent._start_timer(fake, 5, "test")
assert "gesperrt" in msg and "Jarvis-Rechte" in msg, msg
with mock.patch("jarvis.memory.learning.record_correction",
                side_effect=AssertionError("Lern-Schleife darf nicht speichern")):
    Agent._note_correction(fake, "Das war falsch, ich meinte etwas anderes.")
s.update(permission_max_tier=2)
called = []
with mock.patch("jarvis.memory.learning.record_correction",
                side_effect=lambda **kw: called.append(kw)):
    Agent._note_correction(fake, "Das war falsch, ich meinte etwas anderes.")
assert called, "Lern-Schleife muss ab Stufe 2 wieder speichern"


# ---------------------------------------------------------------------------
# 6) Prompt/Runtime-Block nennt echten Modus und erlaubte Stufen
# ---------------------------------------------------------------------------
for mode, needle in (
        (1, "nur Stufe 1 (Lesen)"),
        (2, "Stufen 1-2 (Lesen und Aendern)"),
        (3, "Stufen 1-3 (alles)")):
    s = Settings()
    s.permission_max_tier = mode
    s.require_confirmation = True
    for key in ("remote_web_max_tier", "remote_telegram_max_tier",
                "remote_satellite_max_tier"):
        setattr(s, key, 3)
    txt = runtime_block(s, source="gui")
    assert "Jarvis-Rechte" in txt, txt
    assert f"Stufe {mode}" in txt, txt
    assert needle in txt, txt
    assert "Quelle 'gui'" in txt, txt
    assert "behaupte nicht, du haettest alle Rechte" in txt, txt
# Remote-Zusatzgrenze erscheint als wirksame Grenze fuer web.
s = Settings()
s.permission_max_tier = 3
s.remote_web_max_tier = 1
txt = runtime_block(s, source="web")
assert "Quelle 'web'" in txt and "nur Stufe 1 (Lesen)" in txt, txt
txt_call = runtime_block(s, source="call")
assert "Quelle 'call'" in txt_call and "Stufen 1-3 (alles)" in txt_call, txt_call


# ---------------------------------------------------------------------------
# 7) UI/Code verdrahtet: Dialog, Desktop-Felder, Web-UI
# ---------------------------------------------------------------------------
with open("jarvis/gui/settings_dialog.py", encoding="utf-8-sig") as fh:
    dlg = fh.read()
assert "permission_combo" in dlg
assert "permission_max_tier" in dlg
with open("jarvis/gui/main_window.py", encoding="utf-8") as fh:
    mw = fh.read()
assert '"permission_max_tier"' in mw
with open("jarvis/bridge/static/index.html", encoding="utf-8") as fh:
    html = fh.read()
assert 'id="setPermissionTier"' in html
with open("jarvis/bridge/static/app.js", encoding="utf-8") as fh:
    js = fh.read()
assert 'setPermissionTier' in js and "permission_max_tier" in js
with open("jarvis/bridge/static/desktop-controls.js", encoding="utf-8") as fh:
    dc = fh.read()
assert 'data-key="permission_max_tier"' in dc
with open("jarvis/ai/system_prompt.py", encoding="utf-8") as fh:
    sp = fh.read()
assert "ALLE Rechte" not in sp
assert "keine zusaetzliche Sicherheitssperre" not in sp


# ---------------------------------------------------------------------------
# 8) GUI-Schnellpfad Medien (open_media_at): Modus 1 sperrt, Modus 2 erlaubt
# ---------------------------------------------------------------------------
from types import SimpleNamespace
from jarvis.gui.main_window import MainWindow

s_m = Settings()
s_m.require_confirmation = True
s_m.permission_max_tier = 1
fake_mw = SimpleNamespace(registry=registry_for(s_m))
with mock.patch("jarvis.tools.latest_item.open_media_at",
                return_value=(True, "Clip geoeffnet")) as opened:
    ok, msg = MainWindow._open_media_fastpath(fake_mw, "clip", "heute")
    assert not ok, (ok, msg)
    assert "gesperrt" in msg and "Jarvis-Rechte" in msg, msg
    assert not opened.called, "Modus 1 darf open_media_at nicht aufrufen"
s_m.permission_max_tier = 2
with mock.patch("jarvis.tools.latest_item.open_media_at",
                return_value=(True, "Clip geoeffnet")) as opened:
    ok, msg = MainWindow._open_media_fastpath(fake_mw, "clip", "heute")
    assert ok and msg == "Clip geoeffnet", (ok, msg)
    opened.assert_called_once_with("clip", "heute")
with open("jarvis/gui/main_window.py", encoding="utf-8") as fh:
    mw_src = fh.read()
assert "self._open_media_fastpath(kategorie, zeitraum)" in mw_src
assert "self.registry.tier_denial(2, \"gui\")" in mw_src

print("AUFGABE A TESTS OK: alle Modi/Quellen/Gruppen-Actions, Bestaetigung hebt "
      "Grenze nicht auf, Timer/Lern-Schleife/Prompt/UI, Live-Aenderung, "
      "Config nur im Temp-Root.")
