"""Programme, Ordner und Webseiten oeffnen/schliessen (nur Windows).

Inklusive Fuzzy-Matching: gesprochene Namen wie 'Watsapp' werden auf das
installierte 'WhatsApp' abgebildet; laufende Programme werden erkannt und
nicht doppelt gestartet.
"""
from __future__ import annotations

import difflib
import os
import re
import shutil
import subprocess
import time
import webbrowser
from typing import List, Optional, Tuple

from jarvis.tools.safety import is_critical_process, is_credential_path
from jarvis.utils.logger import log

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

APP_ALIASES = {
    "whatsapp": ["whatsapp", "watsapp", "wasap", "vasap", "wahsap", "whats app", "watssap"],
    "chrome": ["chrome", "google chrome", "chrom"],
    "edge": ["edge", "microsoft edge", "etsch"],
    "firefox": ["firefox", "fire fox", "feuerfuchs"],
    "spotify": ["spotify", "spotifi", "spotyfy"],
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


def _match_processes(query: str):
    try:
        import psutil
    except ImportError:
        return [], None

    q = canonicalize_query(query)
    if not q:
        return [], None
    targets = {}
    display = None
    for proc in psutil.process_iter(["pid", "name"]):
        pname = (proc.info.get("name") or "").lower()
        if not pname:
            continue
        stem = os.path.splitext(pname)[0]
        hit = stem == q or pname == q or (len(q) >= 4 and q in stem)
        if not hit:
            continue
        if is_critical_process(pname):
            continue
        targets[proc.pid] = proc
        if display is None:
            display = stem
    return list(targets.values()), display


def _focus_window(title_fragment: str) -> bool:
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
        )
        suffix = f" (Argumente: {arg_str})" if arg_str else ""
        return True, f"{os.path.splitext(os.path.basename(kandidat))[0]} gestartet{suffix}."
    except OSError as exc:
        return False, f"Start fehlgeschlagen: {exc}"


def cancel_shutdown() -> Tuple[bool, str]:
    """Bricht einen geplanten Windows-Herunterfahren-Countdown ab (shutdown /a)."""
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
        "noch. Kein Force-Kill; bitte im Task-Manager pruefen."
    )



def open_url(url: str) -> Tuple[bool, str]:
    url = str(url or "").strip()
    if not url:
        return False, "Keine Adresse angegeben."
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url.lstrip("/")
    try:
        webbrowser.open(url)
        return True, f"Webseite {url} wurde geöffnet."
    except Exception as exc:
        return False, f"Webseite konnte nicht geöffnet werden: {exc}"


# Ordner, in denen eine genannte Datei fast immer liegt. Das Modell kennt
# den echten Speicherort nicht und raet beim Pfad - statt mit "nicht
# gefunden" abzubrechen, wird hier nach dem Dateinamen gesucht.
_SEARCH_DIRS = ("", "Documents", "Desktop", "Downloads")
_SEARCH_SKIP = {"venv", "node_modules", "__pycache__", "AppData", "build",
                "dist", "site-packages", ".git", "Models"}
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
    """Sucht eine Datei am Namen in Arbeitsordner, Dokumente, Desktop, Downloads."""
    target = filename.lower()
    hits: list[str] = []
    visited = 0
    for root in _search_roots():
        base_depth = root.rstrip("\\").count(os.sep)
        for current, dirnames, filenames in os.walk(root):
            visited += 1
            if visited > _SEARCH_MAX_DIRS or len(hits) >= 5:
                return hits
            if current.count(os.sep) - base_depth >= _SEARCH_DEPTH:
                dirnames[:] = []
            dirnames[:] = [d for d in dirnames
                           if not d.startswith(".") and d not in _SEARCH_SKIP]
            for entry in filenames:
                if entry.lower() == target:
                    hit = os.path.join(current, entry)
                    # Mehrere Suchwurzeln koennen denselben Ordner abdecken.
                    if hit not in hits:
                        hits.append(hit)
                    if len(hits) >= 5:
                        return hits
    return hits


def open_path(path: str) -> Tuple[bool, str]:
    raw = str(path or "").strip().strip('"')
    if not raw:
        return False, "Kein Pfad angegeben."
    path = os.path.expandvars(os.path.expanduser(raw))
    path = os.path.abspath(path)
    if is_credential_path(path):
        return False, (
            "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus "
            "Sicherheitsgruenden nicht geoeffnet werden."
        )
    if not os.path.exists(path):
        # Kein Berechtigungsproblem, sondern meist ein geratener Pfad:
        # nach dem Dateinamen suchen und bei eindeutigem Treffer oeffnen.
        name = os.path.basename(path.rstrip("\\"))
        hits = _find_by_name(name) if name else []
        if len(hits) == 1:
            path = hits[0]
        elif len(hits) > 1:
            liste = "\n".join(f"- {hit}" for hit in hits)
            return False, (
                f"Mehrere Dateien namens '{name}' gefunden:\n{liste}\n"
                "Bitte den gemeinten Pfad nennen."
            )
        else:
            return False, (
                f"Datei '{name}' existiert nicht (kein Berechtigungsproblem). "
                "Ich habe im Arbeitsordner, in Dokumente, Desktop und Downloads "
                "gesucht und nichts gefunden. Es wurde nichts geoeffnet. "
                "Lege die Datei zuerst an (write_file) oder nenne den vollen Pfad."
            )
    try:
        if os.path.isdir(path):
            os.startfile(path)  # noqa: S606
            return True, f"Ordner {path} wurde geöffnet."
        os.startfile(path)  # noqa: S606
        return True, f"{os.path.basename(path)} wurde geöffnet."
    except OSError as exc:
        return False, f"Konnte '{path}' nicht öffnen: {exc}"
