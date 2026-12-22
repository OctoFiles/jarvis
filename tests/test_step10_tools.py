"""Tests fuer Schritt 10: python, fetch_url, read_document, schedule, profile, undo.

Keine echten Netz-, Fenster-, Papierkorb- oder Systemaktionen: Requests, Timer,
Fenster-Helfer und Tool-Funktionen werden gemockt; alle Daten liegen unter
einem temporaeren JARVIS_ROOT. Audit-Schreibzugriffe sind deaktiviert.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, ".")

import pytest


def _workspace_file(name: str):
    from jarvis.config.settings import workspace_dir
    path = os.path.join(workspace_dir(), name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


@pytest.fixture(autouse=True)
def isolated_root(monkeypatch, tmp_path):
    """Jeder Test bekommt ein eigenes temporaeres JARVIS_ROOT."""
    import jarvis.config.settings as settings_mod
    from jarvis.tools import schedule_tools

    root = tmp_path / "jarvis_root"
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "workspace").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings_mod, "JARVIS_ROOT", str(root))
    schedule_tools.reload_for_tests()
    yield root
    schedule_tools.reload_for_tests()


@pytest.fixture
def registry(monkeypatch):
    from jarvis.config.settings import Settings
    from jarvis.tools import registry as registry_module
    from jarvis.tools.registry import ToolRegistry

    monkeypatch.setattr(registry_module, "write_action_audit",
                        lambda *args, **kwargs: True)
    return ToolRegistry(Settings())


class _FakeResponse:
    def __init__(self, text="", headers=None, url="https://example.test/seite", error=None):
        self.text = text
        self.headers = headers if headers is not None else {"Content-Type": "text/html; charset=utf-8"}
        self.url = url
        self.error = error
        self.closed = False

    def raise_for_status(self):
        if self.error:
            raise self.error

    def close(self):
        self.closed = True


# ---------------------------------------------------------------------------
# Registrierung, Stufen, Beschreibungen, Tool-Auswahl
# ---------------------------------------------------------------------------
def test_step10_tools_registered_with_tiers_and_descriptions(registry) -> None:
    from jarvis.tools.registry import (
        CORE_TOOL_NAMES, TIER_DESTRUCTIVE, TIER_MODIFY, TIER_READ,
    )

    expected = {
        "python": TIER_DESTRUCTIVE,
        "fetch_url": TIER_READ,
        "read_document": TIER_READ,
        "schedule": TIER_MODIFY,
        "profile": TIER_MODIFY,
        "undo": TIER_MODIFY,
    }
    for name, tier in expected.items():
        tool = registry.get(name)
        assert tool is not None, name
        assert tool.name == name
        assert tool.tier == tier, (name, tool.tier)
        assert "Wann benutzen" in tool.description, tool.description
        assert "Wann nicht" in tool.description, tool.description
        assert len(tool.description) <= 150, (name, len(tool.description))
        assert name not in CORE_TOOL_NAMES
    assert registry.get("python").force_confirm is True
    assert registry.get("python").risky is True

    specs = json.loads(registry.specs_json(compact=True, query=""))
    by_name = {spec["name"]: spec for spec in specs}
    assert "python" not in by_name  # nur bei Bedarf/Fast-Path aus
    # Stichworte holen die neuen Tools in die Auswahl.
    for query, tool_name in (
        ("lies die webseite example.com", "fetch_url"),
        ("fasse das pdf zusammen", "read_document"),
        ("rechne das mit python", "python"),
        ("erinnere mich morgen 8 an tee", "schedule"),
        ("trag meinen namen ins profil ein", "profile"),
        ("mach das rueckgaengig", "undo"),
    ):
        assert registry.needs_tools(query), query
        names = {tool.name for tool in registry.select_tools(query)}
        assert tool_name in names, (query, tool_name, sorted(names))

    # Argument-Aliase fuer Modell-Fehlgriffe.
    assert registry.get("fetch_url", {"link": "https://x.test"}).name == "fetch_url"
    ok, msg = registry.execute("read_document", {}, source="gui")
    assert not ok and "path" in msg, (ok, msg)


# ---------------------------------------------------------------------------
# python: Sandbox
# ---------------------------------------------------------------------------
def test_python_sandbox_basic_error_timeout_and_limits(registry) -> None:
    from jarvis.tools import python_sandbox

    ok, out = python_sandbox.run_python("import math\nprint(math.sqrt(81))")
    assert ok and "9.0" in out, out

    # Allowlist-Module, Klassen und getattr/hasattr muessen funktionieren.
    matrix = [
        "import datetime; print(datetime.date(2026, 12, 20).isoformat())",
        "import statistics; print(statistics.mean([1, 2, 3]))",
        "import random; print(random.Random(7).randint(1, 9))",
        "import decimal; print(decimal.Decimal('1.5') * 2)",
        "import typing; print(typing.Optional[int])",
        "import hashlib; print(hashlib.sha256(b'x').hexdigest()[:8])",
        "import csv, io; print(list(csv.reader(io.StringIO('a,b;1,2'.replace(';', chr(10))))))",
        "import collections, itertools, functools; print(tuple(itertools.islice(itertools.count(), 3)))",
        "class Punkt:\n    def __init__(self, x): self.x = x\nprint(Punkt(3).x)",
        "print(getattr('abc', 'upper')(), hasattr('abc', 'lower'))",
    ]
    for code in matrix:
        ok, out = python_sandbox.run_python(code)
        assert ok, (code, out)

    ok, out = python_sandbox.run_python("print('vorher')\n1/0")
    assert not ok and "ZeroDivisionError" in out and "vorher" in out, out

    ok, out = python_sandbox.run_python("while True: pass", timeout=1)
    assert not ok and "Zeitlimit" in out, out

    ok, out = python_sandbox.run_python("print('x' * 20000)")
    assert ok and "weitere" not in out and len(out) < 6500 and "gekuerzt" in out, len(out)

    # Registry: Stufe 3 verlangt IMMER eine Bestaetigung, auch wenn der
    # Hauptschalter aus ist.
    assert registry.settings.require_confirmation is False
    assert registry.requires_confirmation("python", {"code": "print(1)"}, "gui") is True
    ok, msg = registry.execute("python", {"code": "print(6*7)"}, source="gui")
    assert not ok and "Bestaetigung" in msg, (ok, msg)
    ok, out = registry.execute("python", {"code": "print(6*7)"}, source="gui",
                               confirm_approved=True)
    assert ok and "42" in out, out


def test_python_sandbox_blocks_imports_network_and_outside_files(tmp_path) -> None:
    from jarvis.tools import python_sandbox

    forbidden = [
        "import os",
        "import socket",
        "import subprocess",
        "import ctypes",
        "__import__('os').system('echo hi')",
        "import urllib.request",
    ]
    for code in forbidden:
        ok, out = python_sandbox.run_python(code)
        assert not ok, (code, out)
        assert "nicht erlaubt" in out or "ImportError" in out, (code, out)

    outside = tmp_path / "draussen.txt"
    ok, out = python_sandbox.run_python(
        f"open({str(outside)!r}, 'w').write('x')")
    assert not ok and "ausserhalb" in out, (ok, out)
    assert not outside.exists()

    # Innerhalb des Temp-Ordners darf gearbeitet werden.
    ok, out = python_sandbox.run_python(
        "f = open('a.txt', 'w'); f.write('hi'); f.close(); print(open('a.txt').read())")
    assert ok and "hi" in out, out


# ---------------------------------------------------------------------------
# fetch_url: Webseite als Text
# ---------------------------------------------------------------------------
def test_fetch_url_html_text_limit_and_errors(monkeypatch) -> None:
    from jarvis.tools import web_fetch

    calls = {}

    def fake_get(url, **kwargs):
        calls["url"] = url
        calls["kwargs"] = kwargs
        response = _FakeResponse(
            "<html><head><title>Testseite</title></head><body>"
            "<h1>Hallo</h1><p>Welt <b>fett</b>.</p><script>weg()</script>"
            "</body></html>",
            url=url)
        calls["response"] = response
        return response

    monkeypatch.setattr(web_fetch.requests, "get", fake_get)
    ok, out = web_fetch.fetch_url("example.test/artikel")
    assert ok and "Testseite" in out and "Hallo" in out and "Welt" in out, out
    assert calls["response"].closed is True
    assert "weg()" not in out and "<h1>" not in out
    assert calls["url"] == "https://example.test/artikel"
    assert calls["kwargs"].get("timeout") and calls["kwargs"].get("stream") is True

    # Nicht-http(s) wird abgelehnt, bevor requests gerufen wird.
    ok, out = web_fetch.fetch_url("file:///etc/passwd")
    assert not ok and "http" in out.lower(), out
    ok, out = web_fetch.fetch_url("")
    assert not ok

    # max_chars kappt die Ausgabe.
    monkeypatch.setattr(web_fetch.requests, "get", lambda url, **kw: _FakeResponse(
        "A" * 5000, headers={"Content-Type": "text/plain"}))
    ok, out = web_fetch.fetch_url("https://example.test/lang", max_chars=500)
    assert ok and len(out) < 560 and "gekuerzt" in out, len(out)

    # Fehler und Binaerinhalt werden ehrlich gemeldet.
    monkeypatch.setattr(web_fetch.requests, "get", lambda url, **kw: _FakeResponse(
        "", headers={"Content-Type": "image/png"}))
    ok, out = web_fetch.fetch_url("https://example.test/bild.png")
    assert not ok and "Textinhalt" in out, out

    def boom(url, **kwargs):
        raise RuntimeError("kein Netz")

    monkeypatch.setattr(web_fetch.requests, "get", boom)
    ok, out = web_fetch.fetch_url("https://example.test/")
    assert not ok and "kein Netz" in out, out


# ---------------------------------------------------------------------------
# read_document: DOCX, XLSX, Text, PDF-Pfad, Pfadschutz
# ---------------------------------------------------------------------------
def _make_docx(path: str) -> None:
    xml = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:body><w:p><w:r><w:t>Erster Absatz.</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Zweiter Absatz mit Inhalt.</w:t></w:r></w:p></w:body></w:document>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", xml)


def _make_xlsx(path: str) -> None:
    workbook = (
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Tabelle1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    shared = (
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<si><t>Name</t></si><si><t>Max</t></si></sst>'
    )
    sheet = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2"><v>42</v></c></row></sheetData></worksheet>'
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/sharedStrings.xml", shared)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)


def test_read_document_docx_xlsx_text_and_errors(registry, monkeypatch, tmp_path) -> None:
    from jarvis.tools import document_tools

    docx_path = _workspace_file("bericht.docx")
    _make_docx(docx_path)
    ok, out = registry.execute("read_document", {"path": "bericht.docx"}, source="gui")
    assert ok, out
    assert "bericht.docx" in out and "Erster Absatz." in out and "Zweiter Absatz" in out, out
    assert "Kurzfassung:" in out and "Word (DOCX)" in out

    xlsx_path = _workspace_file("tabelle.xlsx")
    _make_xlsx(xlsx_path)
    ok, out = document_tools.read_document(xlsx_path)
    assert ok, out
    assert "Tabelle1" in out and "Name | Max" in out and "42" in out, out
    ok, out = document_tools.read_document(xlsx_path, sheet="Tabelle1")
    assert ok and "Max" in out, out
    ok, out = document_tools.read_document(xlsx_path, sheet="Gibtsnicht")
    assert not ok and "nicht gefunden" in out, out

    txt_path = _workspace_file("notiz.txt")
    with open(txt_path, "w", encoding="utf-8") as fh:
        fh.write("Das ist eine Testdatei. Sie hat zwei Saetze.")
    ok, out = document_tools.read_document("notiz.txt")
    assert ok and "Testdatei" in out and "Kurzfassung" in out, out

    # PDF ueber pdftotext-Pfad (gemockt, kein echtes PDF noetig).
    pdf_path = _workspace_file("akte.pdf")
    with open(pdf_path, "wb") as fh:
        fh.write(b"%PDF-1.4 dummy")
    monkeypatch.setattr(document_tools.shutil, "which", lambda name: "/usr/bin/pdftotext")
    monkeypatch.setattr(document_tools.subprocess, "run", lambda *a, **k: type(
        "P", (), {"returncode": 0, "stdout": "PDF Inhalt. Zweiter Satz.", "stderr": ""})())
    ok, out = document_tools.read_document("akte.pdf")
    assert ok and "PDF Inhalt" in out and "Typ: PDF" in out, out

    xls_path = _workspace_file("alt.xls")
    with open(xls_path, "wb") as fh:
        fh.write(b"dummy")
    ok, out = document_tools.read_document("alt.xls")
    assert not ok and "xls" in out.lower() and "xlrd" in out, out

    ok, out = document_tools.read_document(str(tmp_path / "draussen.docx"))
    assert not ok and "ausserhalb" in out, out
    ok, out = document_tools.read_document("")
    assert not ok


# ---------------------------------------------------------------------------
# schedule: relativ, absolut, Liste, Abbrechen, Ablauf, Wiederholung, Persistenz
# ---------------------------------------------------------------------------
class _FakeTimer:
    instances = []

    def __init__(self, interval, function, args=()):
        self.interval = interval
        self.function = function
        self.args = tuple(args or ())
        self.daemon = False
        self.started = False
        self.cancelled = False
        _FakeTimer.instances.append(self)

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True


def test_schedule_parsing_relative_absolute_and_repeat(monkeypatch, isolated_root) -> None:
    from jarvis.tools import schedule_tools
    from jarvis.ai.command_fallback import detect_timer_command

    _FakeTimer.instances = []
    monkeypatch.setattr(schedule_tools.threading, "Timer", _FakeTimer)
    seen = []
    schedule_tools.set_notifier(lambda text, source: seen.append((text, source)))

    # Relativ ueber den vorhandenen Timer-Parser.
    ok, msg = schedule_tools.schedule_call(
        "add", "Tee trinken", "in 10 Minuten", source="telegram")
    assert ok and "Tee trinken" in msg, msg
    assert detect_timer_command("Erinnere mich in 10 Minuten")[0] == 600
    assert len(_FakeTimer.instances) == 1
    timer = _FakeTimer.instances[0]
    assert timer.started and timer.daemon and 595 <= timer.interval <= 605
    entry_id = next(iter(schedule_tools._ENTRIES))
    assert schedule_tools._ENTRIES[entry_id]["source"] == "telegram"

    ok, out = schedule_tools.list_reminders()
    assert ok and "Tee trinken" in out and "telegram" in out and entry_id in out, out

    # Ablauf ruft Notifier und entfernt den Eintrag.
    timer.function(*timer.args)
    assert seen == [("Tee trinken", "telegram")], seen
    ok, out = schedule_tools.list_reminders()
    assert "Keine Erinnerungen" in out

    # Fast-Path-Timer teilen sich denselben Zustand (Liste/Abbruch), werden
    # aber nicht persistiert.
    ok, timer_id = schedule_tools.add_ephemeral_timer(600, "Kurz", "telegram")
    assert ok, timer_id
    ok, out = schedule_tools.list_reminders()
    assert ok and timer_id in out and "Kurz" in out, out
    ok, out = schedule_tools.schedule_call("cancel", id=timer_id)
    assert ok and timer_id not in schedule_tools._ENTRIES, out

    # Absolute Zeit + taegliche Wiederholung bleibt nach Ablauf bestehen.
    ok, msg = schedule_tools.schedule_call(
        "add", "Tablette", "morgen 08:00", repeat="daily", source="web")
    assert ok, msg
    daily_id = max(schedule_tools._ENTRIES, key=lambda k: schedule_tools._ENTRIES[k]["due_ts"])
    before = schedule_tools._ENTRIES[daily_id]["due_ts"]
    daily_timer = [t for t in _FakeTimer.instances if t.function.__name__ == "_on_due"][-1]
    daily_timer.function(*daily_timer.args)
    assert ("Tablette", "web") in seen
    assert daily_id in schedule_tools._ENTRIES
    assert abs(schedule_tools._ENTRIES[daily_id]["due_ts"] - (before + 86400)) < 2
    ok, out = schedule_tools.list_reminders()
    assert "taeglich" in out, out

    # Vergangenheit und unklare Zeit werden abgelehnt.
    ok, out = schedule_tools.schedule_call("add", "Alt", "01.01.2020 10:00")
    assert not ok and "Vergangenheit" in out, out
    ok, out = schedule_tools.schedule_call("add", "Wirr", "irgendwann mal")
    assert not ok and "nicht verstanden" in out, out

    # Listen/Abbrauchen/Clear.
    ok, out = schedule_tools.schedule_call("list")
    assert ok and daily_id in out
    ok, out = schedule_tools.schedule_call("cancel", id=daily_id)
    assert ok and "geloescht" in out.lower(), out
    assert daily_id not in schedule_tools._ENTRIES
    ok, out = schedule_tools.schedule_call("clear")
    assert ok


def test_schedule_persistence_and_argument_aliases(monkeypatch, registry) -> None:
    from jarvis.tools import schedule_tools

    _FakeTimer.instances = []
    monkeypatch.setattr(schedule_tools.threading, "Timer", _FakeTimer)
    ok, out = registry.execute("schedule", {
        "message": "Mittag essen", "time": "in 5 Minuten"}, source="gui")
    assert ok and "Mittag essen" in out, out
    assert len(schedule_tools._ENTRIES) == 1
    entry = next(iter(schedule_tools._ENTRIES.values()))
    assert entry["source"] == "gui" and 295 <= entry["due_ts"] - time.time() <= 305

    # Neustart simulieren: Datei bleibt, Eintrag wird wieder geladen.
    saved_id = entry["id"]
    schedule_tools.reload_for_tests()
    ok, out = schedule_tools.list_reminders()
    assert ok and saved_id in out and "Mittag essen" in out, out
    assert os.path.isfile(os.path.join(os.path.dirname(
        os.path.dirname(schedule_tools._schedule_path())), "data", "schedules.json"))

    # Quelle aus dem Registry-Kontext (Web/Telegram) wird gespeichert.
    schedule_tools.reload_for_tests()
    _FakeTimer.instances = []
    monkeypatch.setattr(schedule_tools.threading, "Timer", _FakeTimer)
    ok, out = registry.execute("schedule", {
        "action": "add", "text": "Vom Handy", "when": "2099-01-02 10:30",
        "repeat": "none"}, source="telegram")
    assert ok, out
    src = next(entry["source"] for entry in schedule_tools._ENTRIES.values()
               if entry["text"] == "Vom Handy")
    assert src == "telegram"
    ok, out = registry.execute("schedule", {"action": "list"}, source="gui")
    assert ok and "Vom Handy" in out and "telegram" in out, out


# ---------------------------------------------------------------------------
# profile: feste Fakten, max. 30 Zeilen im Prompt, Registry-Flow
# ---------------------------------------------------------------------------
def test_profile_crud_prompt_injection_and_limit(monkeypatch, registry) -> None:
    from jarvis.memory import profile
    from jarvis.ai.system_prompt import build_system_prompt

    assert "PROFILE (feste Fakten" not in build_system_prompt(
        "[]", "Hallo", tools_enabled=False)

    ok, msg = registry.execute("profile", {
        "action": "set", "key": "Name", "value": "Max Mustermann"}, source="gui")
    assert ok and "Name" in msg, msg
    ok, msg = registry.execute("profile", {
        "action": "set", "key": "name", "value": "Max M."}, source="gui")
    assert ok, msg
    assert len(profile.list_facts()) == 1  # Schluessel case-insensitiv aktualisiert
    ok, msg = registry.execute("profile", {"action": "get", "key": "Name"}, source="gui")
    assert ok and "Max M." in msg, msg
    ok, msg = registry.execute("profile", {
        "action": "set", "key": "Beruf", "value": "Entwickler"}, source="gui")
    assert ok

    prompt = build_system_prompt("[]", "Hallo", tools_enabled=False)
    assert "PROFILE (feste Fakten ueber den Nutzer):" in prompt
    assert "- Name: Max M." in prompt and "- Beruf: Entwickler" in prompt
    # Block steht nach "# Jetzt" und vor "# Gedaechtnis".
    assert prompt.index("# Jetzt") < prompt.index("PROFILE (feste Fakten")
    if "# Gedaechtnis" in prompt:
        assert prompt.index("PROFILE (feste Fakten") < prompt.index("# Gedaechtnis")
    assert "PROFILE (feste Fakten" in build_system_prompt(
        "[]", "Hallo", tools_enabled=False, compact=True)
    assert "PROFILE (feste Fakten" in build_system_prompt(
        "[]", "Baue App", build_mode=True)

    # Maximal 30 Zeilen inklusive Header und Hinweis.
    for index in range(45):
        profile.set_fact(f"Fakt {index}", f"Wert {index}")
    text = profile.profile_prompt_text()
    assert len(text.splitlines()) <= 30, len(text.splitlines())
    assert "weitere" in text
    assert len(profile.profile_prompt_text(10).splitlines()) <= 10

    ok, msg = registry.execute("profile", {"action": "delete", "key": "Beruf"}, source="gui")
    assert ok and "geloescht" in msg.lower(), msg
    ok, msg = registry.execute("profile", {"action": "clear"}, source="gui")
    assert ok and "geleert" in msg.lower(), msg
    assert profile.list_facts() == []
    assert "PROFILE (feste Fakten" not in build_system_prompt(
        "[]", "Hallo", tools_enabled=False)
    ok, msg = registry.execute("profile", {"action": "wat"}, source="gui")
    assert not ok and "action" in msg, msg


# ---------------------------------------------------------------------------
# undo: Papierkorb-Wiederherstellung, Fenster/Fokus, Registry-Flow
# ---------------------------------------------------------------------------
def test_undo_trash_restore_and_registry_flow(monkeypatch, tmp_path, registry) -> None:
    from jarvis.tools import undo_tools, file_tools
    from jarvis.tools.registry import TIER_DESTRUCTIVE
    from jarvis.config.settings import workspace_dir

    xdg = tmp_path / "xdg"
    monkeypatch.setenv("XDG_DATA_HOME", str(xdg))
    info_dir = xdg / "Trash" / "info"
    files_dir = xdg / "Trash" / "files"
    info_dir.mkdir(parents=True)
    files_dir.mkdir(parents=True)

    original = os.path.join(workspace_dir(), "wichtig.txt")
    with open(original, "w", encoding="utf-8") as fh:
        fh.write("Inhalt")
    trash_name = "wichtig.txt"

    res = registry._resolve_call("move_to_recycle_bin", {"source": "wichtig.txt"})
    assert res.tool is not None and res.tool.tier == TIER_DESTRUCTIVE
    calls = []

    def fake_move(source):
        calls.append(source)
        target = os.path.join(workspace_dir(), source)
        if not os.path.isfile(target):
            return False, "nicht da"
        # Wie gio trash: Datei verschieben und .trashinfo anlegen.
        os.replace(target, files_dir / os.path.basename(target))
        (info_dir / (os.path.basename(target) + ".trashinfo")).write_text(
            "[Trash Info]\nPath=" + urllib.parse.quote(target) + "\n"
            "DeletionDate=2026-12-20T12:00:00\n", encoding="utf-8")
        return True, "in Papierkorb verschoben"

    monkeypatch.setattr(res.tool, "func", fake_move)
    ok, msg = registry.execute(
        "move_to_recycle_bin", {"source": "wichtig.txt"}, source="gui",
        confirm_approved=True)
    assert ok, msg
    assert not os.path.exists(original)
    assert len(registry._undo_stack) == 1
    assert registry._undo_stack[0]["undo_type"] == "trash"

    ok, msg = registry.execute("undo", {}, source="gui")
    assert ok and "Rueckgaengig gemacht" in msg and "wichtig" in msg, msg
    assert os.path.isfile(original)
    with open(original, encoding="utf-8") as fh:
        assert fh.read() == "Inhalt"
    assert not (info_dir / (trash_name + ".trashinfo")).exists()
    assert registry._undo_stack == []

    # Leerer Stack meldet ehrlich.
    ok, msg = registry.execute("undo", {"action": "undo"}, source="gui")
    assert not ok and "nichts" in msg.lower(), msg

    # Fehlgeschlagene Aktion wird NICHT aufgezeichnet.
    with open(original, "w", encoding="utf-8") as fh:
        fh.write("x")
    monkeypatch.setattr(res.tool, "func", lambda source: (False, "Fehler"))
    ok, msg = registry.execute(
        "move_to_recycle_bin", {"source": "wichtig.txt"}, source="gui",
        confirm_approved=True)
    assert not ok
    assert registry._undo_stack == []


def test_undo_focus_and_window_actions(monkeypatch, registry) -> None:
    from jarvis.tools import undo_tools

    active_calls = []
    restore_calls = []

    monkeypatch.setattr(undo_tools.platform_compat, "active_window_info",
                        lambda: {"caption": "Vorher", "internal_id": "42"})

    def fake_restore(info):
        restore_calls.append(info)
        return True, "Fokus zurueck."

    monkeypatch.setattr(undo_tools.platform_compat, "restore_window", fake_restore)
    focus_res = registry._resolve_call("focus_window", {"title": "Neu"})
    monkeypatch.setattr(focus_res.tool, "func",
                        lambda title="", **kw: (True, "fokussiert"))
    ok, msg = registry.execute("focus_window", {"title": "Neu"}, source="gui")
    assert ok, msg
    assert len(registry._undo_stack) == 1

    ok, msg = registry.execute("undo", {"action": "list"}, source="gui")
    assert ok and "Fokus" in msg, msg
    ok, msg = registry.execute("undo", {}, source="gui")
    assert ok and "Rueckgaengig" in msg, msg
    assert restore_calls and restore_calls[0]["internal_id"] == "42", restore_calls

    # minimize_window mit Titel -> Undo ruft restore_window(title).
    window_calls = []
    monkeypatch.setattr(undo_tools.system_tools, "restore_window",
                        lambda title="": (window_calls.append(title) or (True, "wieder da")))
    # restore_window/fullscreen werden bewusst nicht aufgezeichnet.
    assert undo_tools.snapshot_for_tool("restore_window", {"title": "Editor"}) is None
    assert undo_tools.snapshot_for_tool("window_control", {"action": "fullscreen"}) is None
    assert undo_tools.snapshot_for_tool("window_control", {"action": "minimize"}) is not None

    min_res = registry._resolve_call("minimize_window", {"title": "Editor"})
    monkeypatch.setattr(min_res.tool, "func",
                        lambda title="", **kw: (True, "minimiert"))
    ok, msg = registry.execute("minimize_window", {"title": "Editor"}, source="gui")
    assert ok, msg
    ok, msg = registry.execute("undo", {}, source="gui")
    assert ok and window_calls == ["Editor"], (msg, window_calls)

    # clear leert den Verlauf; Stack ist auf 20 begrenzt.
    for _ in range(25):
        registry._push_undo({"undo_type": "window", "title": "X",
                             "tool": "minimize_window", "description": "X"})
    assert len(registry._undo_stack) == 20
    ok, msg = registry.execute("undo", {"action": "clear"}, source="gui")
    assert ok and registry._undo_stack == []


# ---------------------------------------------------------------------------
# Agent: schedule-Notifier nutzt gemeinsame Zustellung + Audit
# ---------------------------------------------------------------------------
def test_agent_notify_schedule_delivery_and_audit(monkeypatch) -> None:
    from types import SimpleNamespace
    from jarvis.ai.agent import Agent

    audits = []
    delivered = []

    class FakeRegistry:
        def audit(self, **kwargs):
            audits.append(kwargs)
            return True

    dummy = SimpleNamespace(
        registry=FakeRegistry(),
        _deliver_reminder=lambda text, source: delivered.append((text, source)),
    )
    Agent._notify_schedule(dummy, "Tee trinken", "telegram")
    assert delivered == [("Erinnerung: Tee trinken", "telegram")], delivered
    assert any(a.get("tool") == "schedule" and a.get("action") == "ok"
               and a.get("args", {}).get("event") == "abgelaufen"
               and a.get("source") == "telegram" for a in audits), audits
