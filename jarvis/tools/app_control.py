"""Programme, Ordner und Webseiten oeffnen/schliessen.

Windows: Startmenue (.lnk), Registry "App Paths", Get-StartApps.
Linux (Nobara/Fedora, CachyOS/Arch): .desktop-Dateien inkl. Flatpak,
``gtk-launch``/``gio launch`` und der PATH.

Inklusive Fuzzy-Matching: gesprochene Namen wie 'Watsapp' werden auf das
installierte 'WhatsApp' abgebildet; laufende Programme werden erkannt und
nicht doppelt gestartet.
"""
from __future__ import annotations

import difflib
import os
import re
import shlex
import shutil
import subprocess
import time
import webbrowser
from typing import List, Optional, Tuple

from jarvis.tools.safety import is_critical_process, is_credential_path
from jarvis.utils import platform_compat
from jarvis.utils.logger import log

if platform_compat.IS_WINDOWS:
    START_MENU_DIRS = [
        os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                     "Microsoft", "Windows", "Start Menu", "Programs"),
        os.path.join(os.environ.get("APPDATA", ""),
                     "Microsoft", "Windows", "Start Menu", "Programs"),
    ]
    SCAN_ROOTS = [
        r"C:\Program Files",
        r"C:\Program Files (x86)",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"),
    ]
else:
    # Linux: Startmenue sind .desktop-Dateien (platform_compat.desktop_entries),
    # SCAN_ROOTS sind die ueblichen Programmverzeichnisse.
    START_MENU_DIRS = [
        os.path.expanduser("~/.local/share/applications"),
        "/usr/local/share/applications",
        "/usr/share/applications",
    ]
    SCAN_ROOTS = [
        "/usr/bin",
        "/usr/local/bin",
        "/usr/libexec",
        os.path.expanduser("~/.local/bin"),
    ]

APP_ALIASES = {
    "whatsapp": ["whatsapp", "watsapp", "wasap", "vasap", "wahsap", "whats app", "watssap"],
    "chrome": ["chrome", "google chrome", "chrom"],
    "edge": ["edge", "microsoft edge", "etsch"],
    "firefox": ["firefox", "fire fox", "feuerfuchs"],
    "spotify": ["spotify", "spotifi", "spotyfy", "spotube"],
    "discord": ["discord", "diskord"],
    "telegram": ["telegram", "telegran"],
    "instagram": ["instagram", "insta"],
    "notepad": ["notepad", "editor", "notizblock"],
    "calculator": ["calculator", "rechner", "taschenrechner", "calc"],
    "settings": ["settings", "einstellungen", "systemeinstellungen", "windows einstellungen"],
    "explorer": ["explorer", "dateiexplorer", "file explorer", "dateimanager"],
    "taskmanager": ["taskmanager", "task manager", "task manager"],
}

_ALIAS_LOOKUP = {}
for canonical, variants in APP_ALIASES.items():
    for variant in [canonical] + variants:
        _ALIAS_LOOKUP[variant] = canonical

_FILLER_WORDS = {"oeffne", "öffne", "starte", "bitte", "mal", "die", "das", "der", "den", "app", "anwendung"}

_installed_names_cache: Optional[List[str]] = None
_shortcuts_cache: Optional[List[str]] = None
_exe_index_cache: Optional[dict] = None
_start_apps_cache: Optional[List[Tuple[str, str]]] = None  # (Name, AppID)


def _get_start_menu_shortcuts() -> List[str]:
    global _shortcuts_cache
    if _shortcuts_cache is not None:
        return _shortcuts_cache
    found: List[str] = []
    for base in START_MENU_DIRS:
        if not base or not os.path.isdir(base):
            continue
        for root, _dirs, files in os.walk(base):
            for file in files:
                if file.lower().endswith(".lnk"):
                    found.append(os.path.join(root, file))
    _shortcuts_cache = found
    return found


def _get_start_apps() -> List[Tuple[str, str]]:
    """Alle registrierten Apps (inkl. Microsoft Store/UWP) via Get-StartApps."""
    global _start_apps_cache
    if _start_apps_cache is not None:
        return _start_apps_cache
    entries: List[Tuple[str, str]] = []
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
             "Get-StartApps | ConvertTo-Json -Compress"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        import json

        data = json.loads(completed.stdout or "[]")
        if isinstance(data, dict):
            data = [data]
        for item in data or []:
            name = str(item.get("Name") or "").strip()
            app_id = str(item.get("AppID") or "").strip()
            if name and app_id:
                entries.append((name, app_id))
    except Exception as exc:
        log.debug("Get-StartApps nicht verfuegbar: %s", exc)
    _start_apps_cache = entries
    return entries


def _open_start_app(query: str) -> bool:
    """Startet eine Store-/System-App ueber shell:appsFolder."""
    q = normalize_query(query)
    if not q:
        return False
    if platform_compat.IS_LINUX:
        # Linux: "Store-Apps" sind normale .desktop-Eintraege (auch Flatpak).
        ok, _message = platform_compat.launch_by_name(q)
        return ok
    best = None
    best_score = 0.0
    for name, app_id in _get_start_apps():
        n = normalize_query(name)
        score = difflib.SequenceMatcher(None, q, n).ratio()
        if n == q:
            score = 1.0
        elif q and (q in n):
            score = max(score, 0.95)
        if score > best_score:
            best, best_score = app_id, score
    if best and best_score >= 0.85:
        try:
            subprocess.Popen(  # noqa: S603
                ["explorer.exe", f"shell:appsFolder\\{best}"],
                close_fds=True,
                env=platform_compat.gui_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return True
        except OSError as exc:
            log.warning("shell:appsFolder fehlgeschlagen (%s): %s", best, exc)
    return False


def normalize_query(name: str) -> str:
    text = str(name or "").lower().strip()
    text = re.sub(r"[\"'.]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _strip_fillers(text: str) -> str:
    tokens = [t for t in text.split() if t not in _FILLER_WORDS]
    return " ".join(tokens).strip()


def canonicalize_query(name: str) -> str:
    normalized = normalize_query(name)
    if normalized in _ALIAS_LOOKUP:
        return _ALIAS_LOOKUP[normalized]
    compact = normalized.replace(" ", "")
    if compact in _ALIAS_LOOKUP:
        return _ALIAS_LOOKUP[compact]
    stripped = _strip_fillers(normalized)
    if stripped in _ALIAS_LOOKUP:
        return _ALIAS_LOOKUP[stripped]
    return stripped or normalized


def _alias_variants(query: str) -> List[str]:
    """Alle bekannten Schreibweisen einer App (deutsch/englisch/Tippfehler)."""
    q = normalize_query(query)
    out = [q]
    for canonical, variants in APP_ALIASES.items():
        group = [canonical] + list(variants)
        if q in [normalize_query(v) for v in group]:
            for variant in group:
                nv = normalize_query(variant)
                if nv not in out:
                    out.append(nv)
    return out


# Spotube (AppImage) ersetzt auf Linux Spotify: "Spotify" oeffnet Spotube.
_SPOTUBE_DIRS = (
    "~/Downloads", "~/Anwendungen", "~/Applications",
    "~/Desktop", "~/Schreibtisch", "~/.local/bin", "/opt",
)


def _spotube_executable() -> str:
    """Pfad zum Spotube-AppImage (oder einer nativen Installation)."""
    if platform_compat.IS_WINDOWS:
        return ""
    # Laufendes Spotube: echter Binary-Pfad aus der Kommandozeile.
    try:
        import psutil

        for proc in psutil.process_iter(["name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            cmdline = proc.info.get("cmdline") or []
            if "spotube" not in name and not any("spotube" in str(a).lower() for a in cmdline):
                continue
            for arg in cmdline:
                text = str(arg or "")
                if text.lower().endswith(".appimage") and os.path.isfile(text):
                    return text
    except Exception:
        pass
    found = shutil.which("spotube")
    if found:
        return found
    for entry in platform_compat.find_desktop_entries("spotube"):
        command = platform_compat.desktop_entry_command(entry)
        if command:
            first = shutil.which(command[0]) or command[0]
            if os.path.isfile(first):
                return first
    candidates: List[Tuple[float, float, str]] = []
    for folder in _SPOTUBE_DIRS:
        base = os.path.expanduser(folder)
        try:
            entries = os.listdir(base)
        except OSError:
            continue
        for entry in entries:
            low = entry.lower()
            if "spotube" not in low or not low.endswith(".appimage"):
                continue
            path = os.path.join(base, entry)
            if not os.path.isfile(path):
                continue
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                mtime = 0.0
            exact = 1.0 if low.startswith("spotube") else 0.0
            candidates.append((exact, mtime, path))
    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][2]
    return ""


def spotube_running() -> bool:
    """True, wenn der Spotube-Prozess gerade laeuft."""
    if platform_compat.IS_WINDOWS:
        return False
    try:
        import psutil

        for proc in psutil.process_iter(["name", "cmdline", "status"]):
            if proc.info.get("status") in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD):
                continue
            name = os.path.splitext((proc.info.get("name") or "").lower())[0]
            if name == "spotube":
                return True
            cmdline = proc.info.get("cmdline") or []
            if any("spotube" in str(a).lower() and "appimage" in str(a).lower()
                   for a in cmdline):
                return True
    except Exception as exc:
        log.debug("Spotube-Prozess-Check fehlgeschlagen: %s", exc)
    return False


def spotube_available() -> bool:
    return spotube_running() or bool(_spotube_executable())


def launch_spotube() -> Tuple[bool, str]:
    """Startet Spotube (AppImage) oder holt es nach vorn."""
    if spotube_running():
        return True, "Spotube laeuft bereits."
    exe = _spotube_executable()
    if not exe:
        return False, "Spotube-AppImage wurde nicht gefunden."
    try:
        platform_compat.start_detached([exe])
        log.info("Spotube wird gestartet: %s", exe)
        return True, "Spotube wurde geoeffnet."
    except OSError as exc:
        return False, f"Spotube konnte nicht gestartet werden: {exc}"


def _registry_app_path_keys() -> List[str]:
    keys: List[str] = []
    try:
        import winreg
    except ImportError:
        return keys
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(
                hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths"
            ) as root:
                index = 0
                while True:
                    try:
                        keys.append(winreg.EnumKey(root, index))
                        index += 1
                    except OSError:
                        break
        except OSError:
            continue
    return keys


def installed_app_names() -> List[str]:
    """Cacht verfuegbare App-Namen fuer Fuzzy-Matching."""
    global _installed_names_cache
    if _installed_names_cache is not None:
        return _installed_names_cache
    names = set()
    if platform_compat.IS_LINUX:
        for entry in platform_compat.desktop_entries():
            names.add(entry.name)
            names.add(os.path.splitext(entry.desktop_id)[0])
        # Aufgabe N: dieselbe Liste wie list_installed (Flatpak/AppImage).
        try:
            from jarvis.tools import daily_tools

            for app in daily_tools.installed_apps():
                if app.name:
                    names.add(app.name)
                if app.desktop_id:
                    names.add(os.path.splitext(app.desktop_id)[0])
        except Exception:
            pass
        _installed_names_cache = sorted(n for n in names if n)
        return _installed_names_cache
    for shortcut in _get_start_menu_shortcuts():
        names.add(os.path.splitext(os.path.basename(shortcut))[0])
    for key in _registry_app_path_keys():
        names.add(os.path.splitext(key)[0])
    for name, _app_id in _get_start_apps():
        names.add(name)
    _installed_names_cache = sorted(n for n in names if n)
    return _installed_names_cache


def _best_fuzzy_match(query: str) -> Optional[str]:
    query = query.strip()
    if len(query) < 3:
        return None
    matches = difflib.get_close_matches(query, installed_app_names(), n=1, cutoff=0.72)
    return matches[0] if matches else None


_HELPER_SUFFIXES = (
    "-sandbox", "-zygote", "-renderer", "-gpu-process", "-utility",
    "-crashpad", "-helper", "-child", "-worker", "-daemon", "-broker",
)


def _clean_process_name(stem: str) -> str:
    """Bereinigt Prozessnamen fuer Anzeige/Fensterfokus.

    Linux kuerzt ``comm`` auf 15 Zeichen und Wrapper-/Helferprozesse heissen
    z.B. ``brave-browser-s`` (abgeschnittenes ``-sandbox``/``-stable``).
    Fuer den Fokus brauchen wir den echten App-Namen, nicht den Helfer.
    """
    low = os.path.splitext(str(stem or "").strip().lower())[0]
    changed = True
    while changed and low:
        changed = False
        for suffix in _HELPER_SUFFIXES:
            if low.endswith(suffix) and len(low) > len(suffix) + 1:
                low = low[: -len(suffix)]
                changed = True
        # Abgeschnittene Helfernamen wie "brave-browser-s" -> "brave-browser".
        if low.endswith("-s") and len(low) > 3:
            low = low[:-2]
            changed = True
    return low


def _process_display_rank(stem: str, pname: str, query: str):
    """Sortierschluessel: exakte/kanonische Namen vor Helferprozessen."""
    clean = _clean_process_name(stem)
    if stem == query or pname == query:
        exact = 0
    elif clean == query:
        exact = 1
    else:
        exact = 2
    helper = 0 if clean == stem else 1
    relation = 0
    if exact == 2:
        relation = 1 if (clean.startswith(query) or query.startswith(clean)) else 2
    return (exact, helper, abs(len(clean) - len(query)), relation, len(clean))


def _match_processes(query: str):
    try:
        import psutil
    except ImportError:
        return [], None

    q = canonicalize_query(query)
    if not q:
        return [], None
    if q == "spotify" and spotube_running():
        q = "spotube"
    targets = {}
    best_display = None
    best_rank = None
    for proc in psutil.process_iter(["pid", "name"]):
        pname = (proc.info.get("name") or "").lower()
        if not pname:
            continue
        stem = os.path.splitext(pname)[0]
        clean = _clean_process_name(stem)
        if q == "spotube" and clean != "spotube":
            # AppImage-Wrapper nicht mitzaehlen (sonst zwei PIDs).
            continue
        hit = (stem == q or pname == q or clean == q
               or (len(q) >= 4 and (q in stem or q in clean)))
        if not hit:
            continue
        if is_critical_process(pname):
            continue
        targets[proc.pid] = proc
        rank = _process_display_rank(stem, pname, q)
        if best_rank is None or rank < best_rank:
            best_rank = rank
            best_display = clean or stem
    return list(targets.values()), best_display


def _focus_candidates(name: str, query: str, display: Optional[str]) -> List[str]:
    """Saubere Fenster-Suchtitel fuer eine bereits laufende App."""
    candidates: List[str] = []
    seen = set()

    def add(value: str) -> None:
        text = str(value or "").strip()
        text = re.sub(r"[/\\]+", " ", text).strip()
        key = normalize_query(text)
        if text and len(key) >= 2 and key not in seen:
            seen.add(key)
            candidates.append(text)

    add(query)
    if display:
        add(display)
        add(_clean_process_name(display))
    add(normalize_query(name))
    for variant in _alias_variants(query):
        add(variant)
        add(_clean_process_name(variant))
    # "brave-browser" -> zusaetzlich "brave" (Fensterklasse/Kurztitel).
    for current in list(candidates):
        low = current.lower()
        for sep in ("-", " "):
            if sep in low:
                head = low.split(sep, 1)[0].strip()
                if len(head) >= 3:
                    add(head)
    # Desktop-Eintrag liefert oft den echten Fenster-/App-Namen (z.B.
    # "Brave Web Browser") auch wenn der Prozess anders heisst.
    try:
        entries = platform_compat.find_desktop_entries(query)
    except Exception:
        entries = []
    for entry in entries[:4]:
        entry_id = os.path.splitext(os.path.basename(entry.desktop_id))[0]
        haystack = normalize_query(f"{entry.name} {entry_id}")
        if query and (query in haystack or normalize_query(entry_id) == query):
            add(entry_id)
            add(entry.name)
    return candidates[:10]


def _focus_window(title_fragment: str) -> bool:
    if platform_compat.IS_LINUX:
        ok, _message = platform_compat.focus_window(title_fragment)
        return ok
    try:
        import pygetwindow as gw
        fragment = (title_fragment or "").lower()
        for window in gw.getAllWindows():
            title = (window.title or "").lower()
            if fragment and fragment in title:
                window.activate()
                return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------
def _get_exe_index() -> dict:
    """Durchsucht Programm-Ordner EINMALIG und cacht {name: pfad}."""
    global _exe_index_cache
    if _exe_index_cache is not None:
        return _exe_index_cache
    index: dict = {}
    for root_base in SCAN_ROOTS:
        if not root_base or not os.path.isdir(root_base):
            continue
        base_depth = root_base.rstrip("\\").count("\\")
        for root, dirs, files in os.walk(root_base):
            current_depth = root.rstrip("\\").count("\\") - base_depth
            if current_depth >= 3:
                dirs[:] = []
                continue
            for file in files:
                if file.lower().endswith(".exe"):
                    stem = os.path.splitext(file)[0].lower()
                    index.setdefault(stem, os.path.join(root, file))
                    compact = stem.replace(" ", "")
                    index.setdefault(compact, os.path.join(root, file))
    _exe_index_cache = index
    return index


def _scan_registry_app_paths(name: str) -> Optional[str]:
    try:
        import winreg
    except ImportError:
        return None
    candidates = [name, f"{name}.exe"]
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for candidate in candidates:
            try:
                with winreg.OpenKey(
                    hive,
                    r"Software\Microsoft\Windows\CurrentVersion\App Paths\{}".format(candidate),
                ) as key:
                    value, _type = winreg.QueryValueEx(key, None)
                    path = os.path.expandvars(str(value).strip().strip('"'))
                    if os.path.isfile(path):
                        return path
            except OSError:
                continue
    return None


def _find_executable(name: str) -> Optional[str]:
    lowered = name.lower().strip()
    if platform_compat.IS_LINUX:
        found = platform_compat.find_executable(lowered)
        if found:
            return found
        entries = platform_compat.find_desktop_entries(lowered)
        for entry in entries:
            command = platform_compat.desktop_entry_command(entry)
            if not command:
                continue
            first = shutil.which(command[0]) or command[0]
            if os.path.isfile(first):
                return first
        return None
    exe = shutil.which(lowered) or shutil.which(f"{lowered}.exe")
    if exe:
        return exe

    reg = _scan_registry_app_paths(lowered)
    if reg:
        return reg

    for shortcut in _get_start_menu_shortcuts():
        stem = os.path.splitext(os.path.basename(shortcut))[0].lower()
        if stem == lowered or lowered in stem:
            return shortcut

    index = _get_exe_index()
    hit = index.get(lowered) or index.get(lowered.replace(" ", ""))
    if hit:
        return hit
    return None


# ---------------------------------------------------------------------
# Apps, die bewusst IM Browser geoeffnet werden (nicht als Desktop-/Store-App).
WEB_FIRST_APPS = {
    "tiktok": "https://www.tiktok.com/foryou",
}


def open_app(name: str) -> Tuple[bool, str]:
    name = str(name or "").strip().strip('"')
    if not name:
        return False, "Kein Programmname angegeben."

    # Web-first Apps immer im Browser oeffnen.
    key = normalize_query(name)
    for alias, url in WEB_FIRST_APPS.items():
        if key == alias or alias in key:
            return open_url(url)

    if platform_compat.IS_LINUX:
        return _open_app_linux(name)

    expanded = os.path.expandvars(os.path.expanduser(name))
    if os.path.exists(expanded):
        running, _display = _match_processes(os.path.basename(expanded))
        if running:
            return True, f"{os.path.splitext(os.path.basename(expanded))[0]} ist bereits geöffnet."
        try:
            os.startfile(expanded)  # noqa: S606
            return True, f"{os.path.basename(expanded)} wurde gestartet."
        except OSError as exc:
            log.warning("open_app Pfad fehlgeschlagen: %s", exc)

    query = canonicalize_query(name)

    # Windows-Einstellungen direkt ueber ms-settings: oeffnen.
    if query in ("settings", "einstellungen", "systemeinstellungen"):
        try:
            os.startfile("ms-settings:")  # noqa: S606
            return True, "Die Windows-Einstellungen wurden geöffnet."
        except OSError as exc:
            log.warning("ms-settings fehlgeschlagen: %s", exc)

    running, display = _match_processes(query)
    if running:
        focused = _focus_window(display or query)
        pretty = (display or query).capitalize()
        if focused:
            return True, f"{pretty} ist bereits geöffnet - ich habe es nach vorn geholt."
        return True, f"{pretty} ist bereits geöffnet."

    try:
        os.startfile(name)  # loest auch registrierte Apps wie 'notepad' auf
        return True, f"{query} wurde geöffnet."
    except OSError:
        pass

    resolved = _find_executable(query)
    if not resolved:
        fuzzy = _best_fuzzy_match(query)
        if fuzzy and fuzzy.lower() != query:
            resolved = _find_executable(fuzzy)
            if resolved:
                query = fuzzy
    if not resolved:
        # Alle Alias-Varianten durchprobieren (z.B. Calculator -> Rechner).
        for variant in _alias_variants(query):
            if variant == query:
                continue
            resolved = _find_executable(variant)
            if resolved:
                query = variant
                break
    if not resolved:
        # Store-/System-Apps (Rechner, Fotos, Kalender, ...) als letzte Stufe.
        for variant in _alias_variants(query):
            if _open_start_app(variant):
                return True, f"{variant} wurde geöffnet."
            fuzzy_start = _best_fuzzy_match(variant)
            if fuzzy_start and fuzzy_start != variant and _open_start_app(fuzzy_start):
                return True, f"{fuzzy_start} wurde geöffnet."
        # Aufgabe N: dieselbe Liste wie list_installed (Startmenue/Registry/winget).
        try:
            from jarvis.tools import daily_tools

            ok_inst, msg_inst = daily_tools.launch_installed(name)
            if ok_inst:
                return True, msg_inst
        except Exception:
            pass
        return False, (
            f"Programm '{name}' wurde nicht gefunden. "
            "Ist es installiert? Versuche den vollen Namen oder den Pfad."
        )
    try:
        if resolved.lower().endswith(".lnk"):
            os.startfile(resolved)  # noqa: S606
        else:
            subprocess.Popen(
                [resolved], close_fds=True,
                env=platform_compat.gui_env(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )  # noqa: S603
        return True, f"{query} wurde geöffnet."
    except OSError as exc:
        return False, f"Fehler beim Starten von '{name}': {exc}"


_KNOWN_EXE_PATHS = {
    "shutdowntimerclassic.exe": [
        r"C:\Program Files (x86)\Lukas Langrock\Shutdown Timer Classic\ShutdownTimerClassic.exe",
        r"C:\Program Files\Lukas Langrock\Shutdown Timer Classic\ShutdownTimerClassic.exe",
    ],
}

_EXE_SEARCH_ROOTS = (
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs"),
    os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs"),
)


def _find_exe_by_name(basis: str) -> Optional[str]:
    """Sucht eine EXE mit GENAU diesem Namen in gängigen Programmordnern.

    Nur oberflächliche Suche (max. 3 Ebenen, Namensgleichheit) - damit
    "start_program program=X" nicht in einem fremden Programm landet.
    """
    basis = (basis or "").strip().lower()
    if not basis or len(basis) > 120 or "/" in basis or "\\" in basis:
        return None
    for root in _EXE_SEARCH_ROOTS:
        if not os.path.isdir(root):
            continue
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                depth = dirpath.replace(root, "").count(os.sep)
                if depth >= 3:
                    dirnames[:] = []
                    continue
                for fn in filenames:
                    if fn.lower() == basis:
                        return os.path.join(dirpath, fn)
        except OSError:
            continue
    return None


def start_program(program: str, arguments: str = "") -> Tuple[bool, str]:
    """Startet ein Programm MIT Kommandozeilen-Argumenten (z.B. Shutdown Timer).

    'program' darf ein voller Pfad oder ein bekannter Name sein; fehlende
    Pfade werden in bekannten Installationsordnern gesucht.
    """
    name = str(program or "").strip().strip('"')
    if not name:
        return False, "Kein Programm angegeben."
    arg_str = str(arguments or "").strip()
    if platform_compat.IS_LINUX:
        return _start_program_linux(name, arg_str)

    kandidat = ""
    expanded = os.path.expandvars(os.path.expanduser(name))
    if os.path.isfile(expanded):
        kandidat = expanded
    else:
        # Nur den EINEN bekannten Pfad nehmen, der zum angefragten
        # Namen passt - vorher startete die Schleife einfach das erste
        # gefundene EXE (falsches Programm!).
        basis = os.path.basename(expanded).lower()
        for pfad in _KNOWN_EXE_PATHS.get(basis, []):
            if os.path.isfile(pfad):
                kandidat = pfad
                break
        if not kandidat:
            which = shutil.which(name) or shutil.which(basis)
            if which:
                kandidat = which
        if not kandidat:
            kandidat = _find_exe_by_name(basis) or ""
    if not kandidat:
        return False, (
            f"'{name}' wurde nicht gefunden. Installationspfad pruefen oder "
            "das Programm mit vollem Pfad angeben.")

    try:
        cmd = [kandidat] + (arg_str.split() if arg_str else [])
        subprocess.Popen(  # noqa: S603
            cmd,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
            close_fds=True,
            env=platform_compat.gui_env(),
        )
        suffix = f" (Argumente: {arg_str})" if arg_str else ""
        return True, f"{os.path.splitext(os.path.basename(kandidat))[0]} gestartet{suffix}."
    except OSError as exc:
        return False, f"Start fehlgeschlagen: {exc}"


def _start_program_linux(name: str, arguments: str) -> Tuple[bool, str]:
    """Startet ein Programm mit Argumenten unter Linux."""
    expanded = os.path.expandvars(os.path.expanduser(name))
    candidate = ""
    if os.path.isfile(expanded):
        candidate = expanded
    else:
        candidate = platform_compat.find_executable(name) or ""
        if not candidate:
            for entry in platform_compat.find_desktop_entries(name):
                command = platform_compat.desktop_entry_command(entry)
                if not command:
                    continue
                candidate = shutil.which(command[0]) or command[0]
                if candidate:
                    break
    if not candidate:
        return False, (
            f"'{name}' wurde nicht gefunden. Installationspfad pruefen oder "
            "das Programm mit vollem Pfad angeben.")
    try:
        command = [candidate] + (shlex.split(arguments) if arguments else [])
        platform_compat.start_detached(command)
        suffix = f" (Argumente: {arguments})" if arguments else ""
        return True, f"{os.path.basename(candidate)} gestartet{suffix}."
    except OSError as exc:
        return False, f"Start fehlgeschlagen: {exc}"


def _open_app_linux(name: str) -> Tuple[bool, str]:
    """Programmstart unter Linux (Nobara/Fedora, CachyOS/Arch)."""
    expanded = os.path.expandvars(os.path.expanduser(name))
    if os.path.exists(expanded):
        running, _display = _match_processes(os.path.basename(expanded))
        if running:
            return True, f"{os.path.splitext(os.path.basename(expanded))[0]} ist bereits geöffnet."
        try:
            platform_compat.open_path(expanded)
            return True, f"{os.path.basename(expanded)} wurde gestartet."
        except OSError as exc:
            log.warning("open_app Pfad fehlgeschlagen: %s", exc)

    query = canonicalize_query(name)

    # "Spotify" -> Spotube (AppImage), solange Spotube verfuegbar ist.
    if query == "spotify" and spotube_available():
        if spotube_running():
            for fragment in ("Spotube", "spotify"):
                focused, _focus_msg = platform_compat.focus_window(fragment)
                if focused:
                    return True, "Spotube ist bereits geöffnet - ich habe es nach vorn geholt."
            return False, (
                "Spotube ist bereits geöffnet, konnte aber nicht in den Vordergrund "
                "geholt werden."
            )
        return launch_spotube()

    # Dateimanager: "Explorer" heisst unter KDE Dolphin, unter GNOME Dateien.
    # launch_by_name("explorer") findet sonst nichts.
    if query == "explorer":
        try:
            platform_compat.open_path(os.path.expanduser("~"))
            return True, "Der Dateimanager wurde geöffnet."
        except OSError as exc:
            log.warning("Dateimanager konnte nicht geoeffnet werden: %s", exc)

    # Systemeinstellungen der Desktop-Umgebung (KDE: systemsettings).
    if query in ("settings", "einstellungen", "systemeinstellungen",
                 "windows einstellungen"):
        command = platform_compat.system_settings_command()
        if command:
            try:
                platform_compat.start_detached(command)
                return True, "Die Systemeinstellungen wurden geöffnet."
            except OSError as exc:
                log.warning("Systemeinstellungen fehlgeschlagen: %s", exc)

    running, display = _match_processes(query)
    if running:
        pretty = (display or query).capitalize()
        for fragment in _focus_candidates(name, query, display):
            focused, _focus_msg = platform_compat.focus_window(fragment)
            if focused:
                return True, f"{pretty} ist bereits geöffnet - ich habe es nach vorn geholt."
        return False, (
            f"{pretty} ist bereits geöffnet, konnte aber nicht in den Vordergrund "
            "geholt werden."
        )

    variants = [query] + [v for v in _alias_variants(query) if v != query]
    for variant in variants:
        ok, message = platform_compat.launch_by_name(variant)
        if ok:
            return True, message
        fuzzy = _best_fuzzy_match(variant)
        if fuzzy and fuzzy != variant:
            ok, message = platform_compat.launch_by_name(fuzzy)
            if ok:
                return True, message
    # Aufgabe N: dieselbe Liste wie list_installed (Flatpak/AppImage) nutzen.
    try:
        from jarvis.tools import daily_tools

        ok, message = daily_tools.launch_installed(name)
        if ok:
            return True, message
    except Exception:
        pass
    return False, (
        f"Programm '{name}' wurde nicht gefunden. "
        "Ist es installiert? Versuche den vollen Namen oder den Pfad."
    )


def cancel_shutdown() -> Tuple[bool, str]:
    """Bricht einen geplanten Herunterfahren-Countdown ab.

    Windows: ``shutdown /a``, Linux: ``shutdown -c``.
    """
    if platform_compat.IS_LINUX:
        return platform_compat.cancel_scheduled_shutdown()
    try:
        result = subprocess.run(  # noqa: S603
            ["shutdown.exe", "/a"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode == 0:
            return True, "Geplantes Herunterfahren wurde abgebrochen."
        return False, ("Es laeuft gerade kein geplanter Shutdown, "
                       "der sich abbrechen liese.")
    except Exception as exc:
        return False, f"Abbrechen fehlgeschlagen: {exc}"


def close_app_confirmation(args: dict) -> str:
    """Konkrete Bestaetigung fuer close_app: Name + PID(s) anzeigen."""
    name = str((args or {}).get("name") or "").strip()
    targets, display = _match_processes(name)
    label = display or canonicalize_query(name) or name
    if not targets:
        return (
            f"Kein laufendes Programm '{name}' gefunden. Es wird nichts beendet."
        )
    lines = "\n".join(
        f"- {label} (PID {proc.pid})" for proc in targets[:20]
    )
    if len(targets) > 1:
        return (
            f"Mehrere Prozesse passen zu '{name}':\n{lines}\n"
            "Es wird nichts beendet. Bitte die konkrete PID fuer kill_process waehlen."
        )
    return f"Programm '{label}' (PID {targets[0].pid}) wirklich beenden?"


def close_app(name: str) -> Tuple[bool, str]:
    name = str(name or "").strip()
    if not name:
        return False, "Kein Programmname angegeben."

    targets, display = _match_processes(name)
    if not targets:
        return False, f"Laufendes Programm '{name}' wurde nicht gefunden."

    if len(targets) > 1:
        listing = "\n".join(
            f"- {display or canonicalize_query(name)} (PID {proc.pid})"
            for proc in targets[:20]
        )
        return False, (
            f"Mehrere Prozesse passen zu '{name}':\n{listing}\n"
            "Es wurde nichts beendet. Bitte die gewuenschte PID nennen "
            "(Tool kill_process mit PID und Prozessname)."
        )

    proc = targets[0]
    try:
        proc.terminate()
    except Exception as exc:
        return False, (
            f"'{display or canonicalize_query(name)}' (PID {proc.pid}) konnte nicht "
            f"beendet werden: {exc}. Es wurde kein Force-Kill versucht."
        )
    try:
        import psutil
        _gone, alive = psutil.wait_procs([proc], timeout=3)
    except ImportError:
        alive = []
    time.sleep(0.2)
    label = display or canonicalize_query(name)
    if not alive:
        return True, f"'{label}' (PID {proc.pid}) wurde geschlossen."
    return False, (
        f"'{label}' (PID {proc.pid}) hat das Abbruchsignal erhalten, laeuft aber "
        "noch. Kein Force-Kill; bitte in der Prozessliste pruefen."
    )



def _normalize_browser_name(browser: str) -> str:
    """Browser-Angabe ('Brave', 'im Chrome', 'Firefox') vereinheitlichen."""
    text = re.sub(r"\s+", " ", str(browser or "").strip().lower())
    text = re.sub(r"^(?:im|in|auf|mit|per)\s+(?:dem\s+|der\s+)?", "", text).strip()
    if text in ("", "browser", "standard", "standardbrowser", "standard browser",
                "standard-browser", "default", "web", "internet"):
        return ""
    for key in ("brave", "chrome", "chromium", "firefox", "edge",
                "opera", "vivaldi"):
        if key in text:
            return key
    return ""


def open_url(url: str, browser: str = "") -> Tuple[bool, str]:
    """Oeffnet eine Webseite. Mit 'browser' gezielt in genau diesem Browser."""
    url = str(url or "").strip()
    if not url:
        return False, "Keine Adresse angegeben."
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url.lstrip("/")
    bname = _normalize_browser_name(browser)
    if bname:
        try:
            from jarvis.tools import media

            if media._open_in_browser(url, bname):
                label = media._BROWSER_LABELS.get(bname, bname.capitalize())
                return True, f"Webseite {url} wurde in {label} geöffnet."
            label = media._BROWSER_LABELS.get(bname, bname.capitalize())
            return False, (
                f"Browser '{label}' ist nicht installiert oder konnte nicht "
                "gestartet werden. Ich habe keinen anderen Browser geoeffnet."
            )
        except Exception as exc:
            log.warning("Oeffnen in %s fehlgeschlagen: %s", bname, exc)
            return False, f"Webseite konnte nicht in '{browser}' geoeffnet werden: {exc}"
    try:
        if platform_compat.IS_LINUX:
            platform_compat.open_uri(url)
        elif not webbrowser.open(url):
            raise OSError("kein Standard-Browser")
        return True, f"Webseite {url} wurde geöffnet."
    except Exception as exc:
        return False, f"Webseite konnte nicht geöffnet werden: {exc}"


# Ordner, in denen eine genannte Datei fast immer liegt. Das Modell kennt
# den echten Speicherort nicht und raet beim Pfad - statt mit "nicht
# gefunden" abzubrechen, wird hier nach dem Dateinamen gesucht.
# Englische UND deutsche Namen: Linux (KDE mit deutscher Locale) legt
# "Dokumente"/"Schreibtisch" an, Windows "Documents"/"Desktop".
_SEARCH_DIRS = ("", "Documents", "Dokumente", "Desktop", "Schreibtisch",
                "Downloads")
_SEARCH_SKIP = {"venv", "node_modules", "__pycache__", "AppData", "build",
                "dist", "site-packages", ".git", "Models", ".cache", ".local",
                ".config", ".mozilla", ".steam", ".var", ".cargo", ".rustup",
                "snap", "flatpak"}
_SEARCH_DEPTH = 3
_SEARCH_MAX_DIRS = 1500


def _search_roots() -> list[str]:
    home = os.path.expanduser("~")
    roots = [os.getcwd()]
    for name in _SEARCH_DIRS:
        folder = os.path.join(home, name) if name else home
        if os.path.isdir(folder) and folder not in roots:
            roots.append(folder)
    return roots


def _find_by_name(filename: str) -> list[str]:
    """Sucht Datei oder Ordner exakt am Namen (Arbeitsordner, Home, Desktop, Downloads)."""
    target = filename.lower()
    hits: list[str] = []
    visited = 0
    for root in _search_roots():
        base_depth = root.rstrip(os.sep).count(os.sep)
        for current, dirnames, filenames in os.walk(root):
            visited += 1
            if visited > _SEARCH_MAX_DIRS or len(hits) >= 5:
                return hits
            if current.count(os.sep) - base_depth >= _SEARCH_DEPTH:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames
                           if not d.startswith(".") and d not in _SEARCH_SKIP]
            for entry in list(filenames) + list(dirnames):
                if entry.lower() == target:
                    hit = os.path.join(current, entry)
                    # Mehrere Suchwurzeln koennen denselben Ordner abdecken.
                    if hit not in hits:
                        hits.append(hit)
                    if len(hits) >= 5:
                        return hits
    return hits


def _normalize_entry_name(name: str) -> str:
    """Normalisiert Datei-/Ordnernamen fuer den Aehnlichkeitsvergleich."""
    return re.sub(r"[\s_\-]+", " ", str(name or "").casefold()).strip()


def _fuzzy_find_by_name(filename: str, parent_dir: str = "") -> list[str]:
    """Findet bei exaktem Fehlschlag einen eindeutig aehnlichen Eintrag.

    Bevorzugt den genannten Elternordner (z. B. Desktop, wenn das Modell
    ``~/Desktop/PC Optimization`` geraten hat). Gibt nur bei klarem besten
    Treffer etwas zurueck - bei aehnlich guten Kandidaten wird nichts
    geoeffnet, damit Jarvis nicht die falsche Datei aufmacht.
    """
    target = _normalize_entry_name(filename)
    if len(target) < 3:
        return []
    candidates: list[tuple[float, str]] = []
    seen: set[str] = set()

    def collect(folder: str) -> None:
        try:
            entries = os.listdir(folder)
        except OSError:
            return
        for entry in entries:
            if entry.startswith(".") or entry in _SEARCH_SKIP:
                continue
            entry_path = os.path.join(folder, entry)
            if entry_path in seen:
                continue
            seen.add(entry_path)
            score = difflib.SequenceMatcher(
                None, target, _normalize_entry_name(entry)
            ).ratio()
            if score >= 0.82:
                candidates.append((score, entry_path))

    if parent_dir and os.path.isdir(parent_dir):
        collect(parent_dir)
    if not candidates:
        for root in _search_roots():
            base_depth = root.rstrip(os.sep).count(os.sep)
            visited = 0
            for current, dirnames, _filenames in os.walk(root):
                visited += 1
                if visited > _SEARCH_MAX_DIRS:
                    break
                if current.count(os.sep) - base_depth >= _SEARCH_DEPTH:
                    dirnames[:] = []
                dirnames[:] = [d for d in dirnames
                               if not d.startswith(".") and d not in _SEARCH_SKIP]
                collect(current)
    if not candidates:
        return []
    candidates.sort(key=lambda item: (-item[0], len(item[1]), item[1]))
    best_score, best_path = candidates[0]
    for score, other_path in candidates[1:]:
        # Zweiter fast gleich guter Treffer -> lieber nachfragen statt raten.
        if score >= best_score - 0.04 and other_path != best_path:
            return []
    return [best_path]


def open_path(path: str) -> Tuple[bool, str]:
    raw = str(path or "").strip().strip('"')
    if not raw:
        return False, "Kein Pfad angegeben."
    # URL -> Browser statt "Datei nicht gefunden".
    low_raw = raw.lower()
    if re.match(r"^(?:https?://|www\.)", low_raw):
        return open_url(raw)
    # Reiner Programmname (z.B. 'spotify', 'Freebuff') -> open_app.
    if ("/" not in raw and "\\" not in raw and not raw.startswith("~")
            and "." not in raw and len(raw.split()) <= 4):
        entries = []
        if platform_compat.IS_LINUX:
            try:
                entries = platform_compat.find_desktop_entries(raw)
            except Exception:
                entries = []
        if entries:
            return open_app(raw)
        # Bekannter App-Alias (Spotify & Co.), aber keine Datei dieses Namens?
        try:
            alias_key = canonicalize_query(raw)
            known_apps = set()
            for canon, variants in APP_ALIASES.items():
                known_apps.add(normalize_query(canon))
                known_apps.update(normalize_query(v) for v in variants)
            if alias_key in known_apps and not _find_by_name(raw):
                return open_app(raw)
        except Exception:
            pass
    path = os.path.expandvars(os.path.expanduser(raw))
    path = os.path.abspath(path)
    if is_credential_path(path):
        return False, (
            "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus "
            "Sicherheitsgruenden nicht geoeffnet werden."
        )
    if not os.path.exists(path):
        # Kein Berechtigungsproblem, sondern meist ein geratener Pfad:
        # erst exakt nach Datei-/Ordnernamen suchen, dann eindeutig aehnlich.
        name = os.path.basename(path.rstrip("\\/"))
        hits = _find_by_name(name) if name else []
        if not hits and name:
            hits = _fuzzy_find_by_name(name, os.path.dirname(path))
        if len(hits) == 1:
            path = hits[0]
            if is_credential_path(path):
                return False, (
                    "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus "
                    "Sicherheitsgruenden nicht geoeffnet werden."
                )
        elif len(hits) > 1:
            liste = "\n".join(f"- {hit}" for hit in hits)
            return False, (
                f"Mehrere Eintraege namens '{name}' gefunden:\n{liste}\n"
                "Bitte den gemeinten Pfad nennen."
            )
        else:
            return False, (
                f"Weder Datei noch Ordner '{name}' gefunden (kein Berechtigungsproblem). "
                "Ich habe im Arbeitsordner, in Dokumente, Desktop und Downloads "
                "gesucht und nichts Passendes gefunden. Es wurde nichts geoeffnet. "
                "Nenne den genauen Namen oder den vollen Pfad."
            )
    try:
        if os.path.isdir(path):
            platform_compat.open_path(path)
            return True, f"Ordner {path} wurde geöffnet."
        platform_compat.open_path(path)
        return True, f"{os.path.basename(path)} wurde geöffnet."
    except OSError as exc:
        return False, f"Konnte '{path}' nicht öffnen: {exc}"
