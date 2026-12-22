"""Regressionstests fuer das Oeffnen von Dateien/Ordnern.

Deckt die Fehler aus dem echten Chat ab:
- Qt-GUI-Apps starteten mit QT_QPA_PLATFORM=offscreen unsichtbar.
- 'Nein, du sollst sie oeffnen.' wurde als App-Name missdeutet.
- 'Oeffne auf meinem Desktop den Ordner PC Optimization.' landete bei
  open_app statt bei open_path.
- Der tatsaechliche Ordner 'pc optimazation' wurde bei 'PC Optimization'
  nicht gefunden (Tippfehler).
"""
import os
import types

import pytest

from jarvis.ai import command_fallback
from jarvis.tools import app_control
from jarvis.utils import platform_compat as pc


# ---------------------------------------------------------------------------
# GUI-Umgebung: Offscreen-Marker darf nicht an Desktop-Apps vererbt werden
# ---------------------------------------------------------------------------
def test_gui_env_removes_only_offscreen_marker(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.setenv("DISPLAY", ":0")

    env = pc.gui_env()

    assert "QT_QPA_PLATFORM" not in env
    assert env["WAYLAND_DISPLAY"] == "wayland-1"
    assert env["DISPLAY"] == ":0"
    # Kopie: Originalprozess behaelt seinen Offscreen-Marker fuer eigene Widgets.
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"

    env["WAYLAND_DISPLAY"] = "kaputt"
    assert os.environ["WAYLAND_DISPLAY"] == "wayland-1"


def test_gui_env_keeps_real_platform_setting(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "wayland;xcb")
    assert pc.gui_env()["QT_QPA_PLATFORM"] == "wayland;xcb"


def test_open_path_spawns_xdg_open_without_offscreen(monkeypatch, tmp_path):
    target = tmp_path / "test_jarvis.txt"
    target.write_text("Inhalt", encoding="utf-8")
    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    monkeypatch.setattr(pc.shutil, "which", lambda name: "/usr/bin/xdg-open" if name == "xdg-open" else None)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return types.SimpleNamespace(pid=42)

    monkeypatch.setattr(pc.subprocess, "Popen", fake_popen)
    pc.open_path(str(target))

    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == ["/usr/bin/xdg-open", str(target)]
    assert "QT_QPA_PLATFORM" not in kwargs["env"]
    assert kwargs["env"]["WAYLAND_DISPLAY"] == "wayland-1"


def test_open_uri_linux_uses_clean_env(monkeypatch):
    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    monkeypatch.setattr(pc, "IS_MAC", False)
    monkeypatch.setattr(pc.shutil, "which", lambda name: "/usr/bin/xdg-open" if name == "xdg-open" else None)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return types.SimpleNamespace(pid=43)

    monkeypatch.setattr(pc.subprocess, "Popen", fake_popen)
    pc.open_uri("https://example.com")
    pc.open_uri("spotify:track:abc")

    assert [c[0][-1] for c in calls] == ["https://example.com", "spotify:track:abc"]
    assert all("QT_QPA_PLATFORM" not in kwargs["env"] for _cmd, kwargs in calls)


def test_popen_and_launch_desktop_entry_use_clean_env(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    calls = []

    def fake_popen(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return types.SimpleNamespace(pid=44)

    monkeypatch.setattr(pc.subprocess, "Popen", fake_popen)
    pc.popen(["kate", "/tmp/x"])
    assert "QT_QPA_PLATFORM" not in calls[0][1]["env"]

    monkeypatch.setattr(pc, "IS_WINDOWS", False)
    monkeypatch.setattr(pc, "have", lambda tool: tool == "gtk-launch")
    run_calls = []

    def fake_run(cmd, **kwargs):
        run_calls.append((cmd, kwargs))
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(pc, "run", fake_run)
    entry = types.SimpleNamespace(
        desktop_id="org.kde.kate.desktop",
        path="/usr/share/applications/org.kde.kate.desktop",
        exec_line="kate -b %U",
        terminal=False,
        name="Kate",
    )
    assert pc.launch_desktop_entry(entry) is True
    assert run_calls and "QT_QPA_PLATFORM" not in run_calls[0][1]["env"]


# ---------------------------------------------------------------------------
# Schnell-Befehl: Saetze nicht als App-Namen missdeuten, Ordner -> open_path
# ---------------------------------------------------------------------------
def test_inverted_sentence_is_not_an_app_name():
    assert command_fallback.detect_command("Nein, du sollst sie öffnen.") is None
    assert command_fallback.detect_command("Nein, du sollst mir jetzt sofort diese Datei öffnen.") is None
    assert command_fallback.detect_command("Kannst du es öffnen?") is None


def test_inverted_command_with_real_app_still_works():
    assert command_fallback.detect_command("Kannst du Spotify öffnen?") == (
        "open_app", {"name": "Spotify"})
    assert command_fallback.detect_command("Kannst du mir bitte Spotify öffnen") == (
        "open_app", {"name": "Spotify"})


def test_desktop_folder_phrase_routes_to_open_path(monkeypatch, tmp_path):
    (tmp_path / "Desktop").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))

    assert command_fallback.detect_command(
        "Öffne bitte auf meinem Desktop den Ordner PC Optimization."
    ) == ("open_path", {"path": "~/Desktop/PC Optimization"})
    assert command_fallback.detect_command(
        "Öffne den Ordner PC Optimization auf meinem Desktop."
    ) == ("open_path", {"path": "~/Desktop/PC Optimization"})
    assert command_fallback.detect_command(
        "Öffne die Datei test_jarvis.txt auf dem Desktop."
    ) == ("open_path", {"path": "~/Desktop/test_jarvis.txt"})
    assert command_fallback.detect_command(
        "Öffne die Datei Urlaub in Italien.txt auf dem Desktop."
    ) == ("open_path", {"path": "~/Desktop/Urlaub in Italien.txt"})


def test_folder_phrases_are_platform_safe(monkeypatch, tmp_path):
    (tmp_path / "Downloads").mkdir()
    (tmp_path / "Dokumente").mkdir()
    (tmp_path / "Schreibtisch").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))

    assert command_fallback.detect_command("Öffne den Ordner Downloads.") == (
        "open_path", {"path": "~/Downloads"})
    assert command_fallback.detect_command("Mach den Schreibtisch auf.") == (
        "open_path", {"path": "~/Schreibtisch"})
    assert command_fallback.detect_command("Öffne den Ordner Dokumente.") == (
        "open_path", {"path": "~/Dokumente"})
    assert "%USERPROFILE%" not in repr(command_fallback.detect_command("Öffne Downloads"))


def test_urls_and_apps_still_resolve_correctly():
    assert command_fallback.detect_command("Öffne youtube.com") == (
        "open_url", {"url": "https://youtube.com"})
    assert command_fallback.detect_command("Öffne https://example.com/a") == (
        "open_url", {"url": "https://example.com/a"})
    assert command_fallback.detect_command("Öffne apple_style.html") == (
        "open_path", {"path": "apple_style.html"})
    assert command_fallback.detect_command("Öffne Apple Music") == (
        "open_app", {"name": "Apple Music"})


# ---------------------------------------------------------------------------
# open_path: Ordner exakt finden, Tippfehler-tolerant, ehrlich bei Fehlern
# ---------------------------------------------------------------------------
def test_open_path_fuzzy_finds_misspelled_folder(monkeypatch, tmp_path):
    desktop = tmp_path / "Desktop"
    wanted = desktop / "pc optimazation"
    wanted.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path))
    opened = []
    monkeypatch.setattr(pc, "open_path", lambda p: opened.append(p))

    ok, message = app_control.open_path("~/Desktop/PC Optimization")

    assert ok is True, message
    assert opened == [str(wanted)]
    assert "pc optimazation" in message or "geöffnet" in message


def test_open_path_finds_exact_folder_by_name(monkeypatch, tmp_path):
    folder = tmp_path / "MeinProjekt"
    folder.mkdir()
    monkeypatch.setattr(app_control, "_search_roots", lambda: [str(tmp_path)])
    opened = []
    monkeypatch.setattr(pc, "open_path", lambda p: opened.append(p))

    ok, message = app_control.open_path("MeinProjekt")

    assert ok is True, message
    assert opened == [str(folder)]


def test_open_path_ambiguous_fuzzy_does_not_open(monkeypatch, tmp_path):
    desktop = tmp_path / "Desktop"
    desktop.mkdir()
    (desktop / "dashboard neu a").mkdir()
    (desktop / "dashboard neu b").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    opened = []
    monkeypatch.setattr(pc, "open_path", lambda p: opened.append(p))

    ok, message = app_control.open_path("~/Desktop/dashboard neu")

    assert ok is False
    assert opened == []
    assert "nichts" in message.lower() or "nicht" in message.lower()


def test_open_path_missing_does_not_suggest_write_file(monkeypatch, tmp_path):
    (tmp_path / "Desktop").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(app_control, "_search_roots", lambda: [str(tmp_path)])
    opened = []
    monkeypatch.setattr(pc, "open_path", lambda p: opened.append(p))

    ok, message = app_control.open_path("~/Desktop/GibtEsNicht_xyz")

    assert ok is False
    assert opened == []
    assert "geoeffnet" in message
    assert "write_file" not in message
    assert "Lege die Datei" not in message


def test_open_path_existing_file_opens(monkeypatch, tmp_path):
    target = tmp_path / "test_jarvis.txt"
    target.write_text("Inhalt", encoding="utf-8")
    opened = []
    monkeypatch.setattr(pc, "open_path", lambda p: opened.append(p))

    ok, message = app_control.open_path(str(target))

    assert ok is True, message
    assert opened == [str(target)]
    assert "test_jarvis.txt" in message
