"""Tests fuer Aufgabe N: Alltags-Tools (Attrappen-Dateisystem/-Befehle).

Es werden keine echten Programme installiert, keine echten Geraete
geschaltet, keine echten Downloads ausgefuehrt und keine echten Dienste
veraendert. Alle Befehle und HTTP-Antworten sind Attrappen.
"""
from __future__ import annotations

import os
import tempfile
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_ROOT", tempfile.mkdtemp(prefix="jarvis_n_test_"))
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")

import pytest

from jarvis.ai.command_fallback import (
    detect_command,
    detect_daily_command,
    detect_fast_command,
)
from jarvis.config.settings import Settings
from jarvis.tools import daily_tools, web_fetch
from jarvis.tools.registry import TIER_MODIFY, TIER_READ, ToolRegistry
from jarvis.utils import platform_compat


# ---------------------------------------------------------------------------
# Attrappen-Helfer
# ---------------------------------------------------------------------------
def _write_desktop(folder, filename, name, *, categories="", nodisplay=False,
                   hidden=False, exec_line="true %U"):
    os.makedirs(folder, exist_ok=True)
    lines = ["[Desktop Entry]", "Type=Application", f"Name={name}",
             f"Exec={exec_line}"]
    if categories:
        lines.append(f"Categories={categories}")
    if nodisplay:
        lines.append("NoDisplay=true")
    if hidden:
        lines.append("Hidden=true")
    with open(os.path.join(folder, filename), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


# ---------------------------------------------------------------------------
# Fast-Paths (eindeutige Faelle, ohne LLM)
# ---------------------------------------------------------------------------
def test_daily_fast_paths_positive():
    assert detect_daily_command("Welche Programme habe ich installiert?") == (
        "app", {"action": "list_installed"})
    assert detect_daily_command("welche programme habe ich installiert") == (
        "app", {"action": "list_installed"})
    assert detect_daily_command("Zeige mir alle installierten Programme") == (
        "app", {"action": "list_installed"})
    assert detect_daily_command("Ist Spotube installiert?") == (
        "app", {"action": "find_installed", "query": "Spotube"})
    assert detect_daily_command("ist firefox installiert") == (
        "app", {"action": "find_installed", "query": "firefox"})
    assert detect_daily_command("Wie viel Speicher ist frei?") == (
        "system", {"action": "storage"})
    assert detect_daily_command("wie viel speicherplatz habe ich noch") == (
        "system", {"action": "storage"})
    # Auch ueber die allgemeinen Schnellpfade
    assert detect_fast_command("Welche Programme habe ich installiert?") == (
        "app", {"action": "list_installed"})
    assert detect_fast_command("Ist Spotube installiert?") == (
        "app", {"action": "find_installed", "query": "Spotube"})
    assert detect_fast_command("Wie viel Speicher ist frei?") == (
        "system", {"action": "storage"})
    assert detect_command("Welche Programme habe ich installiert?") == (
        "app", {"action": "list_installed"})
    assert detect_command("Ist Spotube installiert?") == (
        "app", {"action": "find_installed", "query": "Spotube"})
    assert detect_command("Wie viel Speicher ist frei?") == (
        "system", {"action": "storage"})


@pytest.mark.parametrize("text", [
    "Welche Programme kann ich dir nennen?",
    "Wie viel Speicher brauche ich fuer ein Spiel?",
    "Ist das nicht installiert?",
    "Erzaehl mir was ueber Programme.",
    "Speicher mir das.",
    "",
])
def test_daily_fast_paths_negative(text):
    assert detect_daily_command(text) is None


# ---------------------------------------------------------------------------
# Installierte Programme (Linux: .desktop, Flatpak, AppImage)
# ---------------------------------------------------------------------------
def test_list_installed_with_fake_desktop_files_flatpak_and_appimage(monkeypatch, tmp_path):
    system_dir = tmp_path / "usr_share_applications"
    user_dir = tmp_path / "user_applications"
    flatpak_dir = tmp_path / "flatpak_applications"
    appimage_dir = tmp_path / "AppImages"
    appimage_dir.mkdir()
    _write_desktop(system_dir, "firefox.desktop", "Firefox",
                   categories="Network;WebBrowser;")
    _write_desktop(system_dir, "hidden.desktop", "Geheim",
                   nodisplay=True)
    _write_desktop(system_dir, "secret.desktop", "Versteckt",
                   hidden=True)
    _write_desktop(user_dir, "kate.desktop", "Kate",
                   categories="Utility;TextEditor;")
    _write_desktop(flatpak_dir, "org.gimp.GIMP.desktop", "GIMP",
                   categories="Graphics;")
    # AppImage (Spotube!)
    (appimage_dir / "Spotube-5.0.0-x86_64.AppImage").write_bytes(b"fake")

    monkeypatch.setattr(daily_tools, "_desktop_dirs",
                        lambda: [(str(system_dir), "System"),
                                 (str(flatpak_dir), "Flatpak"),
                                 (str(user_dir), "System")])
    monkeypatch.setattr(daily_tools, "_appimage_dirs", lambda: [str(appimage_dir)])
    monkeypatch.setattr(daily_tools, "_which", lambda name: True)
    monkeypatch.setattr(daily_tools, "_run", lambda args, timeout=8: (
        "org.mozilla.firefox\tFirefox\norg.spotube.Spotube\tSpotube\n"
        if args[:2] == ["flatpak", "list"] else ""))

    ok, out = daily_tools.list_installed()
    assert ok
    assert "Firefox (System, Network)" in out
    assert "Kate (System, Utility)" in out
    assert "GIMP (Flatpak, Graphics)" in out
    assert "Spotube 5.0.0 x86 64 (AppImage)" in out
    assert "Geheim" not in out and "Versteckt" not in out
    assert "Spotube (Flatpak)" not in out  # Duplikat ueber Flatpak-Liste vermieden

    ok, out = daily_tools.list_installed(query="spotube")
    assert ok and "Spotube" in out and "Firefox" not in out

    ok, out = daily_tools.list_installed(category="Network")
    assert ok and "Firefox" in out and "Kate" not in out

    ok, out = daily_tools.find_installed("Firefox")
    assert ok and out.startswith("Ja, Firefox ist installiert")
    ok, out = daily_tools.find_installed("Spotube")
    assert ok and out.startswith("Ja") and "Spotube" in out
    ok, out = daily_tools.find_installed("Gimp")
    assert ok and out.startswith("Ja") and "GIMP" in out
    ok, out = daily_tools.find_installed("GibtEsNichtXYZ")
    assert ok and "nicht installiert" in out


def test_list_installed_limit_40_and_more_hint(monkeypatch, tmp_path):
    system_dir = tmp_path / "applications"
    for i in range(45):
        _write_desktop(system_dir, f"app{i:02d}.desktop", f"Programm {i:02d}")
    monkeypatch.setattr(daily_tools, "_desktop_dirs",
                        lambda: [(str(system_dir), "System")])
    monkeypatch.setattr(daily_tools, "_appimage_dirs", lambda: [])
    monkeypatch.setattr(daily_tools, "_which", lambda name: False)
    ok, out = daily_tools.list_installed(limit=99)
    shown = [l for l in out.splitlines() if l.startswith("- ")]
    assert ok and len(shown) == 40
    assert "45 gefunden" in out
    assert "5 weitere" in out


def test_open_app_uses_installed_list_and_launches_appimage(monkeypatch, tmp_path):
    appimage_dir = tmp_path / "AppImages"
    appimage_dir.mkdir()
    spotube = appimage_dir / "Spotube-5.0.0-x86_64.AppImage"
    spotube.write_bytes(b"fake")
    monkeypatch.setattr(daily_tools, "_desktop_dirs", lambda: [])
    monkeypatch.setattr(daily_tools, "_appimage_dirs", lambda: [str(appimage_dir)])
    monkeypatch.setattr(daily_tools, "_which", lambda name: False)
    monkeypatch.setattr(platform_compat, "desktop_entries", lambda reload=False: [])
    monkeypatch.setattr(platform_compat, "launch_by_name",
                        lambda name: (False, "nicht gefunden"))

    from jarvis.tools import app_control

    app_control._installed_names_cache = None
    names = app_control.installed_app_names()
    assert any("spotube" in n.lower() for n in names)

    started = []
    monkeypatch.setattr(platform_compat, "start_detached",
                        lambda cmd: started.append(list(cmd)))
    monkeypatch.setattr(app_control, "_match_processes", lambda query: ([], None))
    monkeypatch.setattr(app_control, "spotube_running", lambda: False)
    monkeypatch.setattr(app_control, "spotube_available", lambda: False)
    ok, msg = app_control._open_app_linux("Spotube")
    assert ok and "Spotube" in msg
    assert started and started[0][0].endswith("Spotube-5.0.0-x86_64.AppImage")
    app_control._installed_names_cache = None


def test_windows_installed_list_fake_registry_and_winget(monkeypatch, tmp_path):
    start = tmp_path / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    start.mkdir(parents=True)
    (start / "Notepad.lnk").write_bytes(b"x")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(daily_tools, "_which", lambda name: name == "winget")
    monkeypatch.setattr(daily_tools, "_run", lambda args, timeout=8: (
        "Name  Id  Version  Available  Source\n"
        "----------------------------------------\n"
        "VLC media player  VideoLAN.VLC  3.0  3.1  winget\n"
        if args[:1] == ["winget"] else ""))
    # Registry-Zugriff unter Linux scheitert still -> nur Startmenue/winget
    apps = daily_tools._windows_installed_apps()
    names = {a.name for a in apps}
    assert "Notepad" in names
    assert "VLC media player" in names


# ---------------------------------------------------------------------------
# Netzwerk / Speicher
# ---------------------------------------------------------------------------
def test_network_info_with_fake_commands(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(daily_tools, "_which", lambda name: True)
    monkeypatch.setattr(daily_tools, "_internet_online", lambda: True)

    def fake_run(args, timeout=8):
        if args[:2] == ["nmcli", "-t"] and "wifi" in args:
            return "*:MeinWLAN:80\n :FremdWLAN:40\n"
        if args[:2] == ["nmcli", "-t"] and "device" in args:
            return "wlan0:wifi:connected:MeinWLAN\nlo:loopback:connected:lo\n"
        if args[:3] == ["ip", "-4", "-o"]:
            return "2: wlan0    inet 192.168.1.50/24 brd 192.168.1.255 scope global\n"
        if args[:3] == ["ip", "route", "show"]:
            return "default via 192.168.1.1 dev wlan0\n"
        if args[:1] == ["hostname"]:
            return ""
        return ""

    monkeypatch.setattr(daily_tools, "_run", fake_run)
    ok, out = daily_tools.network_info()
    assert ok
    assert "MeinWLAN" in out
    assert "192.168.1.50" in out
    assert "Internet: erreichbar" in out


def test_storage_info_with_fake_drives_and_largest_folders(monkeypatch, tmp_path):
    home = tmp_path / "home"
    big = home / "Videos"
    small = home / "Docs"
    big.mkdir(parents=True)
    small.mkdir()
    (big / "a.bin").write_bytes(b"x" * 2048)
    (small / "b.txt").write_bytes(b"x" * 16)
    monkeypatch.setattr(daily_tools, "_home", lambda: str(home))
    monkeypatch.setattr(daily_tools, "_drive_usages",
                        lambda: [("/", 100.0, 200.0, 300.0)])
    ok, out = daily_tools.storage_info()
    assert ok
    assert "/: 100.0 GB belegt, 200.0 GB frei von 300.0 GB (33 %)" in out
    assert "Groesste Ordner" in out
    assert out.index("Videos") < out.index("Docs")


# ---------------------------------------------------------------------------
# Bluetooth / Audio
# ---------------------------------------------------------------------------
def test_bluetooth_list_connect_disconnect_fake(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(daily_tools, "_which",
                        lambda name: name == "bluetoothctl")
    calls = []

    def fake_run(args, timeout=8):
        calls.append(list(args))
        if args == ["bluetoothctl", "devices"]:
            return ("Device AA:BB:CC:DD:EE:FF Kopfhoerer\n"
                    "Device 11:22:33:44:55:66 Maus\n")
        if args == ["bluetoothctl", "info", "AA:BB:CC:DD:EE:FF"]:
            return "Name: Kopfhoerer\nConnected: yes\n"
        if args == ["bluetoothctl", "info", "11:22:33:44:55:66"]:
            return "Name: Maus\nConnected: no\n"
        return ""

    def fake_run_full(args, timeout=8):
        calls.append(list(args))
        if args[-2] == "connect":
            return SimpleNamespace(returncode=0, stdout="Connection successful",
                                   stderr="")
        if args[-2] == "disconnect":
            return SimpleNamespace(returncode=0, stdout="Successful disconnected",
                                   stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(daily_tools, "_run", fake_run)
    monkeypatch.setattr(daily_tools, "_run_full", fake_run_full)
    ok, out = daily_tools.bluetooth_list()
    assert ok and "Kopfhoerer" in out and "verbunden" in out
    assert "Maus" in out and "getrennt" in out
    ok, out = daily_tools.bluetooth_connect("Kopfhoerer")
    assert ok and "verbunden" in out
    assert ["bluetoothctl", "connect", "AA:BB:CC:DD:EE:FF"] in calls
    ok, out = daily_tools.bluetooth_disconnect("Maus")
    assert ok and "getrennt" in out
    assert ["bluetoothctl", "disconnect", "11:22:33:44:55:66"] in calls
    ok, out = daily_tools.bluetooth_connect("Unbekannt")
    assert not ok and "nicht gefunden" in out


def test_audio_devices_and_set_default_fake(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(daily_tools, "_which", lambda name: name == "pactl")
    calls = []

    def fake_run(args, timeout=8):
        if args == ["pactl", "list", "short", "sinks"]:
            return ("55\talsa_output.hdmi\tmodule-x\tPipeWire\ts16le\tIDLE\n"
                    "56\tbluez_headset\tmodule-y\tPipeWire\ts16le\tSUSPENDED\n")
        if args == ["pactl", "list", "short", "sources"]:
            return "60\talsa_input.usb_mic\tmodule-z\tPipeWire\ts16le\tIDLE\n"
        if args == ["pactl", "get-default-sink"]:
            return "alsa_output.hdmi\n"
        if args == ["pactl", "get-default-source"]:
            return "alsa_input.usb_mic\n"
        return ""

    def fake_run_full(args, timeout=8):
        calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(daily_tools, "_run", fake_run)
    monkeypatch.setattr(daily_tools, "_run_full", fake_run_full)
    ok, out = daily_tools.audio_devices()
    assert ok
    assert "alsa_output.hdmi [Standard]" in out
    assert "bluez_headset" in out
    assert "alsa_input.usb_mic [Standard]" in out
    ok, out = daily_tools.set_audio_device("bluez", "output")
    assert ok and "bluez_headset" in out
    assert ["pactl", "set-default-sink", "bluez_headset"] in calls
    ok, out = daily_tools.set_audio_device("60", "input")
    assert ok and "alsa_input.usb_mic" in out
    assert ["pactl", "set-default-source", "alsa_input.usb_mic"] in calls
    ok, out = daily_tools.set_audio_device("gibtsnicht")
    assert not ok and "passt zu" in out


# ---------------------------------------------------------------------------
# Updates / Dienste / Drucker
# ---------------------------------------------------------------------------
def test_updates_list_only_shows_never_installs(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(daily_tools, "_which", lambda name: name == "dnf")
    calls = []

    def fake_full(args, timeout=8):
        calls.append(list(args))
        if args[:2] == ["dnf", "-q"]:
            return SimpleNamespace(
                returncode=100,
                stdout="kernel.x86_64 6.1.1-1.fc40 updates\n"
                       "firefox.x86_64 121.0-1 updates\n",
                stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(daily_tools, "_run_full", fake_full)
    ok, out = daily_tools.updates_list()
    assert ok
    assert "2 Updates verfuegbar" in out
    assert "kernel.x86_64" in out and "nur Anzeige" in out
    assert all("install" not in " ".join(c).lower() or "check-update" in c for c in calls)
    assert ["dnf", "-q", "check-update"] in calls


def test_services_and_autostart_fake(monkeypatch, tmp_path):
    home = tmp_path / "home"
    autostart = home / ".config" / "autostart"
    autostart.mkdir(parents=True)
    (autostart / "TestApp.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=TestApp\nExec=true\n",
        encoding="utf-8")
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(daily_tools, "_home", lambda: str(home))

    def fake_run(args, timeout=8):
        if args[:1] == ["systemctl"]:
            return "foo.service loaded active running Foo daemon\n"
        return ""

    monkeypatch.setattr(daily_tools, "_run", fake_run)
    ok, out = daily_tools.services_list("all")
    assert ok
    assert "Laufende Dienste" in out and "foo.service" in out
    assert "Autostart" in out and "TestApp" in out
    ok, out = daily_tools.services_list("running", query="nichtda")
    assert ok and "Keine laufenden Dienste" in out


def test_printers_fake(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(daily_tools, "_which", lambda name: name == "lpstat")
    monkeypatch.setattr(daily_tools, "_run", lambda args, timeout=8: (
        "printer HP_LaserJet is idle.  enabled since today\n"
        "system default destination: HP_LaserJet\n"
        if args[:1] == ["lpstat"] else ""))
    ok, out = daily_tools.printers_list()
    assert ok and "HP_LaserJet" in out


# ---------------------------------------------------------------------------
# Zuletzt geaenderte Dateien / Downloads
# ---------------------------------------------------------------------------
def test_recent_files_and_downloads_fake(monkeypatch, tmp_path):
    home = tmp_path / "home"
    downloads = home / "Downloads"
    downloads.mkdir(parents=True)
    old = downloads / "alt.txt"
    new = downloads / "neu.pdf"
    old.write_text("alt", encoding="utf-8")
    new.write_text("neu", encoding="utf-8")
    now = time.time()
    os.utime(old, (now - 1000, now - 1000))
    os.utime(new, (now, now))
    monkeypatch.setattr(daily_tools, "_home", lambda: str(home))
    monkeypatch.setattr(daily_tools, "_downloads_dir", lambda: str(downloads))
    ok, out = daily_tools.recent_files(str(downloads), limit=5)
    assert ok and "neu.pdf" in out
    assert out.index("neu.pdf") < out.index("alt.txt")
    ok, out = daily_tools.downloads_list()
    assert ok and "neu.pdf" in out and "alt.txt" in out
    ok, out = daily_tools.downloads_list(query="pdf")
    assert ok and "neu.pdf" in out and "alt.txt" not in out


# ---------------------------------------------------------------------------
# Datei herunterladen: SSRF-Schutz, Downloads-Ordner, Groessenlimit
# ---------------------------------------------------------------------------
class _FakeDownloadResponse:
    def __init__(self, data: bytes, headers=None, status=200):
        self._data = data
        self.headers = headers or {}
        self.status_code = status
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=65536):
        for i in range(0, len(self._data), chunk_size):
            yield self._data[i:i + chunk_size]

    def close(self):
        self.closed = True


def test_ssrf_guard_blocks_local_and_private_urls(monkeypatch):
    assert web_fetch.check_url_safety("http://127.0.0.1/admin") != ""
    assert web_fetch.check_url_safety("http://localhost:8080/") != ""
    assert web_fetch.check_url_safety("http://169.254.169.254/latest/meta-data") != ""
    assert web_fetch.check_url_safety("http://10.0.0.5/x") != ""
    assert web_fetch.check_url_safety("http://192.168.1.1/") != ""
    assert web_fetch.check_url_safety("http://[::1]/") != ""
    assert web_fetch.check_url_safety("file:///etc/passwd") != ""
    # Hostname, der per DNS auf lokal zeigt, wird ebenfalls blockiert.
    monkeypatch.setattr(web_fetch.socket, "getaddrinfo",
                        lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 443))])
    assert web_fetch.check_url_safety("https://evil.example.test/") != ""
    monkeypatch.setattr(web_fetch.socket, "getaddrinfo",
                        lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 443))])
    assert web_fetch.check_url_safety("https://example.test/") == ""


def test_download_file_success_into_downloads_only(monkeypatch, tmp_path):
    import requests

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    monkeypatch.setattr(daily_tools, "_downloads_dir", lambda: str(downloads))
    calls = []

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return _FakeDownloadResponse(b"hello-bytes",
                                     headers={"Content-Length": "11"})

    monkeypatch.setattr(requests, "get", fake_get)
    ok, out = daily_tools.download_file(
        "https://example.test/files/report.pdf",
        filename="../../evil.pdf")
    assert ok, out
    saved = downloads / "evil.pdf"
    assert saved.is_file() and saved.read_bytes() == b"hello-bytes"
    assert not (tmp_path / "evil.pdf").exists()
    assert "nicht ausgefuehrt" in out
    # Zweiter Download legt eine neue Datei an statt zu ueberschreiben.
    ok, out = daily_tools.download_file(
        "https://example.test/files/report.pdf", filename="evil.pdf")
    assert ok and (downloads / "evil (1).pdf").is_file()
    # SSRF-Ziel wird vor requests geblockt.
    before = len(calls)
    ok, out = daily_tools.download_file("http://127.0.0.1/secret")
    assert not ok and "SSRF" in out
    assert len(calls) == before
    # Groessenlimit greift.
    monkeypatch.setattr(requests, "get", lambda url, **kw: _FakeDownloadResponse(
        b"x" * (2 * 1024 * 1024)))
    ok, out = daily_tools.download_file(
        "https://example.test/big.bin", filename="big.bin", max_mb=1)
    assert not ok and "limit" in out.lower()
    assert not (downloads / "big.bin").exists()
    assert not (downloads / "big.bin.part").exists()


# ---------------------------------------------------------------------------
# Registry: Stufen, Bestaetigungen, Beschreibungen, Dispatch + Audit
# ---------------------------------------------------------------------------
def test_registry_new_actions_tiers_confirm_and_descriptions(monkeypatch):
    settings = Settings()
    settings.require_confirmation = True
    registry = ToolRegistry(settings)
    read_calls = [
        ("app", "list_installed"), ("app", "find_installed"),
        ("volume", "list_devices"), ("system", "network"),
        ("system", "storage"), ("system", "bluetooth_list"),
        ("system", "updates"), ("system", "services"),
        ("system", "printers"), ("files", "recent"), ("files", "downloads"),
    ]
    for group, action in read_calls:
        assert registry.tier_of(group, {"action": action}) == TIER_READ, (group, action)
        tool = registry._groups[group][action]
        assert "Wann benutzen" in tool.description and "Wann nicht" in tool.description
    modify_calls = [
        ("system", "bluetooth_connect", {"device": "X"}),
        ("system", "bluetooth_disconnect", {"device": "X"}),
        ("volume", "set_device", {"device": "X"}),
        ("files", "download", {"url": "https://example.test/a.bin"}),
    ]
    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    for group, action, extra in modify_calls:
        args = {"action": action, **extra}
        assert registry.tier_of(group, args) == TIER_MODIFY, (group, action)
        tool = registry._groups[group][action]
        assert "Wann benutzen" in tool.description and "Wann nicht" in tool.description
        assert registry.requires_confirmation(group, args, "gui") is True, (group, action)


def test_registry_execute_list_installed_with_fake_fs(monkeypatch, tmp_path):
    system_dir = tmp_path / "apps"
    appimage_dir = tmp_path / "AppImages"
    appimage_dir.mkdir()
    _write_desktop(system_dir, "firefox.desktop", "Firefox",
                   categories="Network;WebBrowser;")
    (appimage_dir / "Spotube-5.AppImage").write_bytes(b"x")
    monkeypatch.setattr(daily_tools, "_desktop_dirs",
                        lambda: [(str(system_dir), "System")])
    monkeypatch.setattr(daily_tools, "_appimage_dirs", lambda: [str(appimage_dir)])
    monkeypatch.setattr(daily_tools, "_which", lambda name: False)
    registry = ToolRegistry(Settings())
    ok, out = registry.execute("app", {"action": "list_installed", "query": "spot"})
    assert ok and "Spotube" in out
    ok, out = registry.execute("app", {"action": "find_installed", "query": "Firefox"})
    assert ok and out.startswith("Ja, Firefox ist installiert")
