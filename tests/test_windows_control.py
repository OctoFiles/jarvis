"""Job 2: Prozessverwaltung und UI-Automation (ohne echte Systemaktionen).

Alle Prozess-/UI-Objekte sind Fakes. Es wird kein Prozess beendet und kein
echtes Fenster angeklickt. Zusaetzlich werden Registrierung, Tiers und
Bestaetigungspflicht der neuen Werkzeuge geprueft.
"""
import os
import sys
from contextlib import nullcontext
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

from jarvis.config.settings import Settings  # noqa: E402
from jarvis.tools import app_control, process_tools, ui_automation  # noqa: E402
from jarvis.tools.registry import (  # noqa: E402
    TIER_DESTRUCTIVE,
    TIER_MODIFY,
    TIER_READ,
    ToolRegistry,
)


# ---------------------------------------------------------------------------
# Fakes: Prozesse
# ---------------------------------------------------------------------------
class FakeMemory:
    def __init__(self, rss: int) -> None:
        self.rss = rss


class FakeProcess:
    def __init__(self, pid, name, cpu=0.0, ram_mb=0.0, status="running",
                 username="tester", running=True):
        self.pid = pid
        self.info = {
            "pid": pid,
            "name": name,
            "username": username,
            "status": status,
            "memory_info": FakeMemory(int(ram_mb * 1024 * 1024)),
            "cpu_percent": cpu,
        }
        self._running = running
        self.terminated = 0
        self.killed = 0

    def name(self):
        return self.info["name"]

    def username(self):
        return self.info["username"]

    def status(self):
        return self.info["status"]

    def memory_info(self):
        return self.info["memory_info"]

    def cpu_percent(self, interval=None):
        return self.info["cpu_percent"]

    def is_running(self):
        return self._running

    def terminate(self):
        self.terminated += 1
        self._running = False

    def kill(self):
        self.killed += 1

    def wait(self, timeout=None):
        self._running = False
        return 0


def _restore(module, name, old):
    setattr(module, name, old)


old_iter = process_tools._iter_processes
old_get = process_tools._get_process
old_pids = process_tools._protected_pids
old_wait = process_tools._wait_stopped

chrome_a = FakeProcess(4321, "chrome.exe", cpu=12.5, ram_mb=300)
chrome_b = FakeProcess(4322, "chrome.exe", cpu=2.0, ram_mb=120)
svchost = FakeProcess(888, "svchost.exe", cpu=1.0, ram_mb=50)
notepad = FakeProcess(999, "notepad.exe", cpu=0.0, ram_mb=20)
all_fakes = [chrome_a, chrome_b, svchost, notepad]
process_tools._iter_processes = lambda: list(all_fakes)

try:
    # --- Auflistung: PID, Name, CPU, RAM, kritische Markierung -------------
    ok, text = process_tools.list_processes(limit=10)
    assert ok, text
    assert "4321" in text and "chrome.exe" in text, text
    assert "12.5" in text and "300.0" in text, text
    assert "svchost.exe" in text and "JA" in text, text
    assert "gesamt" in text and "kritisch" in text, text

    ok, text = process_tools.list_processes(query="chrome")
    assert ok and "4321" in text and "4322" in text, text
    assert "svchost" not in text, text

    # --- Suche: mehrere gleichnamige Prozesse bleiben sichtbar -------------
    ok, text = process_tools.find_processes("chrome")
    assert ok and "2 Treffer" in text, text
    assert "4321" in text and "4322" in text, text
    assert "Mehrere gleichnamige" in text, text

    ok, text = process_tools.find_processes("gibt-es-nicht")
    assert ok and "Kein laufender Prozess" in text, text

    # --- Schutz: kritisch, Jarvis/Eltern, falsche PID, PID <= 4 ------------
    process_tools._get_process = lambda pid: svchost
    process_tools._protected_pids = lambda: set()
    ok, text = process_tools.kill_process(888, "svchost.exe")
    assert not ok and "kritischer" in text.lower(), text
    assert svchost.terminated == 0 and svchost.killed == 0, "kritischer Prozess wurde angefasst"

    process_tools._get_process = lambda pid: notepad
    process_tools._protected_pids = lambda: {999}
    ok, text = process_tools.kill_process(999, "notepad.exe")
    assert not ok and "geschuetzt" in text, text
    assert notepad.terminated == 0, "Jarvis/Elternprozess wurde beendet"

    process_tools._get_process = lambda pid: chrome_a
    process_tools._protected_pids = lambda: set()
    ok, text = process_tools.kill_process(4321, "notepad.exe")
    assert not ok and "gehoert zu 'chrome.exe'" in text, text
    assert chrome_a.terminated == 0, "falsche PID wurde beendet"

    ok, text = process_tools.kill_process(4, "System")
    assert not ok and "Systemprozess" in text, text

    # Bestaetigung liest den ECHTEN Namen zur PID und warnt bei Abweichung.
    process_tools._get_process = lambda pid: chrome_a
    confirm = process_tools.kill_process_confirmation(
        {"pid": 4321, "expected_name": "chrome.exe"})
    assert "chrome.exe" in confirm and "4321" in confirm, confirm
    confirm = process_tools.kill_process_confirmation(
        {"pid": 4321, "expected_name": "notepad.exe"})
    assert "ACHTUNG" in confirm and "nichts beendet" in confirm, confirm
    process_tools._get_process = lambda pid: svchost
    confirm = process_tools.kill_process_confirmation(
        {"pid": 888, "expected_name": "svchost.exe"})
    assert "kritischer" in confirm and "nichts beendet" in confirm, confirm

    # --- Kontrolliertes Beenden: terminate, kein Force-Kill -----------------
    process_tools._get_process = lambda pid: chrome_a
    process_tools._wait_stopped = lambda proc, timeout=3.0: True
    ok, text = process_tools.kill_process(4321, "Chrome.exe")
    assert ok and "wurde beendet" in text, text
    assert chrome_a.terminated == 1 and chrome_a.killed == 0, "Force-Kill oder kein terminate"

    # Timeout: ehrlich melden, NICHT killen
    noch_da = FakeProcess(5555, "hang.exe")
    process_tools._get_process = lambda pid: noch_da
    process_tools._wait_stopped = lambda proc, timeout=3.0: False
    ok, text = process_tools.kill_process(5555, "hang.exe")
    assert not ok and "Kein Force-Kill" in text, text
    assert noch_da.terminated == 1 and noch_da.killed == 0, "Force-Kill wurde versucht"

    # --- close_app: Mehrdeutigkeit wird nicht blind aufgeloest --------------
    old_match = app_control._match_processes
    chrome_a.terminated = 0
    chrome_b.terminated = 0
    app_control._match_processes = lambda name: ([chrome_a, chrome_b], "chrome")
    try:
        ok, text = app_control.close_app("chrome")
        assert not ok and "Mehrere Prozesse" in text, text
        assert "PID 4321" in text and "PID 4322" in text, text
        assert chrome_a.terminated == 0 and chrome_b.terminated == 0, "close_app hat blind beendet"
        confirm = app_control.close_app_confirmation({"name": "chrome"})
        assert "PID 4321" in confirm and "PID 4322" in confirm, confirm
        assert "nichts beendet" in confirm, confirm
    finally:
        app_control._match_processes = old_match
finally:
    process_tools._iter_processes = old_iter
    process_tools._get_process = old_get
    process_tools._protected_pids = old_pids
    process_tools._wait_stopped = old_wait


# ---------------------------------------------------------------------------
# Fakes: UI Automation
# ---------------------------------------------------------------------------
class FakeRect:
    def __init__(self, left=0, top=0, right=100, bottom=30):
        self.left, self.top, self.right, self.bottom = left, top, right, bottom


class FakeValuePattern:
    def __init__(self, element):
        self.element = element

    @property
    def Value(self):
        return self.element.value

    def SetValue(self, value):
        self.element.value = str(value)


class FakeInvokePattern:
    def __init__(self, element):
        self.element = element

    def Invoke(self):
        self.element.invoked += 1


class FakeElement:
    def __init__(self, name, ctype, children=None, value=None,
                 enabled=True, offscreen=False, has_invoke=False,
                 has_value=False, has_children=True):
        self.Name = name
        self.ControlTypeName = ctype
        self.AutomationId = f"id-{name}" if name else ""
        self.ClassName = f"class-{ctype}"
        self.IsEnabled = enabled
        self.IsOffscreen = offscreen
        self.BoundingRectangle = FakeRect()
        self.value = value
        self.children = list(children or [])
        self.has_invoke = has_invoke
        self.has_value = has_value
        self.has_children = has_children
        self.invoked = 0
        self.clicked = 0
        self.focused = 0

    def GetChildren(self):
        return list(self.children) if self.has_children else []

    def GetInvokePattern(self):
        return FakeInvokePattern(self) if self.has_invoke else None

    def GetTogglePattern(self):
        return None

    def GetSelectionItemPattern(self):
        return None

    def GetValuePattern(self):
        return FakeValuePattern(self) if self.has_value else None

    def GetTopLevelControl(self):
        return self

    def SetFocus(self):
        self.focused += 1

    def SendKeys(self, text, interval=0.01):
        self.value = str(text)

    def Click(self):
        self.clicked += 1


class FakeAuto:
    def __init__(self, foreground, root):
        self.foreground = foreground
        self.root = root

    def GetForegroundControl(self):
        return self.foreground

    def GetRootControl(self):
        return self.root


def make_ui(save_count=1, field_count=1, save_enabled=True):
    windows = []
    for w in range(2):
        saves = [
            FakeElement("Speichern", "ButtonControl", has_invoke=True,
                        enabled=save_enabled)
            for _ in range(save_count)
        ]
        fields = [
            FakeElement("Suchfeld", "EditControl", value="", has_value=True)
            for _ in range(field_count)
        ]
        menu = FakeElement("Datei", "MenuItemControl", has_invoke=True)
        window = FakeElement(
            "Testfenster" if w == 0 else "Anderes Testfenster",
            "WindowControl",
            children=saves + fields + [menu],
        )
        windows.append(window)
    root = FakeElement("Desktop", "PaneControl", children=windows)
    return FakeAuto(windows[0], root), windows


old_context = ui_automation._uia_context
try:
    auto, windows = make_ui(save_count=1)
    ui_automation._uia_context = lambda: nullcontext(auto)

    # --- Element-Erkennung / Liste -----------------------------------------
    ok, text = ui_automation.list_ui_elements()
    assert ok and "Testfenster" in text, text
    assert "Speichern" in text and "Suchfeld" in text and "Datei" in text, text
    assert "ButtonControl" in text and "EditControl" in text, text

    ok, text = ui_automation.find_ui_element("Speichern")
    assert ok and "1 Treffer" in text and "ButtonControl" in text, text

    # --- Mehrdeutigkeit: kein blinder Klick --------------------------------
    auto, windows = make_ui(save_count=2)
    ui_automation._uia_context = lambda: nullcontext(auto)
    ok, text = ui_automation.find_ui_element("Speichern")
    assert ok and "2 Treffer" in text and "Mehrdeutig" in text, text

    ok, text = ui_automation.click_ui_element("Speichern")
    assert not ok and "nicht eindeutig" in text, text
    assert all(b.invoked == 0 for b in windows[0].children[:2]), "mehrdeutig wurde blind geklickt"

    ok, text = ui_automation.click_ui_element("Speichern", index=1)
    assert ok and "InvokePattern" in text, text
    assert windows[0].children[0].invoked == 0 and windows[0].children[1].invoked == 1, text

    # --- Namenlose Qt-Controls: Suche/Aktion ueber AutomationId -------------
    auto, windows = make_ui(save_count=1)
    send = FakeElement("", "ButtonControl", has_invoke=True)
    send.AutomationId = "QApplication.MainWindow.inputShell.sendButton"
    windows[0].children.append(send)
    ui_automation._uia_context = lambda: nullcontext(auto)
    ok, text = ui_automation.find_ui_element(automation_id="sendButton")
    assert ok and "1 Treffer" in text and "sendButton" in text, text
    ok, text = ui_automation.click_ui_element(automation_id="sendButton")
    assert ok and "InvokePattern" in text and send.invoked == 1, text
    ok, text = ui_automation.get_ui_state(automation_id="sendButton")
    assert ok and "1 Treffer" in text and "sendButton" in text, text

    # --- Kontrollierter Klick + Verifikation --------------------------------
    auto, windows = make_ui(save_count=1)
    ui_automation._uia_context = lambda: nullcontext(auto)
    ok, text = ui_automation.click_ui_element("Speichern")
    assert ok and "Verifikation" in text, text
    assert windows[0].children[0].invoked == 1, text

    # --- Deaktiviertes Element wird nicht geklickt --------------------------
    auto, windows = make_ui(save_count=1, save_enabled=False)
    ui_automation._uia_context = lambda: nullcontext(auto)
    ok, text = ui_automation.click_ui_element("Speichern")
    assert not ok and "deaktiviert" in text, text
    assert windows[0].children[0].invoked == 0, "deaktiviertes Element wurde geklickt"

    # --- Texteingabe mit ValuePattern + Verifikation -----------------------
    auto, windows = make_ui(field_count=1)
    ui_automation._uia_context = lambda: nullcontext(auto)
    ok, text = ui_automation.set_ui_text("Suchfeld", "Hallo")
    assert ok and "verifiziert" in text, text
    assert windows[0].children[1].value == "Hallo", windows[0].children[1].value

    ok, text = ui_automation.set_ui_text("Suchfeld", " Welt", append=True)
    assert ok and windows[0].children[1].value == "Hallo Welt", text

    # --- Mehrdeutiges Textfeld: ohne index nichts schreiben -----------------
    auto, windows = make_ui(field_count=2)
    ui_automation._uia_context = lambda: nullcontext(auto)
    ok, text = ui_automation.set_ui_text("Suchfeld", "X")
    assert not ok and "nicht eindeutig" in text, text
    assert all(f.value == "" for f in windows[0].children[1:3]), text

    # --- Edit ohne ValuePattern: SendKeys, ehrliche Verifikation ------------
    auto, windows = make_ui(field_count=1)
    field = windows[0].children[1]
    field.has_value = False
    ui_automation._uia_context = lambda: nullcontext(auto)
    ok, text = ui_automation.set_ui_text("Suchfeld", "Tipp")
    assert ok and "nicht per ValuePattern verifizierbar" in text, text
    assert field.value == "Tipp" and field.focused == 1, text

    # --- Nicht passendes Control wird nicht beschrieben ---------------------
    ok, text = ui_automation.set_ui_text("Speichern", "X")
    assert not ok and "Kein passendes Eingabefeld" in text, text

    # --- Fehlendes Fenster/Element -----------------------------------------
    ok, text = ui_automation.find_ui_element("GibtEsNicht")
    assert ok and "Kein UI-Element" in text and "nichts angeklickt" in text, text

    ok, text = ui_automation.get_ui_state(name="Speichern")
    assert ok and "Testfenster" in text and "1 Treffer" in text, text
finally:
    ui_automation._uia_context = old_context


# ---------------------------------------------------------------------------
# Registry: Werkzeuge, Tiers, Bestaetigung, Audit-Anbindung
# ---------------------------------------------------------------------------
registry = ToolRegistry(Settings())
for name in ("list_processes", "find_processes", "kill_process",
             "get_ui_state", "list_ui_elements", "find_ui_element",
             "click_ui_element", "set_ui_text"):
    assert registry.get(name) is not None, f"{name} fehlt in der Registry"

assert registry.tier_of("list_processes") == TIER_READ
assert registry.tier_of("find_processes") == TIER_READ
assert registry.tier_of("get_ui_state") == TIER_READ
assert registry.tier_of("list_ui_elements") == TIER_READ
assert registry.tier_of("find_ui_element") == TIER_READ
assert registry.tier_of("click_ui_element") == TIER_MODIFY
assert registry.tier_of("set_ui_text") == TIER_MODIFY
assert registry.tier_of("kill_process") == TIER_DESTRUCTIVE

kill_tool = registry.get("kill_process")
assert kill_tool.is_risky({}) is True
assert kill_tool.confirmation_text({"pid": 4321, "expected_name": "chrome.exe"}).find("4321") >= 0
assert registry.requires_confirmation(
    "kill_process", {"pid": 4321, "expected_name": "chrome.exe"}, "gui") is True
assert registry.requires_confirmation(
    "click_ui_element", {"name": "Speichern"}, "gui") is False
assert registry.requires_confirmation(
    "click_ui_element", {"name": "Löschen"}, "gui") is True
assert registry.requires_confirmation(
    "click_ui_element", {"automation_id": "deleteButton"}, "gui") is True
assert "deleteButton" in registry.get("click_ui_element").confirmation_text(
    {"automation_id": "deleteButton"})
assert registry.requires_confirmation(
    "set_ui_text", {"name": "Suchfeld", "text": "Hallo"}, "gui") is False

# Remote bleibt strikt: UI/Tier 2 wird ohne Bestaetigung verweigert.
assert registry.requires_confirmation(
    "click_ui_element", {"name": "Speichern"}, "web") is True

print("ALL WINDOWS CONTROL TESTS OK - Prozessliste/-suche, kritische PIDs, "
      "Bestätigung, Mehrdeutigkeit, UIA-Patterns, ValuePattern/Verifikation, Registry-Tiers")
