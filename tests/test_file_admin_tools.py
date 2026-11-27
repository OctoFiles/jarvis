# -*- coding: utf-8 -*-
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jarvis.config.settings import Settings
from jarvis.tools import file_tools as ft
from jarvis.tools.registry import ToolRegistry, TIER_MODIFY, TIER_DESTRUCTIVE, TIER_READ

ws = ft.workspace_dir()
print("Workspace:", ws)


def _cleanup() -> None:
    import shutil as _shutil
    base = ft.workspace_dir().resolve()
    for name in ("job5_copy_src.txt", "job5_copy_dst.txt", "job5_copy_dst2.txt",
                 "job5_renamed.txt", "job5_copy_web.txt", "job5_x.txt", "job5_y.txt",
                 "job5_bin_src.txt", "job5_z1.txt", "job5_z2.txt", "job5_bad.zip",
                 "job5_evil.zip", "job5_many.zip", "job5_big.zip", "job5_dups", "job5_dups2",
                 "job5_unpack", "job5_unpack2", "job5_unpack3", "job5_unpack4",
                 "job5_unpack5", "job5_unpack6",
                 "job5_bin.png", "job5_fake.txt", "job5_bin.txt", "job5_bin_unknown.xyz",
                 "job5_bin_empty.xyz", "job5_bin_big.png"):
        try:
            p = base / name
            if p.is_dir():
                _shutil.rmtree(p)
            else:
                p.unlink(missing_ok=True)
        except Exception:
            pass
    for p in base.glob("jarvis_backup_*.zip"):
        try:
            p.unlink()
        except OSError:
            pass
    for p in base.glob("job5_rep_*.txt"):
        try:
            p.unlink()
        except OSError:
            pass
    try:
        (base / "Suchbericht.md").unlink(missing_ok=True)
    except OSError:
        pass


_cleanup()

# --- copy_file: erfolgreiche Kopie ---
ok, msg = ft.write_file("job5_copy_src.txt", "Hallo Copy.")
assert ok, msg
ok, msg = ft.copy_file("job5_copy_src.txt", "job5_copy_dst2.txt")
assert ok, msg
ok, msg = ft.read_file("job5_copy_dst2.txt")
assert ok and "Hallo Copy." in msg, msg
print("COPY OK")

# --- copy_file: kein Ueberschreiben (existierendes Ziel) ---
ok, msg = ft.write_file("job5_copy_dst.txt", "ALT")
assert ok, msg
ok, msg = ft.copy_file("job5_copy_src.txt", "job5_copy_dst.txt")
assert not ok and "existiert bereits" in msg, msg
ok, msg = ft.read_file("job5_copy_dst.txt")
assert ok and "ALT" in msg, msg
print("COPY-Overwrite abgewiesen OK")

# --- copy_file: fehlende Quelle / ausserhalb erlaubter Bereich / Systempfad ---
ok, msg = ft.copy_file("job5_does_not_exist.txt", "job5_x.txt")
assert not ok, msg
ok, msg = ft.copy_file("job5_copy_src.txt", "../job5_outside.txt")
assert not ok, msg
ok, msg = ft.copy_file("C:/Windows/cmd.txt", "job5_x.txt")
assert not ok, msg
print("COPY-Sicherheit OK")

# --- rename_file: erfolgreich + kein Ueberschreiben ---
ok, msg = ft.rename_file("job5_copy_dst2.txt", "job5_renamed.txt")
assert ok, msg
ok, msg = ft.rename_file("job5_renamed.txt", "job5_renamed.txt")
assert not ok and "existiert bereits" in msg, msg
ok, msg = ft.rename_file("job5_does_not_exist.txt", "job5_y.txt")
assert not ok, msg
print("RENAME OK (Overwrite abgewiesen)")

# --- Berechtigungen/Tiers (Job 4/5) ---
reg = ToolRegistry(Settings())
assert reg.tier_of("copy_file") == TIER_MODIFY, reg.tier_of("copy_file")
assert reg.tier_of("rename_file") == TIER_MODIFY, reg.tier_of("rename_file")
assert reg.tier_of("move_to_recycle_bin") == TIER_DESTRUCTIVE, reg.tier_of("move_to_recycle_bin")
assert reg.requires_confirmation(
    "copy_file", {"source": "a", "destination": "b"}, source="") is False
assert reg.requires_confirmation(
    "copy_file", {"source": "a", "destination": "b"}, source="web") is True
assert reg.requires_confirmation(
    "move_to_recycle_bin", {"source": "a"}, source="gui") is True
print("TIER/POLICY OK")

# --- execute: remote copy ohne Bestaetigung verweigern ---
ok, msg = reg.execute(
    "copy_file", {"source": "job5_copy_src.txt", "destination": "job5_copy_web.txt"},
    source="web")
assert not ok, msg
print("REMOTE-COPY verweigert OK")

# --- execute: Papierkorb (Tier 3) ohne Bestaetigung verweigern, mit ihr ausfuehren ---
ok, msg = reg.execute(
    "move_to_recycle_bin", {"source": "job5_copy_src.txt"}, source="gui")
assert not ok and "Bestaetigung" in msg, msg
with patch("subprocess.run") as mock_run:
    mock_run.return_value = SimpleNamespace(returncode=0, stdout="", stderr="")
    ok, msg = reg.execute(
        "move_to_recycle_bin", {"source": "job5_copy_src.txt"},
        source="gui", confirm_approved=True)
    assert ok, msg
print("RECYCLE BIN POLICY OK")

# --- move_to_recycle_bin direkt: Papierkorb-Fehler und -Erfolg ---
ok, msg = ft.write_file("job5_bin_src.txt", "Hallo Bin.")
assert ok, msg
with patch("subprocess.run") as mock_run:
    mock_run.return_value = SimpleNamespace(returncode=0, stdout="", stderr="")
    ok, msg = ft.move_to_recycle_bin("job5_bin_src.txt")
    assert ok, msg
    assert mock_run.called
ok, msg = ft.move_to_recycle_bin("job5_bin_does_not_exist.txt")
assert not ok, msg
with patch("subprocess.run") as mock_run:
    mock_run.return_value = SimpleNamespace(returncode=1, stdout="", stderr="boom")
    ok, msg = ft.move_to_recycle_bin("job5_bin_src.txt")
    assert not ok and "Papierkorb" in msg, msg
assert ft.resolve_path("job5_bin_src.txt").exists()
print("RECYCLE BIN OK")

# --- zip_files: erfolgreiches Erstellen eines Zips ---
ok, msg = ft.write_file("job5_z1.txt", "Inhalt Eins.")
assert ok, msg
ok, msg = ft.write_file("job5_z2.txt", "Inhalt Zwei.")
assert ok, msg
ok, msg = ft.zip_files(["job5_z1.txt", "job5_z2.txt"])
assert ok, msg
import zipfile as _zf
zips = sorted(ft.workspace_dir().glob("jarvis_backup_*.zip"))
assert len(zips) >= 1, zips
with _zf.ZipFile(zips[-1], "r") as zf:
    assert len(zf.namelist()) >= 2, zf.namelist()
print("ZIP OK:", msg)

ok, msg = ft.zip_files(["job5_does_not_exist.txt"])
assert not ok, msg

# --- unzip_file: normaler Entpack-Vorgang ---
ok, msg = ft.unzip_file(str(zips[-1]), "job5_unpack")
assert ok, msg
ok, msg = ft.read_file("job5_unpack/job5_z1.txt")
assert ok and "Inhalt Eins." in msg, msg
print("UNZIP OK:", msg)

# --- unzip_file: beschaechtigtes Zip ---
bad = ft.workspace_dir() / "job5_bad.zip"
bad.write_bytes(b"not a zip at all")
ok, msg = ft.unzip_file("job5_bad.zip", "job5_unpack2")
assert not ok and "beschaechtig" in msg, msg

# --- unzip_file: vorhandene Zieldatei -> Konflikt, kein Ueberschreiben ---
ok, msg = ft.write_file("job5_unpack3/job5_z1.txt", "ALT")
assert ok, msg
ok, msg = ft.unzip_file(str(zips[-1]), "job5_unpack3")
assert not ok and "existiert bereits" in msg, msg

# --- unzip_file: Path Traversal im Zip -> verweigern, nichts aussen ---
with _zf.ZipFile(str(ft.workspace_dir() / "job5_evil.zip"), "w") as zf:
    zf.writestr("../job5_evil_outside.txt", "EVIL")
ok, msg = ft.unzip_file("job5_evil.zip", "job5_unpack4")
assert not ok and "Traversal" in msg, msg
assert not (ft.workspace_dir().parent / "job5_evil_outside.txt").exists()

# --- unzip_file: Eintragsgrenze ---
with _zf.ZipFile(str(ft.workspace_dir() / "job5_many.zip"), "w") as zf:
    for i in range(1001):
        zf.writestr(f"file_{i}.txt", f"content {i}")
ok, msg = ft.unzip_file("job5_many.zip", "job5_unpack5")
assert not ok and "Eintraege" in msg, msg

# --- unzip_file: entpackte Gesamtgroesse ueber Limit -> verweigern ---
big = _zf.ZipInfo("big.bin")
big.compress_type = _zf.ZIP_STORED
big.file_size = 201_000_000
with _zf.ZipFile(str(ft.workspace_dir() / "job5_big.zip"), "w") as zf:
    zf.writestr(big, b"\x00" * 201_000_000)
ok, msg = ft.unzip_file("job5_big.zip", "job5_unpack6")
assert not ok and "Entpackte Groesse" in msg, msg

# --- find_duplicates: gleiche Inhalte unter verschiedenen Namen ---
ok, msg = ft.write_file("job5_dups/a.txt", "Gleicher Inhalt")
assert ok, msg
ok, msg = ft.write_file("job5_dups/b.txt", "Gleicher Inhalt")
assert ok, msg
ok, msg = ft.find_duplicates("job5_dups", mode="hash")
assert ok and "Duplikat" in msg, msg
ok, msg = ft.read_file("job5_dups/a.txt")
assert ok and "Gleicher Inhalt" in msg, msg
ok, msg = ft.find_duplicates("job5_dups", mode="size")
assert not ok and "Modus" in msg, msg

# --- find_duplicates: gleiche Namen, unterschiedlicher Inhalt -> keine Dup ---
ok, msg = ft.write_file("job5_dups2/x.txt", "Inhalt A")
assert ok, msg
ok, msg = ft.write_file("job5_dups2/sub/x.txt", "Inhalt B")
assert ok, msg
ok, msg = ft.find_duplicates("job5_dups2", mode="hash")
assert ok and "Keine Duplikate" in msg, msg

# --- binary_info: bekannte Formate / Text / unbekannt / leer / groesse ---
png = ft.workspace_dir() / "job5_bin.png"
png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
ok, msg = ft.binary_info("job5_bin.png")
assert ok and "PNG" in msg, msg
png2 = ft.workspace_dir() / "job5_fake.txt"
png2.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
ok, msg = ft.binary_info("job5_fake.txt")
assert ok and "PNG" in msg, msg
txtf = ft.workspace_dir() / "job5_bin.txt"
txtf.write_text("Hallo Text.")
ok, msg = ft.binary_info("job5_bin.txt")
assert ok and "Text" in msg, msg
unk = ft.workspace_dir() / "job5_bin_unknown.xyz"
unk.write_bytes(b"\xff\x01\x02" * 20)
ok, msg = ft.binary_info("job5_bin_unknown.xyz")
assert ok and "Binär" in msg, msg
emp = ft.workspace_dir() / "job5_bin_empty.xyz"
emp.write_bytes(b"")
ok, msg = ft.binary_info("job5_bin_empty.xyz")
assert ok and "leer" in msg, msg
big = ft.workspace_dir() / "job5_bin_big.png"
big.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 5_000_000)
ok, msg = ft.binary_info("job5_bin_big.png")
assert ok and "PNG" in msg, msg
ok, msg = ft.binary_info("../secrets.txt")
assert not ok, msg
ok, msg = ft.binary_info("C:/Windows/cmd.txt")
assert not ok, msg
print("BINARY INFO OK")

# --- Job 5.5: Suchliste als Bericht ---
for i in range(1, 30):
    okf, msgf = ft.write_file(f"job5_rep_{i}.txt", f"Inhalt {i}")
    assert okf, msgf
ok, msg = ft.write_file("job5_rep_ä ö.txt", "Sonder Inhalt")
assert ok, msg
ok, msg = ft.search_files("job5_rep")
assert ok and "Suchbericht" in msg, msg
report = ft.workspace_dir() / "Suchbericht.md"
assert report.exists()
content = report.read_text(encoding="utf-8")
assert "Suchbericht" in content
ok, msg = ft.search_files("job5_rep", max_results=5)
assert ok and msg.startswith("5 Treffer"), msg
ok, msg = ft.write_file("Suchbericht.md", "ALT")
assert ok, msg
ok, msg = ft.search_files("job5_rep")
assert not ok and "existiert bereits" in msg, msg
(ft.workspace_dir() / "Suchbericht.md").unlink(missing_ok=True)
ok, msg = ft.search_files("job5_rep", ext=".txt")
assert ok and "Suchbericht" in msg, msg
rep_content = (ft.workspace_dir() / "Suchbericht.md").read_text(encoding="utf-8")
assert "Filter" in rep_content, rep_content
ok, msg = ft.search_files("job5_gesellschaftlich_nicht_da_xyz")
assert ok and "Keine Datei gefunden" in msg, msg
print("SUCHBERICHT OK")

# --- Registry: neue Tools + Policy ---
assert reg.tier_of("zip_files") == TIER_MODIFY, reg.tier_of("zip_files")
assert reg.tier_of("unzip_file") == TIER_MODIFY, reg.tier_of("unzip_file")
assert reg.tier_of("find_duplicates") == TIER_READ, reg.tier_of("find_duplicates")
ok, msg = reg.execute(
    "unzip_file", {"zippfad": "job5_bad.zip", "zielordner": "job5_unpack2"},
    source="web")
assert not ok, msg
ok, msg = reg.execute(
    "binary_info", {"path": "job5_bin.png"}, source="web")
assert ok and "PNG" in msg, msg
print("ZIP/DUPLICATES OK")
print("BINARY REGISTRY OK")

_cleanup()

print("FILE ADMIN TOOLS TEST OK")
