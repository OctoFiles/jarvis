"""Job 4.1/4.2/4.3 - Rechte-Stufen, Quellen-Politik und Audit-Log der
Werkzeugregistrierung.

Lauf als eigenstaendiges Skript (Projekt-Konvention, siehe tests/test_core.py):
  python tests/test_permissions.py
"""
import json
import os
import sys
import tempfile

# Audit-Log isolieren: Jeder Test-Prozess schreibt in eine Sandbox-Root.
os.environ["JARVIS_ROOT"] = tempfile.mkdtemp(prefix="jarvis_audit_")
sys.path.insert(0, ".")

from jarvis.config.settings import Settings, data_dir
from jarvis.tools import registry as registry_module
from jarvis.tools.registry import (
    Tool,
    ToolRegistry,
    TOOL_TIERS,
    TIER_READ,
    TIER_MODIFY,
    TIER_DESTRUCTIVE,
    AUDIT_LOG_FILENAME,
    write_action_audit,
)

TIER_NAMES = {TIER_READ: "lesen", TIER_MODIFY: "veraendernd",
              TIER_DESTRUCTIVE: "zerstoerend"}

# ---------------------------------------------------------------------------
# 1) Klassifikator-Tabelle: nur gueltige Stufen, keine Slot-Duplikate
# ---------------------------------------------------------------------------
assert set(TOOL_TIERS.values()) <= {TIER_READ, TIER_MODIFY, TIER_DESTRUCTIVE}, \
    "TOOL_TIERS enthaelt unbekannte Stufen"
assert all(isinstance(n, str) and n for n in TOOL_TIERS), "Leerer Tabellenschluessel"

# ---------------------------------------------------------------------------
# 2) Registry bauen (ohne Seiteneffekte, offscreen-kompatibel)
# ---------------------------------------------------------------------------
registry = ToolRegistry(Settings())
assert len(registry._tools) >= 90, f"Nur {len(registry._tools)} Werkzeuge registriert"

# Jedes Werkzeug bekommt eine gueltige Stufe - kein Tier bleibt 0.
for name, tool in registry._tools.items():
    assert tool.tier in (TIER_READ, TIER_MODIFY, TIER_DESTRUCTIVE), \
        f"{name}: ungueltige Stufe {tool.tier}"

# Die exportierten Konstanten sind identisch mit den Datenklassenwerten.
assert TIER_READ == 1 and TIER_MODIFY == 2 and TIER_DESTRUCTIVE == 3

# tier_of(): Registry-API und Fallback fuer unbekannte Namen.
assert registry.tier_of("read_file") == TIER_READ
assert registry.tier_of("power_action") == TIER_DESTRUCTIVE
assert registry.tier_of("gibt_es_nicht") == TIER_MODIFY

# ---------------------------------------------------------------------------
# 3) Bestaetigte Zuordnung nach Auftraggeber-Matrix (31.10.2026)
# ---------------------------------------------------------------------------
for name in ("delete_file", "empty_recycle_bin", "power_action", "set_radio",
             "set_focus_mode", "close_all_apps", "set_setting",
             "forget_memory", "kill_process"):
    assert registry.tier_of(name) == TIER_DESTRUCTIVE, f"{name} != Stufe 3"

READ_ONLY = ("read_file", "search_files", "list_files", "system_info",
             "get_clock", "weather", "wiki_summary", "research", "web_search",
             "list_windows", "list_audio_apps", "read_screen", "screenshot",
             "look_at_screen", "get_latest_item", "cancel_shutdown",
             "calculate", "battery_status", "get_system_volume",
             "list_processes", "find_processes", "get_ui_state",
             "list_ui_elements", "find_ui_element")
for name in READ_ONLY:
    assert registry.tier_of(name) == TIER_READ, f"{name} != Stufe 1"

MODIFY = ("open_app", "open_url", "start_program", "play_music",
          "set_brightness", "set_system_volume", "set_app_volume",
          "write_file", "append_file", "create_folder", "move_file",
          "window_control", "close_window", "apply_preset", "copy_text",
          "take_note", "discord_voice", "click_ui_element", "set_ui_text")
for name in MODIFY:
    assert registry.tier_of(name) == TIER_MODIFY, f"{name} != Stufe 2"

# ---------------------------------------------------------------------------
# 4) Konsistenz Bestandsverhalten: Bestaetigungspflichtige Kernwerkzeuge
#    muessen weiter risky bleiben (kein Verhaltensthroughput-Aenderung).
# ---------------------------------------------------------------------------
RISKY_STILL = ("delete_file", "power_action", "empty_recycle_bin",
               "set_radio", "set_focus_mode", "kill_process")
for name in RISKY_STILL:
    tool = registry._tools[name]
    assert tool.is_risky({}), f"{name} hat risky verloren"
    assert tool.tier == TIER_DESTRUCTIVE, \
        f"{name}: risky aber nicht Stufe 3"

# risk_check-Werkzeuge bleiben unberuehrt (Bestaetigung z.B. bei Skriptpfad).
open_app = registry._tools["open_app"]
assert open_app.tier == TIER_MODIFY
assert open_app.is_risky({"name": "skript.bat"}) \
    and not open_app.is_risky({"name": "Chrome"})
close_window = registry._tools["close_window"]
assert close_window.tier == TIER_MODIFY

# ---------------------------------------------------------------------------
# 5) Auto-Herleitung fuer unbekannte/ausgestiegene Werkzeuge (Konservativ-
#    regel): ohne Eintrag -> risky ? 3 : 2 - niemals Stufe 1.
# ---------------------------------------------------------------------------

probe = Tool(name="__probe_risky__", description="d", parameters={},
             required=[], func=lambda **kw: (True, ""), risky=True)
reg2 = ToolRegistry(Settings())
reg2._add(probe)
assert probe.tier == TIER_DESTRUCTIVE, probe.tier
probe2 = Tool(name="__probe_safe__", description="d", parameters={},
              required=[], func=lambda **kw: (True, ""), risky=False)
reg2._add(probe2)
assert probe2.tier == TIER_MODIFY, probe2.tier

# ---------------------------------------------------------------------------
# 6) QUELLEN-ENFORCEMENT (Job 4.2, Freigabe 31.10.2026)
#
#    Probe-Werkzeuge ohne Seiteneffekte, damit das Enforcement isoliert
#    ohne echte Systemwirkung getestet werden kann.
# ---------------------------------------------------------------------------
T1 = Tool(name="__probe_t1__", description="d", parameters={},
          required=[], func=lambda: (True, "ok"), tier=TIER_READ)
T2 = Tool(name="__probe_t2__", description="d", parameters={},
          required=[], func=lambda: (True, "ok"), tier=TIER_MODIFY)
T3 = Tool(name="__probe_t3__", description="d", parameters={},
          required=[], func=lambda: (True, "ok"), tier=TIER_DESTRUCTIVE)

# Standard (Nutzerwunsch 19.12.2026): keine Rueckfrage, volle Rechte fuer
# alle bekannten Quellen inklusive Handy/Web.
assert Settings().require_confirmation is False
assert Settings().remote_web_max_tier == 3
assert Settings().remote_telegram_max_tier == 3
assert Settings().remote_satellite_max_tier == 3
regp_default = ToolRegistry(Settings())
for p in (T1, T2, T3):
    regp_default._add(p)
for quelle in ("gui", "call", "web", "telegram", "satellite"):
    for probe in (T1, T2, T3):
        ok, msg = regp_default.execute(probe.name, {}, source=quelle)
        assert ok, (quelle, probe.name, msg)

# Fuer die Bestaetigungspruefung den Schalter ausdruecklich einschalten.
_confirm_on = Settings()
_confirm_on.require_confirmation = True
regp = ToolRegistry(_confirm_on)
for p in (T1, T2, T3):
    regp._add(p)

# -- Unbekannte Quellen: nur lesen -------------------------------------------------
ok, msg = regp.execute("__probe_t1__", {}, source="")            # leere Quelle
assert ok, msg
ok, msg = regp.execute("__probe_t2__", {}, source="hacker-app")   # unbekannt
assert not ok and "zuordenbar" in msg, (ok, msg)
ok, msg = regp.execute("__probe_t3__", {}, source="hacker-app")
assert not ok, msg

# -- GUI: Tier 2 frei (Bestandsverhalten), Tier 3 nur mit Freigabe --------
ok, msg = regp.execute("__probe_t2__", {}, source="gui")
assert ok, msg
ok, msg = regp.execute("__probe_t3__", {}, source="gui")
assert not ok and "Stufe 3" in msg, (ok, msg)
ok, msg = regp.execute("__probe_t3__", {}, source="gui", confirm_approved=True)
assert ok, msg

# -- Web/Telegram/Satellit: volle Rechte (Nutzerwunsch 19.12.2026) -------
# Alle bekannten Quellen duerfen alle Stufen. Stufe 2/3 fragen bei aktivem
# 'Vor Aktionen nachfragen' noch nach; direkte Steuerungstools nie.
for quelle in ("web", "telegram", "satellite"):
    ok, msg = regp.execute("__probe_t1__", {}, source=quelle)
    assert ok, (quelle, msg)
    ok, msg = regp.execute("__probe_t2__", {}, source=quelle)
    assert not ok and "Bestaetigung" in msg, (quelle, msg)
    ok, msg = regp.execute("__probe_t2__", {}, source=quelle,
                           confirm_approved=True)
    assert ok, (quelle, msg)
    ok, msg = regp.execute("__probe_t3__", {}, source=quelle,
                           confirm_approved=True)
    assert ok, (quelle, msg)

# -- remote_-Hoechststufe wirkt als harte Grenze (Bestaetigung hebt sie nicht auf) --
s2 = Settings()
s2.require_confirmation = True
s2.remote_web_max_tier = 1
regw = ToolRegistry(s2)
for p in (T1, T2, T3):
    regw._add(p)
ok, msg = regw.execute("__probe_t2__", {}, source="web")
assert not ok and "gesperrt" in msg, (ok, msg)
ok, msg = regw.execute("__probe_t2__", {}, source="web", confirm_approved=True)
assert not ok and "gesperrt" in msg, (ok, msg)
ok, msg = regw.execute("__probe_t2__", {}, source="satellite", confirm_approved=True)
assert ok, (ok, msg)
ok, msg = regw.execute("__probe_t3__", {}, source="web", confirm_approved=True)
assert not ok and "gesperrt" in msg, (ok, msg)

s3b = Settings()
s3b.require_confirmation = False
s3b.remote_web_max_tier = 3
reg3b = ToolRegistry(s3b)
for p in (T1, T2, T3):
    reg3b._add(p)
ok, msg = reg3b.execute("__probe_t3__", {}, source="web")
assert ok, (ok, msg)
ok, msg = reg3b.execute("__probe_t3__", {}, source="telegram")
assert ok, (ok, msg)

# -- Verschachtelte Aufrufe erben die Quelle (Preset-Umgehung dicht) ------
child = Tool(name="__probe_child2__", description="d", parameters={},
             required=[], func=lambda: (True, "ok"), tier=TIER_MODIFY)

def _runs_child():
    # innerer execute() OHNE source - erbt die Quelle des Aelter-Aufrufs
    return regw.execute("__probe_child2__", {})

parent = Tool(name="__probe_parent__", description="d", parameters={},
              required=[], func=_runs_child, tier=TIER_READ)
regw._add(child)
regw._add(parent)
ok, msg = regw.execute("__probe_parent__", {}, source="gui")
assert ok, msg  # gui: inneres Tier 2 ist ok
ok, msg = regw.execute("__probe_parent__", {}, source="web")
assert not ok, msg  # web: inneres Tier 2 erbt Quelle "web" -> verweigert

# -- requires_confirmation (Agent-Helfer) --------------------------------
_confirm_on_c = Settings()
_confirm_on_c.require_confirmation = True
regc = ToolRegistry(_confirm_on_c)
assert regc.requires_confirmation("set_setting", {"key": "require_confirmation", "value": "false"}, "gui") is True
# Tier 2 ohne risky-Flag: lokal frei (Bestandsverhalten), remote immer fragen
assert regc.requires_confirmation("set_brightness", {"level": 50}, "gui") is False
assert regc.requires_confirmation("set_brightness", {"level": 50}, "web") is True
assert regc.requires_confirmation("close_app", {"name": "Discord"}, "gui") is True   # risky (bestehend)
assert regc.requires_confirmation("kill_process", {"pid": 1, "expected_name": "x.exe"}, "gui") is True
assert regc.requires_confirmation("close_all_apps", {}, "gui") is True              # Tier 3 lokal -> immer
assert regc.requires_confirmation("read_file", {"path": "x.txt"}, "web") is False   # Stufe 1: nie Bestaetigung

# ---------------------------------------------------------------------------
# 7) AUDIT-LOG + VERIFY-HOOK (Job 4.3, Freigabe 02.11.2026)
# ---------------------------------------------------------------------------
AUDIT_PATH = os.path.join(data_dir(), AUDIT_LOG_FILENAME)

_audit_settings = Settings()
_audit_settings.require_confirmation = True
audit_registry = ToolRegistry(_audit_settings)
audit_registry._add(T1)
audit_registry._add(T2)
audit_registry._add(T3)
audit_registry._add(Tool(name="__probe_t4__", description="d", parameters={},
                         required=[], func=lambda: (False, "boom"),
                         tier=TIER_READ))

# Erfolg -> action "ok" im Audit-Log
ok, msg = audit_registry.execute("__probe_t1__", {}, source="gui")
assert ok, msg
with open(AUDIT_PATH, "r", encoding="utf-8") as fh:
    last = json.loads(fh.read().strip().splitlines()[-1])
assert last["action"] == "ok" and last["ok"] is True, last
assert last["source"] == "gui" and last["tool"] == "__probe_t1__", last
assert last["tier"] == TIER_READ, last
assert last["confirm"] is False and isinstance(last["verified"], str), last

# Fehlgeschlagener Aufruf -> action "failed" + Fehlerstatus
ok, msg = audit_registry.execute("__probe_t4__", {}, source="gui")
assert not ok and "boom" in msg, (ok, msg)
with open(AUDIT_PATH, "r", encoding="utf-8") as fh:
    last = json.loads(fh.read().strip().splitlines()[-1])
assert last["action"] == "failed" and last["ok"] is False, last
assert "boom" in (last["error"] or ""), last

# Verweigerung -> action "denied" + Bestaetigungsweg dokumentiert
ok, msg = audit_registry.execute("__probe_t2__", {}, source="web")
assert not ok, (ok, msg)
with open(AUDIT_PATH, "r", encoding="utf-8") as fh:
    last = json.loads(fh.read().strip().splitlines()[-1])
assert last["action"] == "denied" and last["ok"] is False, last
assert "Bestaetigung" in (last["error"] or "") or "deaktiviert" in (last["error"] or ""), last
assert last["confirm"] is False, last

# Bestaetigungs-Ablehnung wird ebenfalls protokolliert (Agent -> Registry)
assert audit_registry.audit(action="denied", source="web", tool="__probe_t2__",
                             args={"name": "Discord"}, ok=False,
                             error="Bestaetigung abgelehnt", confirm=False,
                             tier=TIER_MODIFY) is True
with open(AUDIT_PATH, "r", encoding="utf-8") as fh:
    last = json.loads(fh.read().strip().splitlines()[-1])
assert last["action"] == "denied" and last["error"] == "Bestaetigung abgelehnt", last

# Sensible Daten (Passworts/Tokens) werden im Log redigiert, Pfade begrenzt
ok, msg = audit_registry.execute("__probe_t1__", {"password": "supersecret123",
                                                "token": "abc123",
                                                "path": "C:\\x\\y.txt"},
                               source="gui")
assert ok, msg
with open(AUDIT_PATH, "r", encoding="utf-8") as fh:
    last = json.loads(fh.read().strip().splitlines()[-1])
assert last["action"] == "ok", last
assert last["args"]["password"] == "[REDACTED]", last
assert last["args"]["token"] == "[REDACTED]", last
assert "supersecret123" not in json.dumps(last), last
assert len(str(last["args"]["path"])) <= 304, last  # 300 + "..." Prefix

# Verify-Hook: opt-in mit Bestaetigung -> ok / nicht bestaetigt -> fehlgeschlagen
verify_ok_tool = Tool(name="__probe_verify_ok__", description="d", parameters={},
                      required=[], func=lambda: (True, "alles gut"),
                      verify=True, verify_check=None, tier=TIER_READ)
audit_registry._add(verify_ok_tool)
ok, msg = audit_registry.execute("__probe_verify_ok__", {}, source="gui")
assert ok, msg
with open(AUDIT_PATH, "r", encoding="utf-8") as fh:
    last = json.loads(fh.read().strip().splitlines()[-1])
assert last["action"] == "ok" and last["verified"] == "ok", last

verify_fail_tool = Tool(name="__probe_verify_fail__", description="d", parameters={},
                        required=[], func=lambda: (True, "schein ok"),
                        verify=True, verify_check=lambda text, args: (False, "nicht_erkennbar"),
                        tier=TIER_READ)
audit_registry._add(verify_fail_tool)
ok, msg = audit_registry.execute("__probe_verify_fail__", {}, source="gui")
assert not ok and "nicht als bestaetigt" in msg, (ok, msg)
with open(AUDIT_PATH, "r", encoding="utf-8") as fh:
    last = json.loads(fh.read().strip().splitlines()[-1])
assert last["action"] == "failed" and last["verified"] == "nicht_erkennbar", last

no_verify_tool = Tool(name="__probe_no_verify__", description="d", parameters={},
                      required=[], func=lambda: (True, "ok"), tier=TIER_READ)
audit_registry._add(no_verify_tool)
ok, msg = audit_registry.execute("__probe_no_verify__", {}, source="gui")
assert ok, msg
with open(AUDIT_PATH, "r", encoding="utf-8") as fh:
    last = json.loads(fh.read().strip().splitlines()[-1])
assert last["action"] == "ok" and last["verified"] == "nicht_verifizierbar", last

# Log-Schreibfehler -> kritische Aktion wird verweigert (kein unprotokolliertes Run
# durchsickern lassen)
registry_module.write_action_audit = lambda *a, **k: False
ok, msg = audit_registry.execute("__probe_t1__", {}, source="gui")
assert not ok and "Audit-Log" in msg, (ok, msg)
registry_module.write_action_audit = write_action_audit  # Restore

# Rotation bei ueberschreiter Groesse
registry_module.AUDIT_MAX_BYTES = 1
registry_module.write_action_audit(action="ok", source="gui", tool="x",
                                  args={}, ok=True)
registry_module.write_action_audit(action="ok", source="gui", tool="x",
                                  args={}, ok=True)
assert os.path.isfile(os.path.join(data_dir(), AUDIT_LOG_FILENAME + ".1")), \
    "Audit-Log Rotation (actions.log.1) nicht aktiv"
registry_module.AUDIT_MAX_BYTES = 5 * 1024 * 1024  # Restore

# ---------------------------------------------------------------------------
# 8) JOB 4.4 - Screenshot-/Aktions-Verifikation (opt-in pro Werkzeug)
# ---------------------------------------------------------------------------
real_open = registry._tools["open_app"]
assert real_open.tier == TIER_MODIFY
assert real_open.verify is True, "open_app muss opt-in verifiziert werden (Job 4.4)"
assert real_open.verify_retries == 1
assert callable(real_open.verify_check)
real_type = registry._tools["type_text"]
assert real_type.verify is True, "type_text muss opt-in verifiziert werden (Job 4.4)"
assert real_type.verify_retries == 0

# Verifizierung mit unbestaetigtem Ergebnis -> begrenzte Wiederholung
flaky_n = {"n": 0}
def _flaky():
    flaky_n["n"] += 1
    return True, "ok"
flaky = Tool(name="__probe_flaky__", description="d", parameters={},
            required=[], func=_flaky, verify=True, verify_retries=2,
            verify_check=lambda text, args: (False, "nicht_erkennbar"), tier=TIER_READ)
regf = ToolRegistry(Settings())
regf._add(flaky)
ok, msg = regf.execute("__probe_flaky__", {}, source="gui")
assert not ok and "nicht als bestaetigt" in msg, (ok, msg)
assert flaky_n["n"] == 3, f"Retry nicht begrenzt ausgefuehrt: {flaky_n['n']}"

print("ALL PERMISSION TESTS OK - enforcement: "
      "unknown->deny(T>=2), known sources default full rights (web tier default 3), "
      "remote_*_max_tier enforceable, confirmation toggle works, "
      "direct input/control tools never ask, source inheritance closes preset bypass")
print("ALL AUDIT/VERIFY TESTS OK - actions.log JSONL: started/ok/failed/denied, redaction, verify-hook, rotation")
print("ALL SCREEN-VERIFY TESTS OK - opt-in open_app/type_text, states ok/fehler/nicht_erkennbar/nicht_verifizierbar, bounded retries")

