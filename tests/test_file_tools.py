# -*- coding: utf-8 -*-
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis.tools import file_tools as ft

ws = ft.workspace_dir()
print("Workspace:", ws)

ok, msg = ft.write_file("test_note.txt", "Hallo Sir.")
assert ok, msg
print("write OK")

ok, msg = ft.read_file("test_note.txt")
assert ok and "Hallo Sir." in msg, msg
print("read OK")

ok, msg = ft.append_file("test_note.txt", " Noch eine Zeile.")
assert ok, msg
ok, msg = ft.read_file("test_note.txt")
assert "Noch eine Zeile." in msg
print("append OK")

ok, msg = ft.write_file("projekte/skript.py", "print(1)")
assert ok, msg
ok, msg = ft.write_file("daten.json", '{"a": 1}')
assert ok, msg
print("Unterordner/JSON/PY OK")

ok, msg = ft.read_file("../secrets.txt")
assert not ok, msg
print("Pfad-Schutz OK:", msg[:60])

ok, msg = ft.write_file("boese.exe", "x")
assert not ok
print("Endungs-Schutz OK")

ok, msg = ft.write_file("C:/Windows/cmd.txt", "x")
assert not ok
print("Absolut-Pfad-Schutz OK")

ok, msg = ft.list_workspace_files()
assert ok and "test_note.txt" in msg
print("list OK:", msg.splitlines()[0])

# Rekursion: auch Dateien in Unterordnern muessen auftauchen.
ok, msg = ft.list_workspace_files("projekte")
assert ok and "skript.py" in msg, msg
print("rekursiv OK:", msg.splitlines()[0])

# Gezielte Namenssuche (Pfad + Suchbegriff).
ok, msg = ft.search_files("skript", path="projekte")
assert ok and "skript.py" in msg, msg
print("Dateisuche OK:", msg.splitlines()[0])

# Inhaltssuche (nur Textformate).
ok, msg = ft.search_files("print(1)", path="projekte", content=True)
assert ok and "skript.py" in msg, msg
print("Inhaltssuche OK:", msg.splitlines()[0])

# Glob-Suche.
ok, msg = ft.search_files("*.json", path="")
assert ok and "daten.json" in msg, msg
print("Glob-Suche OK:", msg.splitlines()[0])

# --- Job 5.1: erweiterte Suchfilter (Endung, Datum, Groesse, Limit) ---

# Endungs-Filter: nur .py zurueck.
ok, msg = ft.search_files("skript", path="projekte", ext=".py")
assert ok and "skript.py" in msg, msg
print("Endungs-Filter OK:", msg.splitlines()[0])

ok, msg = ft.search_files("skript", path="projekte", ext=".txt")
assert ok and "skript.py" not in msg, msg
print("Endungs-Filter-Nichttreffer OK")

# Datums-Filter (ab Datum, ISO): Dateien vor diesem Datum werden uebersprungen.
ok, msg = ft.search_files("test_note", since="2000-01-01")
assert ok and "test_note.txt" in msg, msg
print("Datums-Filter OK:", msg.splitlines()[0])

ok, msg = ft.search_files("test_note", since="2999-12-31")
assert ok and "test_note.txt" not in msg, msg
print("Datums-Filter-Nichttreffer OK")

# Groessen-Filter: Dateien unter der Mindestgroesse werden uebersprungen.
ok, msg = ft.search_files("projekte", min_size=100000)
assert ok and "Keine Datei gefunden" in msg, msg
print("Groessen-Filter OK:", msg.splitlines()[0])

# Ergebnislimit pro Aufruf (max_results).
ok, msg = ft.search_files("skript", path="projekte", max_results=1)
assert ok and msg.startswith("1 Treffer"), msg
print("Ergebnislimit OK:", msg.splitlines()[0])

# --- Job 5.6: Such-Gate (Eingabenvalidierung vor dem Suchlauf) ---

# Gueltiger Suchlauf mit allen Filtern (Regression der Suchfunktion).
ok, msg = ft.search_files(
    "skript", path="projekte", ext=".py", since="2000-01-01", min_size=0,
    max_results=10, max_seconds=5.0,
)
assert ok and "skript.py" in msg, msg
print("Such-Gate gültig OK:", msg.splitlines()[0])

# Ungueltiges since darf den Filter nicht stillschweigend deaktivieren.
ok, msg = ft.search_files("skript", path="projekte", since="kein-datum")
assert not ok and "Such-Gate" in msg and "Ungueltig" in msg, msg
print("Such-Gate seit OK:", msg)

# Ungueltige Parameter fuehren zu klaren Fehlern (kein stilles Ignorieren).
ok, msg = ft.search_files("skript", path="projekte", max_results=1001)
assert not ok and "Ungueltig" in msg, msg
ok, msg = ft.search_files("skript", path="projekte", max_results="abc")
assert not ok and "Ungueltig" in msg, msg
ok, msg = ft.search_files("skript", path="projekte", max_seconds=0)
assert not ok and "Ungueltig" in msg, msg
ok, msg = ft.search_files("skript", path="projekte", min_size=-5)
assert not ok and "Ungueltig" in msg, msg
ok, msg = ft.search_files("skript", path="projekte", ext="a/b")
assert not ok and "Ungueltig" in msg, msg
ok, msg = ft.search_files("skript", path="projekte", content="yes")
assert not ok and "Ungueltig" in msg, msg
print("Such-Gate Parameter OK")

# Gueltiger Grenzwert max_results=1000.
ok, msg = ft.search_files("skript", path="projekte", max_results=1000)
assert ok, msg
print("Such-Gate max_results-Grenzwert OK")

# Such-Gate respektiert Pfadschutz (kein Umgehen).
ok, msg = ft.search_files("x", path="../secrets.txt")
assert not ok and "erlaubten Ordner" in msg, msg
print("Such-Gate Pfad OK:", msg)

# Such-Gate + Suchbericht: ungueltige Parameter schreiben keinen Bericht.
report = ws / "Suchbericht.md"
report.write_text("ALT", encoding="utf-8")
ok, msg = ft.search_files("skript", path="projekte", since="kein-datum")
assert not ok, msg
assert report.read_text(encoding="utf-8") == "ALT"
report.unlink(missing_ok=True)
print("Such-Gate Suchbericht OK")


# Eigene Benutzerordner sind erlaubt (Dokumente/Desktop/Downloads ...),
# Systemordner bleiben gesperrt.
probe_name = "_jarvis_probe_delete_me.html"
probe_path = "%USERPROFILE%\\Documents\\" + probe_name
ok, msg = ft.write_file(probe_path, "<h1>probe</h1>")
assert ok, msg
print("Dokumente-Schreibzugriff OK:", msg)
import os

docs = Path(os.path.expanduser("~")) / "Documents"
probe_file = docs / probe_name
assert probe_file.exists(), probe_file

# "Oeffne <dateiname>" ohne Pfad: der Name wird in den Standardordnern
# gesucht (genau der Fall, an dem sich Jarvis vorher aufgehaengt hat).
from jarvis.tools.app_control import _find_by_name

hits = _find_by_name(probe_name)
assert str(probe_file) in hits, hits
assert len(hits) == len(set(hits)), "Treffer muessen eindeutig sein"
print("Dateiname-Suche OK:", hits[0])

probe_file.unlink()
assert not probe_file.exists()
print("Dokumente-Aufraeumen OK")

for blocked in ("C:/Windows/system32/drivers/etc/hosts",
                "%APPDATA%\\Microsoft\\Windows\\notizen.txt",
                "%USERPROFILE%\\AppData\\Roaming\\x.txt"):
    try:
        ft.resolve_path(blocked)
    except ValueError as exc:
        assert "ausserhalb der erlaubten Ordner" in str(exc), str(exc)
    else:
        raise AssertionError(f"Systempfad darf nicht erlaubt sein: {blocked}")
print("Systempfad-Schutz OK")

ft.resolve_path("test_note.txt").unlink()
ft.resolve_path("projekte/skript.py").unlink()
(ft.workspace_dir() / "projekte").rmdir()
ft.resolve_path("daten.json").unlink()

# Tool-Registrierung pruefen
from jarvis.config.settings import Settings
from jarvis.tools.registry import ToolRegistry
reg = ToolRegistry(Settings())
for name in ("read_file", "write_file", "append_file", "list_files"):
    assert reg.get(name) is not None, name
print("Registry OK:", [n for n in reg.names if "file" in n])

print("FILE TOOLS TEST OK")
