"""Aufgabe N: Alltags-Tools (Luecken schliessen).

Alles hier ist entweder rein lesend (Stufe 1) oder eine klar begrenzte
Aktion mit Bestaetigung (Stufe 2: Bluetooth verbinden/trennen, Standard-
AudioGeraet wechseln, Datei in den Downloads-Ordner laden). Es wird nichts
installiert, nichts deinstalliert und kein Update eingespielt.

Die Funktionen greifen fuer Befehle ueber ``_run``/``_run_full``/``_which``
zu, damit Tests Attrappen-Ausgaben und Attrappen-Dateisysteme einsetzen
koennen. Dateien werden nur unter ``os.path.expanduser`` gelesen; Passwoerter,
Browserdaten und Schluessel werden nie angefasst.
"""
from __future__ import annotations

import datetime
import difflib
import os
import shutil
import socket
import urllib.parse
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from jarvis.utils import platform_compat

# ---------------------------------------------------------------------------
# Kleine Helfer (in Tests austauschbar)
# ---------------------------------------------------------------------------


def _run(args: List[str], timeout: float = 8.0) -> str:
    """stdout eines Befehls oder '' bei Fehler/fehlendem Programm."""
    try:
        return platform_compat.run_text(args, timeout=timeout)
    except Exception:
        return ""


def _run_full(args: List[str], timeout: float = 8.0):
    try:
        return platform_compat.run(args, timeout=timeout)
    except Exception:
        return None


def _which(name: str) -> bool:
    try:
        return bool(shutil.which(name))
    except Exception:
        return False


def _home() -> str:
    return os.path.expanduser("~")


def _downloads_dir() -> str:
    return os.path.join(_home(), "Downloads")


def _desktop_dirs() -> List[Tuple[str, str]]:
    """(Ordner, Quelle) fuer .desktop-Dateien unter Linux."""
    home = _home()
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    data_dirs = (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":")
    dirs: List[Tuple[str, str]] = [(os.path.join(data_home, "applications"), "System")]
    for base in data_dirs:
        if base.strip():
            dirs.append((os.path.join(base.strip(), "applications"), "System"))
    dirs.append((os.path.join(data_home, "flatpak", "exports", "share", "applications"),
                 "Flatpak"))
    dirs.append(("/var/lib/flatpak/exports/share/applications", "Flatpak"))
    return dirs


def _appimage_dirs() -> List[str]:
    home = _home()
    return [
        os.path.join(home, "AppImages"),
        os.path.join(home, "Applications"),
        os.path.join(home, "Apps"),
        os.path.join(home, "Anwendungen"),
        os.path.join(home, ".local", "bin"),
        os.path.join(home, "Downloads"),
        os.path.join(home, "Desktop"),
        os.path.join(home, "Schreibtisch"),
        "/opt",
    ]


@dataclass
class InstalledApp:
    """Ein installiertes Programm aus einer der unterstuetzten Quellen."""

    name: str
    source: str          # System / Flatpak / AppImage / Store
    category: str = ""
    desktop_id: str = ""
    path: str = ""
    exec_line: str = ""
    kind: str = "desktop"  # desktop / appimage / windows


# ---------------------------------------------------------------------------
# Installierte Programme: Linux
# ---------------------------------------------------------------------------


def _parse_desktop(path: str, source: str) -> Optional[InstalledApp]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    if "[Desktop Entry]" not in text:
        return None
    section = ""
    values: Dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line
            continue
        if section and section != "[Desktop Entry]":
            continue
        if "=" in line:
            key, value = line.split("=", 1)
            values.setdefault(key.strip(), value.strip())
    if values.get("Type", "Application") != "Application":
        return None
    if values.get("NoDisplay", "false").lower() == "true":
        return None
    if values.get("Hidden", "false").lower() == "true":
        return None
    name = (values.get("Name[de]") or values.get("Name[de_DE]")
            or values.get("Name") or "").strip()
    exec_line = (values.get("Exec") or "").strip()
    if not name or not exec_line:
        return None
    return InstalledApp(
        name=name,
        source=source,
        category=(values.get("Categories") or "").strip(),
        desktop_id=os.path.basename(path),
        path=path,
        exec_line=exec_line,
        kind="desktop",
    )


def _flatpak_apps(existing: set, stems: Optional[set] = None) -> List[InstalledApp]:
    """Flatpak-Apps zusaetzlich ueber 'flatpak list' (falls Exports fehlen)."""
    if not _which("flatpak"):
        return []
    stems = stems or set()
    output = _run(["flatpak", "list", "--app", "--columns=application,name"], timeout=10)
    apps: List[InstalledApp] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t") if "\t" in line else line.split(None, 1)
        if len(parts) < 2:
            continue
        app_id, name = parts[0].strip(), parts[1].strip()
        if not name or name.lower() in existing:
            continue
        if name.lower().split(" ")[0] in stems:
            continue
        existing.add(name.lower())
        apps.append(InstalledApp(name=name, source="Flatpak", desktop_id=app_id,
                                 path=app_id, kind="desktop"))
    return apps


def _appimage_apps(seen: Optional[set] = None) -> List[InstalledApp]:
    apps: List[InstalledApp] = []
    if seen is None:
        seen = set()
    for folder in _appimage_dirs():
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for filename in names:
            low = filename.lower()
            if not low.endswith(".appimage"):
                continue
            path = os.path.join(folder, filename)
            if not os.path.isfile(path):
                continue
            stem = filename[:-len(".appimage")]
            display = " ".join(stem.replace("_", " ").replace("-", " ").split())
            key = display.lower()
            if key in seen:
                continue
            seen.add(key)
            apps.append(InstalledApp(name=display or stem, source="AppImage",
                                     desktop_id=filename, path=path, kind="appimage"))
    return apps


def _linux_installed_apps() -> List[InstalledApp]:
    apps: List[InstalledApp] = []
    seen: set = set()
    for folder, source in _desktop_dirs():
        try:
            names = sorted(os.listdir(folder))
        except OSError:
            continue
        for filename in names:
            if not filename.endswith(".desktop"):
                continue
            entry = _parse_desktop(os.path.join(folder, filename), source)
            if entry is None:
                continue
            key = entry.name.lower()
            if key in seen:
                continue
            seen.add(key)
            apps.append(entry)
    # AppImages vor Flatpak-Liste sammeln, damit ein AppImage-Eintrag wie
    # Spotube nicht zusaetzlich als Flatpak-Duplikat erscheint.
    apps.extend(_appimage_apps(seen))
    appimage_stems = {a.name.lower().split(" ")[0] for a in apps
                      if a.source == "AppImage"}
    apps.extend(_flatpak_apps(seen, appimage_stems))
    return apps


# ---------------------------------------------------------------------------
# Installierte Programme: Windows
# ---------------------------------------------------------------------------


def _windows_installed_apps() -> List[InstalledApp]:
    apps: List[InstalledApp] = []
    seen: set = set()

    def add(name: str, source: str, category: str = "", path: str = "") -> None:
        clean = " ".join(str(name or "").split())
        if not clean or clean.lower() in seen:
            return
        seen.add(clean.lower())
        apps.append(InstalledApp(name=clean, source=source, category=category,
                                 desktop_id=clean, path=path, kind="windows"))

    # 1) Startmenue-Verknuepfungen
    roots = []
    for env_key in ("ProgramData", "APPDATA"):
        base = os.environ.get(env_key)
        if base:
            roots.append(os.path.join(base, "Microsoft", "Windows", "Start Menu", "Programs"))
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            try:
                depth = dirpath.replace(root, "").count(os.sep)
            except Exception:
                depth = 0
            if depth >= 2:
                continue
            folder_cat = os.path.basename(root) if dirpath == root else os.path.basename(dirpath)
            for filename in files:
                if filename.lower().endswith((".lnk", ".url")):
                    add(os.path.splitext(filename)[0], "System",
                        category="Startmenue", path=os.path.join(dirpath, filename))

    # 2) Registry-Uninstall-Eintraege
    try:
        import winreg

        subkeys = (
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
        )
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for sub in subkeys:
                try:
                    with winreg.OpenKey(hive, sub) as root_key:
                        index = 0
                        while True:
                            try:
                                child = winreg.EnumKey(root_key, index)
                                index += 1
                            except OSError:
                                break
                            try:
                                with winreg.OpenKey(root_key, child) as key:
                                    def _val(name: str) -> str:
                                        try:
                                            return str(winreg.QueryValueEx(key, name)[0] or "").strip()
                                        except OSError:
                                            return ""
                                    display = _val("DisplayName")
                                    if not display:
                                        continue
                                    if _val("SystemComponent") == "1" or _val("ParentKeyName"):
                                        continue
                                    location = _val("InstallLocation")
                                    source = ("Store" if "WindowsApps" in location
                                              else "System")
                                    add(display, source, category="Registry",
                                        path=location)
                            except OSError:
                                continue
                except OSError:
                    continue
    except Exception:
        pass

    # 3) Optional winget list (nur wenn vorhanden)
    if _which("winget"):
        import re
        output = _run(["winget", "list", "--disable-interactivity"], timeout=20)
        for line in output.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("-") or stripped.lower().startswith("name"):
                continue
            cols = re.split(r"\s{2,}", stripped)
            if not cols or not cols[0].strip():
                continue
            source = "Store" if "msstore" in stripped.lower() else "System"
            add(cols[0].strip(), source, category="winget")
    return apps


def installed_apps() -> List[InstalledApp]:
    """Alle installierten Programme (Linux: .desktop/Flatpak/AppImage)."""
    if platform_compat.IS_LINUX:
        return _linux_installed_apps()
    return _windows_installed_apps()


def _filter_apps(apps: List[InstalledApp], query: str = "",
                 category: str = "") -> List[InstalledApp]:
    q = str(query or "").strip().lower()
    cat = str(category or "").strip().lower()
    out: List[InstalledApp] = []
    for app in apps:
        if q:
            haystack = f"{app.name} {app.desktop_id} {app.path}".lower()
            if q not in haystack:
                continue
        if cat:
            if cat not in (app.category or "").lower() and cat not in app.source.lower():
                continue
        out.append(app)
    return out


def list_installed(query: str = "", category: str = "", limit: int = 40) -> Tuple[bool, str]:
    """Listet installierte Programme kompakt (max. 40 pro Antwort)."""
    try:
        limit_i = max(1, min(40, int(limit)))
    except (TypeError, ValueError):
        limit_i = 40
    apps = _filter_apps(installed_apps(), query, category)
    if not apps:
        extra = f" fuer '{query}'" if str(query or "").strip() else ""
        return True, f"Keine installierten Programme gefunden{extra}."
    shown = apps[:limit_i]
    lines = []
    for app in shown:
        tag = app.source
        if app.category:
            cat = app.category.split(";")[0].strip()
            if cat:
                tag += f", {cat}"
        lines.append(f"- {app.name} ({tag})")
    header = f"Installierte Programme ({len(apps)} gefunden"
    if query:
        header += f", Filter '{query}'"
    header += "):"
    more = ""
    if len(apps) > len(shown):
        more = f"\n... {len(apps) - len(shown)} weitere (Filter/Suchbegriff eingrenzen)"
    return True, header + "\n" + "\n".join(lines) + more


def find_installed(query: str) -> Tuple[bool, str]:
    """Prueft, ob ein Programm installiert ist (Name/Teilstring)."""
    q = str(query or "").strip()
    if not q:
        return False, "Bitte einen Programmnamen angeben."
    apps = installed_apps()
    low = q.lower()
    exact = [a for a in apps
             if low in (a.name.lower(), (a.desktop_id or "").lower(),
                        os.path.splitext(a.desktop_id or "")[0].lower())]
    hits = exact or _filter_apps(apps, q)
    if not hits:
        names = [a.name for a in apps]
        close = difflib.get_close_matches(q, names, n=3, cutoff=0.75)
        if not close:
            return True, f"Nein, '{q}' ist nicht installiert."
        hits = [a for a in apps if a.name in close]
    lines = [f"- {a.name} ({a.source})" for a in hits[:15]]
    more = f"\n... {len(hits) - 15} weitere" if len(hits) > 15 else ""
    if exact:
        return True, f"Ja, {exact[0].name} ist installiert ({exact[0].source})."
    return True, f"Ja, passende Programme gefunden:\n" + "\n".join(lines) + more


def launch_installed(name: str) -> Tuple[bool, str]:
    """Startet ein Programm aus derselben Liste (fuer open_app-Aufloesung)."""
    q = str(name or "").strip()
    if not q:
        return False, "Kein Programmname angegeben."
    apps = installed_apps()
    low = q.lower()
    match = None
    for app in apps:
        if low in (app.name.lower(), (app.desktop_id or "").lower(),
                   os.path.splitext(app.desktop_id or "")[0].lower()):
            match = app
            break
    if match is None:
        for app in apps:
            if low in f"{app.name} {app.desktop_id}".lower():
                match = app
                break
    if match is None:
        close = difflib.get_close_matches(q, [a.name for a in apps], n=1, cutoff=0.72)
        if close:
            for app in apps:
                if app.name == close[0]:
                    match = app
                    break
    if match is None:
        return False, f"Programm '{q}' wurde nicht gefunden."
    try:
        if match.kind == "appimage":
            platform_compat.start_detached([match.path])
            return True, f"{match.name} wurde geoeffnet."
        if match.kind == "desktop":
            entry = platform_compat.DesktopEntry(
                name=match.name, desktop_id=match.desktop_id, path=match.path,
                exec_line=match.exec_line)
            if platform_compat.launch_desktop_entry(entry):
                return True, f"{match.name} wurde geoeffnet."
            return False, f"{match.name} konnte nicht gestartet werden."
        if match.path and os.path.exists(match.path):
            os.startfile(match.path)  # type: ignore[attr-defined]
            return True, f"{match.name} wurde geoeffnet."
        os.startfile(match.name)  # type: ignore[attr-defined]
        return True, f"{match.name} wurde geoeffnet."
    except Exception as exc:  # noqa: BLE001
        return False, f"{match.name} konnte nicht gestartet werden: {exc}"


# ---------------------------------------------------------------------------
# Netzwerk
# ---------------------------------------------------------------------------


def _internet_online() -> bool:
    """Kurzer Verbindungstest (TCP zu 1.1.1.1:53); in Tests austauschbar."""
    try:
        with socket.create_connection(("1.1.1.1", 53), timeout=1.2):
            return True
    except OSError:
        return False


def _network_info_linux() -> str:
    lines: List[str] = []
    wifi_name = ""
    if _which("nmcli"):
        wifi_out = _run(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL",
                         "device", "wifi", "list", "--rescan", "no"], timeout=8)
        for line in wifi_out.splitlines():
            parts = line.split(":")
            if len(parts) >= 2 and parts[0].strip().startswith("*"):
                ssid = parts[1].strip()
                if ssid:
                    sig = parts[2].strip() if len(parts) > 2 else ""
                    wifi_name = f"{ssid}" + (f" (Signal {sig}%)" if sig else "")
                    break
        status_out = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION",
                           "device", "status"], timeout=8)
        connections = []
        for line in status_out.splitlines():
            parts = line.split(":")
            if len(parts) >= 4 and parts[2].strip().startswith("connected"):
                conn = parts[3].strip()
                connections.append(f"{parts[0].strip()} ({parts[1].strip()}"
                                   f"{': ' + conn if conn else ''})")
        if connections:
            lines.append("Verbindungen: " + ", ".join(connections[:6]))
    if not wifi_name:
        iw = _run(["iwgetid", "-r"], timeout=4).strip() if _which("iwgetid") else ""
        if iw:
            wifi_name = iw
    if wifi_name:
        lines.append(f"WLAN: {wifi_name}")
    else:
        lines.append("WLAN: nicht verbunden oder nicht lesbar")
    ip_out = _run(["ip", "-4", "-o", "addr", "show", "scope", "global"], timeout=6)
    ips: List[str] = []
    for line in ip_out.splitlines():
        parts = line.split()
        if "inet" in parts:
            idx = parts.index("inet")
            if idx + 1 < len(parts):
                iface = parts[1] if len(parts) > 1 else ""
                ips.append(f"{parts[idx + 1]} ({iface})")
    if not ips:
        fallback = _run(["hostname", "-I"], timeout=4).strip()
        if fallback:
            ips = fallback.split()
    lines.append("IP: " + (", ".join(ips) if ips else "nicht lesbar"))
    default_route = _run(["ip", "route", "show", "default"], timeout=5).strip()
    if default_route:
        first = default_route.splitlines()[0]
        lines.append("Standardroute: " + first[:120])
    return "\n".join(lines)


def _network_info_windows() -> str:
    lines: List[str] = []
    wlan = _run(["netsh", "wlan", "show", "interfaces"], timeout=8)
    ssid = ""
    state = ""
    for line in wlan.splitlines():
        low = line.strip().lower()
        if low.startswith("ssid") and "bssid" not in low and ":" in line:
            ssid = line.split(":", 1)[1].strip()
        elif low.startswith("state") and ":" in line:
            state = line.split(":", 1)[1].strip()
    if ssid:
        lines.append(f"WLAN: {ssid}" + (f" ({state})" if state else ""))
    else:
        lines.append("WLAN: nicht verbunden oder nicht lesbar")
    ipconfig = _run(["ipconfig"], timeout=8)
    ips = []
    for line in ipconfig.splitlines():
        stripped = line.strip()
        low = stripped.lower()
        if ("ipv4" in low or "ip-adresse" in low or "ip address" in low) and ":" in stripped:
            value = stripped.split(":", 1)[1].strip()
            if value and "." in value:
                ips.append(value)
    lines.append("IP: " + (", ".join(dict.fromkeys(ips)) if ips else "nicht lesbar"))
    return "\n".join(lines)


def network_info() -> Tuple[bool, str]:
    """WLAN-Name, IP-Adressen, Verbindungsstatus und Internet-Check."""
    try:
        body = _network_info_linux() if platform_compat.IS_LINUX else _network_info_windows()
        online = _internet_online()
        body += "\nInternet: " + ("erreichbar" if online else "nicht erreichbar")
        return True, body
    except Exception as exc:  # noqa: BLE001
        return False, f"Netzwerkinfo nicht verfuegbar: {exc}"


# ---------------------------------------------------------------------------
# Speicherplatz / groesste Ordner
# ---------------------------------------------------------------------------


def _drive_usages() -> List[Tuple[str, float, float, float]]:
    """(Bezeichnung, belegt GB, frei GB, gesamt GB) fuer alle Laufwerke."""
    result: List[Tuple[str, float, float, float]] = []
    gb = 1024 ** 3
    try:
        import psutil
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or not part.fstype:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except Exception:
                continue
            label = part.mountpoint if platform_compat.IS_LINUX else (
                part.device.rstrip("\\").rstrip(":") or part.mountpoint)
            result.append((label, usage.used / gb, usage.free / gb, usage.total / gb))
    except Exception:
        result = []
    if not result:
        try:
            usage = shutil.disk_usage("/")
            result.append(("/", usage.used / gb, usage.free / gb, usage.total / gb))
        except OSError:
            pass
    return result


def _folder_size(path: str, max_files: int = 200_000) -> int:
    total = 0
    count = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for filename in files:
            count += 1
            if count > max_files:
                return total
            try:
                total += os.path.getsize(os.path.join(root, filename))
            except OSError:
                continue
    return total


def _largest_folders(root: str, top: int = 5) -> List[Tuple[str, int]]:
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    sizes: List[Tuple[str, int]] = []
    for name in names:
        path = os.path.join(root, name)
        if not os.path.isdir(path) or os.path.islink(path):
            continue
        sizes.append((name, _folder_size(path)))
    sizes.sort(key=lambda item: item[1], reverse=True)
    return sizes[:max(1, top)]


def _fmt_gb(value: float) -> str:
    try:
        return f"{float(value):.1f} GB"
    except (TypeError, ValueError):
        return "? GB"


def storage_info(folder: str = "", top: int = 5) -> Tuple[bool, str]:
    """Freier Speicher je Laufwerk plus groesste Ordner im Zielordner."""
    try:
        top_i = max(1, min(15, int(top)))
    except (TypeError, ValueError):
        top_i = 5
    drives = _drive_usages()
    if not drives:
        return False, "Speicherplatz konnte nicht gelesen werden."
    lines = ["Speicherplatz:"]
    for label, used, free, total in drives:
        percent = int(used / total * 100) if total else 0
        lines.append(f"- {label}: {_fmt_gb(used)} belegt, {_fmt_gb(free)} frei "
                     f"von {_fmt_gb(total)} ({percent} %)")
    raw_folder = str(folder or "").strip()
    root = os.path.abspath(os.path.expanduser(raw_folder)) if raw_folder else os.path.abspath(_home())
    if os.path.isdir(root):
        big = _largest_folders(root, top_i)
        if big:
            lines.append(f"Groesste Ordner in {root}:")
            for name, size in big:
                lines.append(f"- {name}: {_fmt_gb(size / (1024 ** 3))}")
    elif raw_folder:
        lines.append(f"Ordner nicht gefunden: {root}")
    return True, "\n".join(lines)


# ---------------------------------------------------------------------------
# Bluetooth
# ---------------------------------------------------------------------------


def _parse_bt_devices(output: str) -> List[Tuple[str, str]]:
    devices: List[Tuple[str, str]] = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped.startswith("Device "):
            continue
        parts = stripped.split(None, 2)
        if len(parts) >= 2:
            mac = parts[1].strip()
            name = parts[2].strip() if len(parts) > 2 else mac
            if mac:
                devices.append((mac, name or mac))
    return devices


def _bt_devices() -> Tuple[bool, List[Tuple[str, str]]]:
    if not platform_compat.IS_LINUX:
        names_out = _run(["powershell", "-NoProfile", "-Command",
                          "Get-PnpDevice -Class Bluetooth | "
                          "Where-Object {$_.Status -eq 'OK'} | "
                          "Select-Object -ExpandProperty FriendlyName"], timeout=10)
        devices = [(name.strip(), name.strip()) for name in names_out.splitlines()
                   if name.strip()]
        return True, devices
    if not _which("bluetoothctl"):
        return False, []
    output = _run(["bluetoothctl", "devices"], timeout=8)
    devices = _parse_bt_devices(output)
    return True, devices


def bluetooth_list() -> Tuple[bool, str]:
    """Listet bekannte Bluetooth-Geraete (Name, Adresse, verbunden/getrennt)."""
    if platform_compat.IS_LINUX and not _which("bluetoothctl"):
        return False, "bluetoothctl nicht gefunden (BlueZ fehlt)."
    ok, devices = _bt_devices()
    if not ok:
        return False, "Bluetooth-Geraete konnten nicht gelesen werden."
    if not devices:
        return True, "Keine Bluetooth-Geraete gefunden."
    lines = []
    for mac, name in devices[:20]:
        if platform_compat.IS_LINUX and ":" in mac:
            info = _run(["bluetoothctl", "info", mac], timeout=5)
            state = "verbunden" if "Connected: yes" in info else "getrennt"
        else:
            state = "bekannt"
        lines.append(f"- {name} ({mac}): {state}")
    more = f"\n... {len(devices) - 20} weitere" if len(devices) > 20 else ""
    return True, "Bluetooth-Geraete:\n" + "\n".join(lines) + more


def _resolve_bt_device(device: str) -> Optional[str]:
    needle = str(device or "").strip().lower()
    if not needle:
        return None
    if ":" in needle and len(needle) == 17:
        return needle.upper()
    ok, devices = _bt_devices()
    if not ok:
        return None
    for mac, name in devices:
        if needle == name.lower() or needle == mac.lower():
            return mac
    for mac, name in devices:
        if needle in name.lower():
            return mac
    return None


def bluetooth_connect(device: str) -> Tuple[bool, str]:
    """Verbindet ein bekanntes Bluetooth-Geraet (Name oder MAC). Stufe 2."""
    if not platform_compat.IS_LINUX:
        return False, "Bluetooth-Verbinden wird unter Windows von diesem Tool nicht unterstuetzt."
    if not _which("bluetoothctl"):
        return False, "bluetoothctl nicht gefunden (BlueZ fehlt)."
    mac = _resolve_bt_device(device)
    if not mac:
        return False, f"Bluetooth-Geraet '{device}' nicht gefunden. Erst auflisten/koppeln."
    proc = _run_full(["bluetoothctl", "connect", mac], timeout=15)
    out = ((getattr(proc, "stdout", "") or "") + " " +
           (getattr(proc, "stderr", "") or "")) if proc is not None else ""
    if "Connection successful" in out or "AlreadyExists" in out:
        return True, f"Bluetooth-Geraet {device} ({mac}) ist verbunden."
    detail = " ".join(out.split())[:160]
    return False, f"Verbinden mit {device} ({mac}) fehlgeschlagen" + (f": {detail}" if detail else ".")


def bluetooth_disconnect(device: str) -> Tuple[bool, str]:
    """Trennt ein Bluetooth-Geraet (Name oder MAC). Stufe 2."""
    if not platform_compat.IS_LINUX:
        return False, "Bluetooth-Trennen wird unter Windows von diesem Tool nicht unterstuetzt."
    if not _which("bluetoothctl"):
        return False, "bluetoothctl nicht gefunden (BlueZ fehlt)."
    mac = _resolve_bt_device(device)
    if not mac:
        return False, f"Bluetooth-Geraet '{device}' nicht gefunden."
    proc = _run_full(["bluetoothctl", "disconnect", mac], timeout=15)
    out = ((getattr(proc, "stdout", "") or "") + " " +
           (getattr(proc, "stderr", "") or "")) if proc is not None else ""
    if "Successful disconnected" in out or "not connected" in out.lower():
        return True, f"Bluetooth-Geraet {device} ({mac}) ist getrennt."
    detail = " ".join(out.split())[:160]
    return False, f"Trennen von {device} ({mac}) fehlgeschlagen" + (f": {detail}" if detail else ".")


# ---------------------------------------------------------------------------
# Audio-Geraete (Standard-Ausgabe/Eingabe)
# ---------------------------------------------------------------------------


def _audio_pactl() -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]], str, str]:
    sinks_out = _run(["pactl", "list", "short", "sinks"], timeout=6)
    sources_out = _run(["pactl", "list", "short", "sources"], timeout=6)
    default_sink = _run(["pactl", "get-default-sink"], timeout=5).strip()
    default_source = _run(["pactl", "get-default-source"], timeout=5).strip()

    def parse(text: str) -> List[Tuple[str, str]]:
        rows: List[Tuple[str, str]] = []
        for line in text.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2 and parts[0].strip():
                rows.append((parts[0].strip(), parts[1].strip()))
        return rows

    return parse(sinks_out), parse(sources_out), default_sink, default_source


def audio_devices() -> Tuple[bool, str]:
    """Listet Audio-Ausgabe- und Eingabegeraete, Standard markiert."""
    if not platform_compat.IS_LINUX:
        names = _run(["powershell", "-NoProfile", "-Command",
                      "Get-CimInstance Win32_SoundDevice | "
                      "Select-Object -ExpandProperty Name"], timeout=10)
        lines = ["Audio-Geraete (Windows):"]
        found = [n.strip() for n in names.splitlines() if n.strip()]
        if found:
            lines.extend(f"- {n}" for n in found)
        else:
            lines.append("(keine Geraete gelesen)")
        lines.append("Standardgeraet wechseln wird unter Windows nicht unterstuetzt.")
        return True, "\n".join(lines)
    if not _which("pactl"):
        return False, "pactl nicht gefunden (PipeWire/PulseAudio-Werkzeuge fehlen)."
    sinks, sources, default_sink, default_source = _audio_pactl()
    lines = []
    if sinks:
        lines.append("Ausgabe:")
        for idx, name in sinks[:20]:
            mark = " [Standard]" if name == default_sink else ""
            lines.append(f"- {idx}: {name}{mark}")
    else:
        lines.append("Ausgabe: keine Geraete gefunden")
    if sources:
        lines.append("Eingabe:")
        for idx, name in sources[:20]:
            mark = " [Standard]" if name == default_source else ""
            lines.append(f"- {idx}: {name}{mark}")
    else:
        lines.append("Eingabe: keine Geraete gefunden")
    return True, "\n".join(lines)


def set_audio_device(device: str, direction: str = "output") -> Tuple[bool, str]:
    """Setzt das Standard-Ausgabe- oder -Eingabegeraet (Name, Teilstring, ID)."""
    if not platform_compat.IS_LINUX:
        return False, "Standard-Audiogeraet wechseln wird unter Windows nicht unterstuetzt."
    if not _which("pactl"):
        return False, "pactl nicht gefunden (PipeWire/PulseAudio-Werkzeuge fehlen)."
    needle = str(device or "").strip().lower()
    if not needle:
        return False, "Kein Audiogeraet angegeben."
    d = str(direction or "output").strip().lower()
    want_input = d in ("input", "eingabe", "mikrofon", "microphone", "source")
    sinks, sources, _ds, _dso = _audio_pactl()
    rows = sources if want_input else sinks
    match = None
    for idx, name in rows:
        if needle in (idx.lower(), name.lower()):
            match = (idx, name)
            break
    if match is None:
        for idx, name in rows:
            if needle in name.lower():
                match = (idx, name)
                break
    if match is None:
        kind = "Eingabe" if want_input else "Ausgabe"
        return False, f"Kein {kind}-Geraet passt zu '{device}'."
    idx, name = match
    cmd = ["pactl", "set-default-source" if want_input else "set-default-sink", name]
    proc = _run_full(cmd, timeout=6)
    if proc is not None and getattr(proc, "returncode", 1) == 0:
        kind = "Eingabe" if want_input else "Ausgabe"
        return True, f"Standard-{kind} ist jetzt: {name}."
    return False, f"Standard-Geraet konnte nicht gewechselt werden ({name})."


# ---------------------------------------------------------------------------
# Updates (nur anzeigen)
# ---------------------------------------------------------------------------


def _parse_update_lines(text: str, limit: int = 25) -> List[str]:
    entries: List[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if low.startswith(("last metadata", "updating", "loading", "reading",
                           "warning:", "hint:", "there are", "=", "-")):
            continue
        parts = stripped.split()
        if len(parts) >= 2 and any(ch.isdigit() for ch in parts[1]):
            entries.append(f"{parts[0]} {parts[1]}")
        else:
            entries.append(parts[0])
    return entries


def updates_list() -> Tuple[bool, str]:
    """Zeigt verfuegbare Updates an - installiert nichts."""
    if platform_compat.IS_LINUX:
        found: List[str] = []
        source = ""
        if _which("dnf"):
            proc = _run_full(["dnf", "-q", "check-update"], timeout=25)
            rc = getattr(proc, "returncode", 0) if proc is not None else 0
            out = getattr(proc, "stdout", "") if proc is not None else ""
            source = "dnf"
            if rc in (0, 100):
                found = _parse_update_lines(out)
            else:
                err = (getattr(proc, "stderr", "") or "").strip()
                return False, f"Update-Abfrage fehlgeschlagen: {err[:160] or rc}"
        elif _which("apt"):
            out = _run(["apt", "list", "--upgradable"], timeout=20)
            source = "apt"
            found = [line.split("/")[0].split()[0] for line in out.splitlines()
                     if "/" in line and line.strip() and not line.startswith("Listing")]
        elif _which("pacman"):
            out = _run(["pacman", "-Qu"], timeout=20)
            source = "pacman"
            found = [line.strip() for line in out.splitlines() if line.strip()]
        if _which("flatpak"):
            flat = _run(["flatpak", "remote-ls", "--updates", "--columns=application,name"],
                        timeout=20)
            for line in flat.splitlines():
                if line.strip():
                    parts = line.split("\t") if "\t" in line else [line.strip()]
                    found.append("Flatpak: " + " - ".join(p.strip() for p in parts))
            if not source and found:
                source = "flatpak"
        if not source and not found:
            return True, ("Kein bekanntes Paketwerkzeug gefunden (dnf/apt/pacman/flatpak). "
                          "Es wurde nichts installiert.")
        if not found:
            return True, f"Keine verfuegbaren Updates gefunden ({source}; nur Anzeige)."
        seen = list(dict.fromkeys(found))
        shown = seen[:25]
        more = f"\n... {len(seen) - 25} weitere" if len(seen) > 25 else ""
        return True, (f"{len(seen)} Updates verfuegbar (nur Anzeige, nichts installiert):\n"
                      + "\n".join(f"- {item}" for item in shown) + more)
    if _which("winget"):
        out = _run(["winget", "upgrade", "--include-unknown",
                    "--disable-interactivity"], timeout=30)
        lines = [l.strip() for l in out.splitlines()
                 if l.strip() and not l.strip().startswith(("-", "\\", "|"))]
        titles = [l for l in lines if "upgrade" in l.lower() or
                  sum(1 for ch in l if ch.isdigit()) >= 2]
        if not titles:
            return True, "Keine verfuegbaren Updates ueber winget gefunden (nur Anzeige)."
        return True, ("Updates verfuegbar (winget, nur Anzeige, nichts installiert):\n"
                      + "\n".join(f"- {t[:120]}" for t in titles[:20]))
    return True, "Kein bekanntes Update-Werkzeug gefunden (winget fehlt)."


# ---------------------------------------------------------------------------
# Dienste / Autostart
# ---------------------------------------------------------------------------


def _autostart_entries() -> List[Tuple[str, str]]:
    entries: List[Tuple[str, str]] = []
    if platform_compat.IS_LINUX:
        paths = [
            (os.path.join(_home(), ".config", "autostart"), "Benutzer"),
            ("/etc/xdg/autostart", "System"),
        ]
        for folder, scope in paths:
            try:
                names = sorted(os.listdir(folder))
            except OSError:
                continue
            for filename in names:
                if not filename.endswith(".desktop"):
                    continue
                path = os.path.join(folder, filename)
                try:
                    with open(path, "r", encoding="utf-8", errors="replace") as fh:
                        text = fh.read()
                except OSError:
                    continue
                if "Hidden=true" in text:
                    continue
                label = filename[:-len(".desktop")]
                for line in text.splitlines():
                    if line.strip().startswith("Name="):
                        label = line.split("=", 1)[1].strip() or label
                        break
                entries.append((label, scope))
    else:
        out = _run(["powershell", "-NoProfile", "-Command",
                    "Get-CimInstance Win32_StartupCommand | "
                    "ForEach-Object { $_.Name }"], timeout=10)
        entries = [(line.strip(), "Windows") for line in out.splitlines() if line.strip()]
    return entries


def services_list(mode: str = "running", query: str = "",
                  limit: int = 40) -> Tuple[bool, str]:
    """Listet laufende Dienste und/oder Autostart-Eintraege."""
    m = str(mode or "running").strip().lower()
    if m not in ("running", "autostart", "all"):
        return False, "Modus muss 'running', 'autostart' oder 'all' sein."
    try:
        limit_i = max(1, min(80, int(limit)))
    except (TypeError, ValueError):
        limit_i = 40
    q = str(query or "").strip().lower()
    lines: List[str] = []
    if m in ("running", "all"):
        if platform_compat.IS_LINUX:
            units: List[Tuple[str, str]] = []
            for scope_args, scope in ((["--user"], "Benutzer"), ([], "System")):
                out = _run(["systemctl", *scope_args, "list-units", "--type=service",
                            "--state=running", "--no-pager", "--no-legend"], timeout=8)
                for line in out.splitlines():
                    stripped = line.strip()
                    if not stripped:
                        continue
                    name = stripped.split()[0]
                    if name and all(name != existing[0] for existing in units):
                        units.append((name, scope))
            rows = units
            total_running = len(units)
        else:
            out = _run(["powershell", "-NoProfile", "-Command",
                        "Get-Service | Where-Object {$_.Status -eq 'Running'} | "
                        "Select-Object -ExpandProperty Name"], timeout=10)
            rows = [(line.strip(), "Windows") for line in out.splitlines() if line.strip()]
            total_running = len(rows)
        if q:
            rows = [r for r in rows if q in r[0].lower()]
        if rows:
            lines.append(f"Laufende Dienste ({len(rows)}"
                         + (f" von {total_running}" if q else "") + "):")
            for name, scope in rows[:limit_i]:
                lines.append(f"- {name} ({scope})")
            if len(rows) > limit_i:
                lines.append(f"... {len(rows) - limit_i} weitere")
        else:
            lines.append("Keine laufenden Dienste gefunden" + (f" fuer '{query}'." if q else "."))
    if m in ("autostart", "all"):
        entries = _autostart_entries()
        if q:
            entries = [e for e in entries if q in e[0].lower()]
        if entries:
            lines.append(f"Autostart ({len(entries)}):")
            for label, scope in entries[:limit_i]:
                lines.append(f"- {label} ({scope})")
            if len(entries) > limit_i:
                lines.append(f"... {len(entries) - limit_i} weitere")
        else:
            lines.append("Keine Autostart-Eintraege gefunden" + (f" fuer '{query}'." if q else "."))
    return True, "\n".join(lines)


# ---------------------------------------------------------------------------
# Drucker
# ---------------------------------------------------------------------------


def printers_list() -> Tuple[bool, str]:
    """Listet konfigurierte Drucker."""
    if platform_compat.IS_LINUX:
        if not _which("lpstat"):
            return True, "lpstat nicht gefunden (CUPS-Werkzeuge fehlen)."
        out = _run(["lpstat", "-p", "-d"], timeout=8)
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        if not lines:
            return True, "Keine Drucker konfiguriert."
        return True, "Drucker:\n" + "\n".join(f"- {line}" for line in lines[:30])
    out = _run(["powershell", "-NoProfile", "-Command",
                "Get-Printer | Select-Object -ExpandProperty Name"], timeout=10)
    names = [line.strip() for line in out.splitlines() if line.strip()]
    if not names:
        return True, "Keine Drucker gefunden."
    return True, "Drucker:\n" + "\n".join(f"- {n}" for n in names[:30])


# ---------------------------------------------------------------------------
# Zuletzt geaenderte Dateien / Downloads-Ordner
# ---------------------------------------------------------------------------


def _user_folders() -> List[str]:
    home = _home()
    candidates = [
        os.path.join(home, "Downloads"),
        os.path.join(home, "Desktop"),
        os.path.join(home, "Schreibtisch"),
        os.path.join(home, "Dokumente"),
        os.path.join(home, "Documents"),
        os.path.join(home, "Bilder"),
        os.path.join(home, "Pictures"),
    ]
    return [p for p in candidates if os.path.isdir(p)]


def recent_files(folder: str = "", limit: int = 20) -> Tuple[bool, str]:
    """Zuletzt geaenderte Dateien (in Benutzerordnern oder einem Ordner)."""
    try:
        limit_i = max(1, min(100, int(limit)))
    except (TypeError, ValueError):
        limit_i = 20
    raw = str(folder or "").strip()
    if raw:
        root = os.path.abspath(os.path.expanduser(raw))
        if not os.path.isdir(root):
            return False, f"Ordner nicht gefunden: {root}"
        roots = [root]
    else:
        roots = _user_folders()
    collected: List[Tuple[float, str]] = []
    for base in roots:
        max_depth = 3
        base_depth = base.rstrip(os.sep).count(os.sep)
        for dirpath, dirs, files in os.walk(base, followlinks=False):
            depth = dirpath.rstrip(os.sep).count(os.sep) - base_depth
            if depth >= max_depth:
                dirs[:] = []
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for filename in files:
                if filename.startswith("."):
                    continue
                path = os.path.join(dirpath, filename)
                try:
                    mtime = os.path.getmtime(path)
                except OSError:
                    continue
                collected.append((mtime, path))
    if not collected:
        return True, "Keine Dateien gefunden."
    collected.sort(key=lambda item: item[0], reverse=True)
    lines = []
    for mtime, path in collected[:limit_i]:
        stamp = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
        parent = os.path.basename(os.path.dirname(path)) or os.path.dirname(path)
        lines.append(f"- {stamp}  {os.path.basename(path)} ({parent})")
    more = (f"\n... {len(collected) - limit_i} weitere"
            if len(collected) > limit_i else "")
    return True, "Zuletzt geaenderte Dateien:\n" + "\n".join(lines) + more


def _fmt_size(size: int) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def downloads_list(query: str = "", limit: int = 40) -> Tuple[bool, str]:
    """Inhalt des Downloads-Ordners (neueste zuerst)."""
    root = _downloads_dir()
    if not os.path.isdir(root):
        return False, f"Downloads-Ordner nicht gefunden: {root}"
    try:
        limit_i = max(1, min(100, int(limit)))
    except (TypeError, ValueError):
        limit_i = 40
    q = str(query or "").strip().lower()
    rows: List[Tuple[float, str, bool, int]] = []
    try:
        names = os.listdir(root)
    except OSError as exc:
        return False, f"Downloads-Ordner nicht lesbar: {exc}"
    for name in names:
        if name.startswith("."):
            continue
        if q and q not in name.lower():
            continue
        path = os.path.join(root, name)
        try:
            mtime = os.path.getmtime(path)
            is_dir = os.path.isdir(path)
            size = 0 if is_dir else os.path.getsize(path)
        except OSError:
            continue
        rows.append((mtime, name, is_dir, size))
    if not rows:
        return True, ("Downloads-Ordner ist leer" + (f" (Filter '{query}')." if query else "."))
    rows.sort(key=lambda item: item[0], reverse=True)
    lines = []
    for mtime, name, is_dir, size in rows[:limit_i]:
        stamp = datetime.datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
        kind = "[Ordner]" if is_dir else _fmt_size(size)
        lines.append(f"- {name} ({kind}, {stamp})")
    more = f"\n... {len(rows) - limit_i} weitere" if len(rows) > limit_i else ""
    return True, f"Inhalt von {root}:\n" + "\n".join(lines) + more


# ---------------------------------------------------------------------------
# Datei herunterladen (Stufe 2, nur Downloads-Ordner, SSRF-Schutz, kein Start)
# ---------------------------------------------------------------------------

DEFAULT_MAX_DOWNLOAD_MB = 200
MAX_DOWNLOAD_MB = 500


def download_file(url: str, filename: str = "",
                  max_mb: int = DEFAULT_MAX_DOWNLOAD_MB) -> Tuple[bool, str]:
    """Laedt eine Datei in den Downloads-Ordner (keine Ausfuehrung, SSRF-Schutz)."""
    import requests

    from jarvis.tools import web_fetch

    target = web_fetch._normalize_url(url)
    if not target:
        return False, "Ungueltige oder fehlende URL. Erlaubt sind nur http:// und https://."
    safety = web_fetch.check_url_safety(target)
    if safety:
        return False, safety
    try:
        limit_mb = max(1, min(MAX_DOWNLOAD_MB, int(max_mb)))
    except (TypeError, ValueError):
        limit_mb = DEFAULT_MAX_DOWNLOAD_MB
    limit_bytes = limit_mb * 1024 * 1024
    downloads = _downloads_dir()
    try:
        os.makedirs(downloads, exist_ok=True)
    except OSError as exc:
        return False, f"Downloads-Ordner konnte nicht erstellt werden: {exc}"
    raw_name = str(filename or "").replace("\\", "/").strip()
    name = os.path.basename(raw_name)
    if not name or name in (".", ".."):
        url_path = urllib.parse.urlparse(target).path
        name = os.path.basename(urllib.parse.unquote(url_path)) or "download"
    name = "".join(ch for ch in name if ch >= " " and ch not in '<>:"|?*').strip(" .")
    if not name:
        name = "download"
    dest = os.path.join(downloads, name)
    if os.path.exists(dest):
        stem, ext = os.path.splitext(name)
        counter = 1
        while os.path.exists(os.path.join(downloads, f"{stem} ({counter}){ext}")):
            counter += 1
        dest = os.path.join(downloads, f"{stem} ({counter}){ext}")
    if os.path.dirname(os.path.abspath(dest)) != os.path.abspath(downloads):
        return False, "Zielpfad muss im Downloads-Ordner liegen."
    response = None
    temp = dest + ".part"
    try:
        response = requests.get(target, headers=web_fetch.HEADERS,
                                timeout=web_fetch.TIMEOUT, stream=True)
        raiser = getattr(response, "raise_for_status", None)
        if callable(raiser):
            raiser()
        headers = getattr(response, "headers", {}) or {}
        try:
            length = int(headers.get("Content-Length")
                         or headers.get("content-length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length and length > limit_bytes:
            return False, (f"Datei ist zu gross ({_fmt_size(length)}), "
                           f"Limit {limit_mb} MB.")
        written = 0
        with open(temp, "wb") as fh:
            iter_content = getattr(response, "iter_content", None)
            if callable(iter_content):
                for chunk in iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8", "replace")
                    written += len(chunk)
                    if written > limit_bytes:
                        raise ValueError(f"Groessenlimit {limit_mb} MB ueberschritten.")
                    fh.write(chunk)
            else:
                data = getattr(response, "content", b"") or b""
                if isinstance(data, str):
                    data = data.encode("utf-8", "replace")
                if len(data) > limit_bytes:
                    raise ValueError(f"Groessenlimit {limit_mb} MB ueberschritten.")
                fh.write(data)
                written = len(data)
        if written == 0:
            return False, "Datei ist leer oder konnte nicht geladen werden."
        os.replace(temp, dest)
        return True, (f"Datei gespeichert: {dest} ({_fmt_size(written)}). "
                      "Die Datei wurde nicht ausgefuehrt.")
    except Exception as exc:  # noqa: BLE001
        try:
            if os.path.exists(temp):
                os.remove(temp)
        except OSError:
            pass
        return False, f"Download fehlgeschlagen: {exc}"
    finally:
        close = getattr(response, "close", None) if response is not None else None
        if callable(close):
            try:
                close()
            except Exception:
                pass
