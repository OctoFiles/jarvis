"""Volle Rechte (besonders Handy/Web) und wirksame Rechte-Einstellungen.

Prueft:
* Standard: Handy/Web hat Stufe 3 und darf ohne Rueckfrage alles.
* remote_web_max_tier wirkt (1 = nur lesen, 2 = aendern, 3 = alles).
* 'Vor Aktionen nachfragen' an/aus wirkt und eine Bestaetigung gibt auch
  ueber der Hoechststufe frei.
* Unbekannte Quellen bleiben auf Lesen begrenzt.
* set_setting kann die Rechte-Stufen aendern; Settings.normalize begrenzt 1..3.
* Das Einstellungs-UI sendet die Stufe als Zahl und hat die Optionen 1..3.

Lauf als eigenstaendiges Skript:
  venv-linux/bin/python tests/test_full_permissions.py
"""
import os
import sys
import tempfile

os.environ["JARVIS_ROOT"] = tempfile.mkdtemp(prefix="jarvis_fullperm_")
sys.path.insert(0, ".")

from jarvis.config.settings import Settings
from jarvis.tools.registry import (
    Tool,
    ToolRegistry,
    TIER_READ,
    TIER_MODIFY,
    TIER_DESTRUCTIVE,
    NO_CONFIRM_TOOLS,
)


def _probe(name, tier):
    return Tool(name=name, description="d", parameters={}, required=[],
                func=lambda: (True, "ok"), tier=tier)


T1 = _probe("__perm_t1__", TIER_READ)
T2 = _probe("__perm_t2__", TIER_MODIFY)
T3 = _probe("__perm_t3__", TIER_DESTRUCTIVE)


def _registry(settings):
    reg = ToolRegistry(settings)
    for probe in (T1, T2, T3):
        reg._add(probe)
    return reg


# ---------------------------------------------------------------------------
# 1) Standard: volle Rechte fuer Handy/Web & Co., keine Rueckfrage
# ---------------------------------------------------------------------------
defaults = Settings()
assert defaults.remote_web_max_tier == 3
assert defaults.remote_telegram_max_tier == 3
assert defaults.remote_satellite_max_tier == 3
assert defaults.require_confirmation is False

reg = _registry(defaults)
for source in ("web", "telegram", "satellite", "gui", "call"):
    for probe in (T1, T2, T3):
        ok, msg = reg.execute(probe.name, {}, source=source)
        assert ok, (source, probe.name, msg)
        assert reg.requires_confirmation(probe.name, {}, source) is False

# Direkteingabe/-steuerung fragt auch bei eingeschalteter Rueckfrage nie.
gate_on = Settings()
gate_on.require_confirmation = True
reg_on = _registry(gate_on)
for tool_name in NO_CONFIRM_TOOLS:
    assert reg_on.requires_confirmation(tool_name, {}, "web") is False

# ---------------------------------------------------------------------------
# 2) remote_web_max_tier wirkt (1 = nur lesen, 2 = aendern, 3 = alles)
# ---------------------------------------------------------------------------
cap1 = Settings()
cap1.require_confirmation = False
cap1.remote_web_max_tier = 1
reg1 = _registry(cap1)
ok, msg = reg1.execute(T1.name, {}, source="web")
assert ok, msg
for probe in (T2, T3):
    ok, msg = reg1.execute(probe.name, {}, source="web")
    assert not ok and "gesperrt" in msg, (probe.name, ok, msg)
# Auch direkte Steuerungstools (z.B. open_url) sind bei 'nur lesen' gesperrt.
for tool_name in ("open_url", "open_app", "browser_control"):
    assert not reg1.execute(tool_name, {"url": "https://example.com"},
                            source="web")[0]
# GUI bleibt uneingeschraenkt, andere Remote-Quellen bleiben auf ihrem Wert.
ok, msg = reg1.execute(T3.name, {}, source="gui")
assert ok, msg

cap2 = Settings()
cap2.require_confirmation = False
cap2.remote_web_max_tier = 2
reg2 = _registry(cap2)
ok, msg = reg2.execute(T2.name, {}, source="web")
assert ok, msg
ok, msg = reg2.execute(T3.name, {}, source="web")
assert not ok, (ok, msg)

cap3 = Settings()
cap3.require_confirmation = False
cap3.remote_web_max_tier = 3
reg3 = _registry(cap3)
ok, msg = reg3.execute(T3.name, {}, source="web")
assert ok, msg

# ---------------------------------------------------------------------------
# 3) 'Vor Aktionen nachfragen' an/aus; Bestaetigung hebt Stufe nie auf
# ---------------------------------------------------------------------------
# Aus: keine Rueckfrage, alles bis zur Stufe 3 erlaubt.
assert reg3.requires_confirmation(T2.name, {}, "web") is False
assert reg3.requires_confirmation(T3.name, {}, "web") is False

# An: Stufe 2/3 ueber Web braucht Rueckfrage, lokal Stufe 3 ebenso.
assert reg_on.requires_confirmation(T2.name, {}, "web") is True
assert reg_on.requires_confirmation(T3.name, {}, "web") is True
assert reg_on.requires_confirmation(T2.name, {}, "gui") is False
assert reg_on.requires_confirmation(T3.name, {}, "gui") is True

ok, msg = reg_on.execute(T2.name, {}, source="web")
assert not ok and "Bestaetigung" in msg, (ok, msg)
ok, msg = reg_on.execute(T2.name, {}, source="web", confirm_approved=True)
assert ok, msg
ok, msg = reg_on.execute(T3.name, {}, source="web", confirm_approved=True)
assert ok, msg

# Stufe 1 + Schalter an: gesperrt, auch mit Bestaetigung.
cap1_on = Settings()
cap1_on.require_confirmation = True
cap1_on.remote_web_max_tier = 1
reg_cap1_on = _registry(cap1_on)
ok, msg = reg_cap1_on.execute(T2.name, {}, source="web")
assert not ok and "gesperrt" in msg, (ok, msg)
ok, msg = reg_cap1_on.execute(T2.name, {}, source="web", confirm_approved=True)
assert not ok and "gesperrt" in msg, (ok, msg)

# Stufe 1 + Schalter aus: Stufe bleibt wirksam (nur lesen).
ok, msg = reg1.execute(T2.name, {}, source="web")
assert not ok and "gesperrt" in msg, (ok, msg)

# ---------------------------------------------------------------------------
# 4) Unbekannte Quellen bleiben nur lesend
# ---------------------------------------------------------------------------
ok, msg = reg3.execute(T1.name, {}, source="")
assert ok, msg
for probe in (T2, T3):
    ok, msg = reg3.execute(probe.name, {}, source="fremd")
    assert not ok and "zuordenbar" in msg, (probe.name, ok, msg)

# ---------------------------------------------------------------------------
# 5) Normalisierung + set_setting fuer die Rechte-Stufen
# ---------------------------------------------------------------------------
dirty = Settings(permission_max_tier="0", remote_web_max_tier="9",
                 remote_telegram_max_tier="0",
                 remote_satellite_max_tier="quatsch")
dirty.normalize()
assert dirty.permission_max_tier == 1
assert dirty.remote_web_max_tier == 3
assert dirty.remote_telegram_max_tier == 1
assert dirty.remote_satellite_max_tier == 3

from jarvis.tools import settings_tools

s = Settings()
for key in ("remote_web_max_tier", "remote_telegram_max_tier",
            "remote_satellite_max_tier"):
    ok, msg = settings_tools.set_setting(s, key, "1")
    assert ok, (key, msg)
    assert getattr(s, key) == 1
    ok, msg = settings_tools.set_setting(s, key, "3")
    assert ok, (key, msg)
    assert getattr(s, key) == 3
ok, msg = settings_tools.set_setting(s, "remote_web_max_tier", "9")
assert ok and s.remote_web_max_tier == 3  # auf 1..3 begrenzt

# ---------------------------------------------------------------------------
# 6) Einstellungs-UI: Auswahl 1..3 vorhanden, Stufe wird als Zahl gesendet
# ---------------------------------------------------------------------------
ui_path = os.path.join("jarvis", "bridge", "static", "desktop-controls.js")
with open(ui_path, "r", encoding="utf-8") as fh:
    ui = fh.read()
assert 'data-key="permission_max_tier"' in ui
assert 'data-key="remote_web_max_tier"' in ui
for value in ('value="1"', 'value="2"', 'value="3"'):
    assert value in ui, value
assert 'key.endsWith("_tier")' in ui and "Number(field.value)" in ui

print("ALL FULL-PERMISSION TESTS OK - globale Jarvis-Rechte (1/2/3) und "
      "remote_*_max_tier als harte Grenzen, Bestaetigung hebt sie nicht auf, "
      "set_setting + UI settings wired")
