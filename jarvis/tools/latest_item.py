"""Universelle Suche nach dem neuesten Element (Datei ODER Ordner).

Findet z.B. 'den letzten Screenshot', 'die neueste Datei in Downloads' oder
'den zuletzt erstellten Ordner auf dem Desktop' und oeffnet es mit der
Standard-App bzw. im Explorer.

Drei Suchquellen (neuester Treffer gewinnt):
1. Gedaechtnis: wo Jarvis Dateien/Ordner verschoben oder erstellt hat.
2. Standard-Benutzerordner + vom Nutzer hinzugefuegte Suchordner
   ("merke dir den Ordner D:\\Stuff") - beide REKURSIV bis Tiefe 3.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Dict, List, Optional, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

APP_DIR = data_dir()
LOCATIONS_FILE = os.path.join(APP_DIR, "search_locations.json")
MEMORY_FILE = os.path.join(APP_DIR, "item_memory.json")
MEMORY_LIMIT = 200          # maximal gemerkte Eintraege
MAX_DEPTH = 3               # rekursive Suchtiefe unter dem Basisordner
MAX_ENTRIES_PER_BASE = 4000  # Schutz vor Riesen-Ordnern
OPEN_SCAN_SECONDS = 4.0

_MEM_LOCK = threading.Lock()

CATEGORY_EXTENSIONS = {
    "screenshot": [".png", ".jpg", ".jpeg"],
    "bild": [".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"],
    "foto": [".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"],
    "clip": [".mp4", ".mkv", ".avi", ".mov", ".webm"],
    "video": [".mp4", ".mkv", ".avi", ".mov", ".webm"],
    "musik": [".mp3", ".wav", ".flac", ".m4a"],
    "audio": [".mp3", ".wav", ".flac", ".m4a"],
    "text": [".txt", ".md", ".rtf"],
    "pdf": [".pdf"],
    "zip": [".zip", ".rar", ".7z"],
    "code": [".py", ".js", ".ts", ".html", ".css", ".json", ".java", ".cs", ".cpp"],
}

# Ordnernamen je Sprache/Plattform. Linux (KDE/GNOME mit deutscher Locale)
# legt "Schreibtisch", "Bilder", "Dokumente", "Musik" an; Windows nutzt
# englische Namen (bzw. OneDrive-Unterordner). Nicht vorhandene Eintraege
# werden beim Suchen einfach uebersprungen.
LOCATION_ALIASES = {
    "desktop": ("Desktop", "Schreibtisch", os.path.join("OneDrive", "Desktop")),
    "schreibtisch": ("Schreibtisch", "Desktop", os.path.join("OneDrive", "Desktop")),
    "downloads": ("Downloads",),
    "download": ("Downloads",),
    "bilder": ("Pictures", "Bilder", os.path.join("OneDrive", "Bilder"),
               os.path.join("OneDrive", "Pictures")),
    "pictures": ("Pictures", "Bilder"),
    "dokumente": ("Documents", "Dokumente", os.path.join("OneDrive", "Dokumente"),
                  os.path.join("OneDrive", "Documents")),
    "documents": ("Documents", "Dokumente"),
    "videos": ("Videos",),
    "musik": ("Music", "Musik"),
}

DEFAULT_SEARCH_ORDER = ("desktop", "downloads", "bilder", "dokumente", "videos")

_MEDAL_KEYS = ("medal", "clip", "clips", "thumbnail", "thumbnails",
               "aufnahme", "aufnahmen")


def _medal_dirs() -> List[str]:
    """Medal-Ordner (Clips + Thumbnails), die tatsaechlich existieren."""
    from jarvis.config.settings import medal_available, medal_clips_dir, medal_thumbnails_dir
    if not medal_available():
        return []
    return [d for d in (medal_clips_dir(), medal_thumbnails_dir())
            if os.path.isdir(d)]


# ----------------------------------------------------------------------
# Gedaechtnis + benutzerdefinierte Suchordner (JSON im APPDATA\Jarvis)
# ----------------------------------------------------------------------
def _load_json(path: str, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def _save_json(path: str, data) -> None:
    tmp = path + ".tmp"
    try:
        os.makedirs(APP_DIR, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError) as exc:
        log.warning("Konnte '%s' nicht speichern: %s", path, exc)
        try:
            os.remove(tmp)
        except OSError:
            pass


def remember_item(name: str, path: str) -> None:
    """Merkt sich, wo Jarvis eine Datei/einen Ordner erstellt/verschoben hat."""
    entry = {
        "name": str(name or "").strip(),
        "path": str(path or ""),
        "ts": time.time(),
    }
    if not entry["name"] or not entry["path"]:
        return
    with _MEM_LOCK:
        mem = [m for m in _load_json(MEMORY_FILE, [])
               if isinstance(m, dict) and m.get("path") != entry["path"]]
        mem.append(entry)
        mem.sort(key=lambda m: m.get("ts", 0), reverse=True)
        _save_json(MEMORY_FILE, mem[:MEMORY_LIMIT])


def forget_item(path: str) -> None:
    """Entfernt einen Eintrag aus dem Gedaechtnis (z.B. nach Loeschen)."""
    with _MEM_LOCK:
        mem = [m for m in _load_json(MEMORY_FILE, [])
               if isinstance(m, dict) and m.get("path") != str(path)]
        _save_json(MEMORY_FILE, mem)


def add_location(raw_path: str) -> Tuple[bool, str]:
    """Fuegt einen benutzerdefinierten Suchordner dauerhaft hinzu."""
    path = os.path.abspath(os.path.expandvars(
        os.path.expanduser(str(raw_path or "").strip().strip('"'))))
    if not os.path.isdir(path):
        return False, f"Ordner nicht gefunden: {path}"
    locs = _load_json(LOCATIONS_FILE, [])
    if not isinstance(locs, list):
        locs = []
    if path.lower() in (str(p).lower() for p in locs):
        return True, f"Ordner '{path}' wird bereits durchsucht."
    locs.append(path)
    _save_json(LOCATIONS_FILE, locs)
    return True, f"Ok - ich durchsuche jetzt auch '{path}'."


def remove_location(raw_path: str) -> Tuple[bool, str]:
    path = os.path.abspath(os.path.expandvars(
        os.path.expanduser(str(raw_path or "").strip().strip('"'))))
    locs = _load_json(LOCATIONS_FILE, [])
    kept = [p for p in locs if str(p).lower() != path.lower()]
    if len(kept) == len(locs):
        return False, f"'{path}' war nicht in meiner Suchliste."
    _save_json(LOCATIONS_FILE, kept)
    return True, f"Ok - '{path}' wird nicht mehr durchsucht."


def list_locations() -> Tuple[bool, str]:
    locs = list(_custom_locations())
    if not locs:
        return True, ("Ich durchsuche nur die Standard-Ordner "
                      "(Desktop, Downloads, Bilder, Dokumente, Videos).")
    return True, "Zusaetzliche Suchordner:\n" + "\n".join(f"- {p}" for p in locs)


def _custom_locations() -> List[str]:
    return [p for p in _load_json(LOCATIONS_FILE, [])
            if isinstance(p, str) and os.path.isdir(p)]


def _location_dirs(location: str) -> List[str]:
    """Moegliche Basisverzeichnisse zu einer Ortsangabe (oder Standardfolge)."""
    key = str(location or "").strip().lower()
    home = os.path.expanduser("~")
    if key:
        # Konkreter Pfad (enthaltet / oder ~) hat Vorrang vor Aliasnamen -
        # sonst wuerde z.B. '/home/x/Videos/projekt' im Standard-Videos-Ordner
        # landen statt im genannten Ordner.
        raw_loc = str(location).strip().strip('"')
        candidate = os.path.expandvars(os.path.expanduser(raw_loc))
        looks_like_path = (os.sep in raw_loc or "/" in raw_loc
                           or "\\" in raw_loc or raw_loc.startswith("~")
                           or os.path.isabs(candidate))
        if looks_like_path and os.path.isdir(candidate):
            return [candidate]
        # Medal-Ordner zuerst (Clips/Thumbnails/Aufnahmen).
        if any(m in key for m in _MEDAL_KEYS):
            medal = _medal_dirs()
            if medal:
                return medal
        for alias, subdirs in LOCATION_ALIASES.items():
            if key in alias or alias in key:
                return [
                    d for d in (os.path.join(home, sd) for sd in subdirs)
                    if os.path.isdir(d)
                ]
        if os.path.isdir(candidate):
            return [candidate]
    ordered: List[str] = []
    # Medal-Ordner haben Vorrang bei der automatischen Suche.
    for p in _medal_dirs():
        ordered.append(p)
    for alias in DEFAULT_SEARCH_ORDER:
        for sd in LOCATION_ALIASES[alias]:
            p = os.path.join(home, sd)
            if p not in ordered and os.path.isdir(p):
                ordered.append(p)
    for p in _custom_locations():
        if p not in ordered:
            ordered.append(p)
    return ordered


_SKIP_DIRS = {"appdata", "$recycle.bin", "system volume information",
              "node_modules", "__pycache__", ".git", "venv"}


def _walk_error(err) -> None:
    log.warning("Ordner nicht durchsuchbar: %s", err)


def _iter_entries(base: str, want_folders: bool, want_files: bool,
                  extensions: Optional[List[str]],
                  deadline: Optional[float] = None):
    """Liefert (pfad, ist_ordner, mtime) - top-level + bis MAX_DEPTH tief."""
    count = 0
    for root, dirs, files in os.walk(base, onerror=_walk_error):
        if deadline is not None and time.monotonic() > deadline:
            return
        rel_depth = len(os.path.relpath(root, base).split(os.sep))
        if root != base and (rel_depth - 1) >= MAX_DEPTH:
            dirs[:] = []
        dirs[:] = [d for d in dirs
                   if not d.startswith(".") and d.lower() not in _SKIP_DIRS]
        for name in (dirs if want_folders else []):
            if deadline is not None and time.monotonic() > deadline:
                return
            full = os.path.join(root, name)
            try:
                yield full, True, os.path.getmtime(full)
            except OSError:
                continue
            count += 1
            if count >= MAX_ENTRIES_PER_BASE:
                return
        for name in (files if want_files else []):
            if deadline is not None and time.monotonic() > deadline:
                return
            if name.startswith((".", "~$")):
                continue
            if extensions and \
                    os.path.splitext(name)[1].lower() not in extensions:
                continue
            full = os.path.join(root, name)
            try:
                yield full, False, os.path.getmtime(full)
            except OSError:
                continue
            count += 1
            if count >= MAX_ENTRIES_PER_BASE:
                return


def get_latest_item(item_type: str = "beides", location: str = "",
                    category: str = "") -> Tuple[bool, str]:
    """Findet das neueste Element (Datei oder Ordner) und oeffnet es.

    item_type: 'datei', 'ordner' oder 'beides'.  location: Desktop,
    Downloads, Bilder, Dokumente, Videos oder ein konkreter Pfad.
    category: screenshot/bild/foto/video/musik/text/pdf/zip/code -
    filtert Dateiendungen.  Wurde nichts gefunden, werden der Reihe nach
    alle Benutzerordner durchsucht statt abzubrechen.
    """
    type_key = str(item_type or "beides").strip().lower()
    want_folders = type_key in ("ordner", "folder", "beides")
    want_files = type_key in ("datei", "file", "beides")
    if not want_folders and not want_files:
        want_folders = want_files = True

    cat_key = str(category or "").strip().lower()
    extensions = CATEGORY_EXTENSIONS.get(cat_key)

    best_path = None
    best_mtime = -1.0
    best_source = ""
    searched: List[str] = []

    # Quelle 1: Gedaechtnis (wo Jarvis Dinge erstellt/verschoben hat).
    mem = _load_json(MEMORY_FILE, [])
    if isinstance(mem, list):
        for m in mem:
            if not isinstance(m, dict):
                continue
            path, name = str(m.get("path", "")), str(m.get("name", ""))
            if not path or not os.path.exists(path):
                continue
            is_dir = os.path.isdir(path)
            if is_dir and not want_folders:
                continue
            if not is_dir:
                if not want_files:
                    continue
                if extensions and \
                        os.path.splitext(name)[1].lower() not in extensions:
                    continue
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            searched.append(f"{name} (Erinnerung)")
            ts = float(m.get("ts", 0) or 0)
            score = max(mtime, ts)
            if score > best_mtime:
                best_mtime = score
                best_path = path
                best_source = "Erinnerung"

    # Quelle 2: Standard-Ordner + eigene Suchordner, rekursiv bis Tiefe 3.
    for base in _location_dirs(location):
        searched.append(os.path.basename(base))
        for full, _is_dir, mtime in _iter_entries(base, want_folders,
                                                  want_files, extensions):
            if mtime > best_mtime:
                best_mtime = mtime
                best_path = full
                best_source = os.path.basename(base)

    if not best_path:
        where = ", ".join(searched) or "keinen gueltigen Ordner"
        return False, (
            f"Kein passendes Element gefunden (gesucht in: {where}). "
            "Nenne mir einen Ort wie Desktop oder Downloads."
        )

    kind = "Ordner" if os.path.isdir(best_path) else "Datei"
    try:
        from jarvis.utils import platform_compat

        platform_compat.open_path(best_path)
        return True, (
            f"{kind} '{os.path.basename(best_path)}' wurde geoeffnet "
            f"(gefunden in {best_source or os.path.dirname(best_path)})."
        )
    except OSError as exc:
        return False, (
            f"Gefunden ('{best_path}'), aber Oeffnen fehlgeschlagen: {exc}"
        )


# ----------------------------------------------------------------------
# Zeitbasierte Media-Suche: "oeffne den Clip von gestern um 14 uhr"
# ----------------------------------------------------------------------
import re as _re
from datetime import datetime as _dt, timedelta as _td

_WEEKDAYS = {"montag": 0, "dienstag": 1, "mittwoch": 2, "donnerstag": 3,
             "freitag": 4, "samstag": 5, "sonnabend": 5, "sonntag": 6}

_NUM_WORDS = {"ein": 1, "eine": 1, "eins": 1, "zwei": 2, "drei": 3, "vier": 4,
              "fuenf": 5, "fünf": 5, "sechs": 6, "sieben": 7, "acht": 8,
              "neun": 9, "zehn": 10, "elf": 11, "zwolf": 12, "zwölf": 12,
              "fünfzehn": 15, "funfzehn": 15, "zwanzig": 20, "dreissig": 30,
              "dreißig": 30}


def _norm_time_text(text: str) -> str:
    t = (text or "").lower().strip()
    for a, b in (("ä", "a"), ("ö", "o"), ("ü", "u"), ("ß", "ss")):
        t = t.replace(a, b)
    return t


def _to_number(word: str) -> Optional[int]:
    word = _norm_time_text(word)
    if word.isdigit():
        return int(word)
    return _NUM_WORDS.get(word)


def parse_time_hint(text: str) -> Optional[Dict]:
    """Versteht deutsche Zeitangaben und liefert {'start','end','label'}.

    Unterstuetzt: 'gerade eben', 'vor N minuten/stunden/tagen' (auch mit
    Uhrzeit: 'vor 3 tagen um 20 uhr'), 'heute', 'gestern', 'vorgestern',
    Wochentage ('am freitag'), 'um HH uhr', 'HH:MM uhr' sowie Datum
    'am 23.8.'.
    """
    raw = _norm_time_text(text)
    if not raw:
        return None
    now = _dt.now()
    label = raw

    # --- Uhrzeit extrahieren ("um 14 uhr", "14:30", "9 uhr 30") ---
    clock = None
    date_match = _re.search(r"(?:am|vom)\s*(\d{1,2})\.\s*(\d{1,2})\.?", raw)

    def _overlaps_date(m) -> bool:
        if not date_match:
            return False
        return not (m.end() <= date_match.start() or m.start() >= date_match.end())

    m = _re.search(r"(\d{1,2})[:.](\d{2})\s*uhr", raw)
    if m and not _overlaps_date(m):
        clock = (int(m.group(1)), int(m.group(2)))
    else:
        clock_re = _re.compile(r"(?:um\s+)?(\d{1,2})(?:\s*(?:uhr|:|\.)\s*)"
                               r"(?:\s*(?:und)?\s*(\d{1,2}))?")
        pos = 0
        while True:
            m = clock_re.search(raw, pos)
            if not m:
                break
            if _overlaps_date(m):
                pos = max(m.end(), m.start() + 1)
                continue
            minute = int(m.group(2)) if m.group(2) else 0
            clock = (int(m.group(1)), minute)
            break
        if clock is None and _re.search(r"\bum\b|\buhr\b", raw):
            m2 = _re.search(r"(\d{1,2})", raw)
            if m2 and not _overlaps_date(m2):
                clock = (int(m2.group(1)), 0)
    if clock and (clock[0] > 23 or clock[1] > 59):
        clock = None

    # --- "gerade eben" / "jetzt" ---
    if clock is None and _re.search(
            r"gerade eben|\b(jetzt|sofort|eben|gerade)\b", raw):
        return {"start": now - _td(minutes=45), "end": now,
                "label": "gerade eben", "mode": "range"}

    # --- Tagesoffset bestimmen ---
    day_offset = None
    day_label = ""

    # "vor N minuten/stunden" -> relativer Zeitraum (ohne Tagesbezug)
    m = _re.search(r"vor\s+(\d+|\w+)\s*"
                   r"(minuten?|min|stunden?|std|h)\b", raw)
    if m:
        n = _to_number(m.group(1))
        if n is not None:
            seconds = {"min": 60, "minute": 60, "minuten": 60,
                       "stunde": 3600, "stunden": 3600, "std": 3600,
                       "h": 3600}
            delta = seconds.get(m.group(2), 3600) * n
            return {"start": now - _td(seconds=delta), "end": now,
                    "label": f"letzte {n} {m.group(2)}", "mode": "range"}

    # "vor N tagen"
    m = _re.search(r"vor\s+(\d+|\w+)\s*tagen?\b", raw)
    if m:
        n = _to_number(m.group(1))
        if n is not None:
            day_offset, day_label = -n, f"vor {n} tagen"

    if day_offset is None:
        if "vorgestern" in raw:
            day_offset, day_label = -2, "vorgestern"
        elif "gestern" in raw:
            day_offset, day_label = -1, "gestern"
        elif "heute" in raw:
            day_offset, day_label = 0, "heute"
        else:
            for name, idx in _WEEKDAYS.items():
                if _re.search(rf"\b{name}\b", raw):
                    delta_days = (now.weekday() - idx) % 7
                    if delta_days == 0:
                        delta_days = 7
                    day_offset, day_label = -delta_days, name
                    break
            else:
                mdate = _re.search(r"(?:am|vom)\s*(\d{1,2})\.\s*(\d{1,2})\.?", raw)
                if mdate:
                    try:
                        d = now.replace(month=int(mdate.group(2)),
                                        day=int(mdate.group(1)),
                                        hour=0, minute=0)
                        if d > now:
                            d = d.replace(year=d.year - 1)
                        day_offset = (d.date() - now.date()).days
                        day_label = f"{mdate.group(1)}.{mdate.group(2)}."
                    except ValueError:
                        pass

    if clock is None and day_offset is None:
        return None

    base_day = now + _td(days=day_offset or 0)
    if clock is None:
        start = base_day.replace(hour=0, minute=0, second=0, microsecond=0)
        end = start + _td(days=1)
        return {"start": start, "end": end, "label": day_label or label,
                "mode": "range"}
    hour, minute = clock
    center = base_day.replace(hour=hour, minute=minute,
                              second=0, microsecond=0)
    when = f"{day_label + ' ' if day_label else ''}{hour:02d}:{minute:02d} Uhr"
    return {"start": center - _td(minutes=45), "end": center + _td(minutes=45),
            "label": when, "mode": "point"}


def open_media_at(kategorie: str = "", zeit: str = "") -> Tuple[bool, str]:
    """Oeffnet einen Clip/Screenshot nach Kategorie und Zeitangabe.

    kategorie: clip/video/screenshot/bild/foto (leer = alles Media).
    zeit: deutscher Zeitausdruck wie 'gestern', 'heute um 14 uhr',
    'vor 10 minuten', 'am freitag'. Ohne Zeit = neueste Datei.
    """
    cat_key = str(kategorie or "").strip().lower()
    extensions = CATEGORY_EXTENSIONS.get(cat_key)
    if extensions is None:
        extensions = sorted({e for k in ("clip", "video", "screenshot", "bild")
                             for e in CATEGORY_EXTENSIONS[k]})

    hint = parse_time_hint(zeit)
    best_path = None
    best_mtime = -1.0
    searched: List[str] = []

    bases = list(_medal_dirs())          # Medal zuerst!
    home = os.path.expanduser("~")
    for alias in ("videos", "bilder", "desktop", "downloads"):
        for sd in LOCATION_ALIASES[alias]:
            p = os.path.join(home, sd)
            if os.path.isdir(p) and p not in bases:
                bases.append(p)

    deadline = time.monotonic() + OPEN_SCAN_SECONDS

    for base in bases:
        searched.append(os.path.basename(base))
        for full, _is_dir, mtime in _iter_entries(base, False, True, extensions,
                                                  deadline=deadline):
            if hint is not None:
                if not (hint["start"].timestamp() <= mtime <= hint["end"].timestamp()):
                    continue
            if mtime > best_mtime:
                best_mtime = mtime
                best_path = full

    if not best_path:
        where = ", ".join(searched) or "keinen Ordner"
        wenn = f" aus der Zeit '{hint['label']}'" if hint else ""
        return False, (f"Ich habe keinen passenden Clip oder Screenshot"
                       f"{wenn} gefunden (gesucht in: {where}).")

    when = hint["label"] if hint else \
        _dt.fromtimestamp(best_mtime).strftime("am %d.%m. um %H:%M")
    try:
        from jarvis.utils import platform_compat

        platform_compat.open_path(best_path)
        nice = _dt.fromtimestamp(best_mtime).strftime("%H:%M")
        return True, (
            f"'{os.path.basename(best_path)}' ({when}, gespeichert {nice}) "
            "wird geoeffnet.")
    except OSError as exc:
        return False, (f"Gefunden ('{best_path}'), aber Oeffnen "
                       f"fehlgeschlagen: {exc}")
