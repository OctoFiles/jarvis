"""Datei-Tools: Lesen, Erstellen und Bearbeiten von Textdateien.

Erlaubt sind zwei Bereiche:

* das Arbeitsverzeichnis (Standard: %USERPROFILE%\\JarvisWorkspace) und
* die eigenen Benutzerordner Dokumente, Desktop, Downloads, Bilder, Musik
  und Videos.

Alles andere (Windows, Program Files, AppData, andere Benutzer) bleibt
gesperrt - dort haben Werkzeuge eines Assistenten nichts zu suchen. Damit
funktioniert "erstelle mir eine Datei in meinen Dokumenten", ohne dass
dafuer Rechte am ganzen System noetig waeren.

Erlaubt sind gelaeufige Textformate (.txt, .json, .py, .md, .csv, .log,
.xml, .yaml, .yml, .html, .css, .js, .ini, .cfg); .bat/.ps1/.exe bleiben
wegen Ausfuehrungsrisiko aussen vor.
"""
from __future__ import annotations

import datetime
import fnmatch
import hashlib
import os
import re
import shutil
import time
import zipfile
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

from jarvis.config.settings import Settings, workspace_dir as _workspace_dir
from jarvis.tools import latest_item
from jarvis.tools.safety import is_credential_path

ALLOWED_EXTENSIONS = {
    ".txt", ".json", ".py", ".md", ".csv", ".log", ".xml",
    ".yaml", ".yml", ".html", ".css", ".js", ".ini", ".cfg",
}
MAX_READ_CHARS = 6000

# Eigene Benutzerordner, in denen ein Assistent arbeiten darf. Bewusst nur
# diese sechs - kein AppData, kein Windows, kein Program Files.
PROFILE_FOLDERS = ("Documents", "Desktop", "Downloads", "Pictures",
                   "Music", "Videos")

# Linux (KDE/GNOME mit deutscher Locale) legt Benutzerordner lokalisiert an.
_LOCALIZED_PROFILE_FOLDERS = {
    "Documents": ("Dokumente",),
    "Desktop": ("Schreibtisch",),
    "Pictures": ("Bilder",),
    "Music": ("Musik",),
}
_XDG_PROFILE_KEYS = {
    "Documents": "documents", "Desktop": "desktop", "Downloads": "download",
    "Pictures": "pictures", "Music": "music", "Videos": "videos",
}

# Deutsche Alltagsnamen -> echter Windows-Benutzerordner. So funktioniert
# "liste Dateien in Dokumente" ohne dass das Modell den vollen Pfad kennt.
_PROFILE_ALIASES = {
    "dokumente": "Documents", "dokument": "Documents", "documents": "Documents",
    "desktop": "Desktop", "schreibtisch": "Desktop",
    "downloads": "Downloads", "download": "Downloads",
    "bilder": "Pictures", "bild": "Pictures", "pictures": "Pictures",
    "fotos": "Pictures",
    "musik": "Music", "music": "Music",
    "videos": "Videos", "video": "Videos",
}


def _xdg_user_dir(canonical: str) -> Optional[str]:
    """Eigenen Benutzerordner aus ~/.config/user-dirs.dirs lesen (XDG)."""
    key = _XDG_PROFILE_KEYS.get(canonical)
    if not key:
        return None
    cfg_home = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config")
    wanted = f"XDG_{key.upper()}_DIR="
    try:
        with open(os.path.join(cfg_home, "user-dirs.dirs"), "r",
                  encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line.startswith(wanted):
                    continue
                value = line[len(wanted):].strip().strip('"')
                if value.startswith("$HOME"):
                    value = os.path.expanduser("~") + value[5:]
                if value and os.path.isabs(value):
                    return value
    except OSError:
        pass
    return None


def _profile_dir(canonical: str) -> Path:
    """Echter Benutzerordner zu 'Documents'/'Desktop'/... (sprachabhaengig)."""
    home = Path(os.path.expanduser("~"))
    candidates: List[str] = []
    xdg = _xdg_user_dir(canonical)
    if xdg:
        candidates.append(xdg)
    candidates.append(str(home / canonical))
    for localized in _LOCALIZED_PROFILE_FOLDERS.get(canonical, ()):
        candidates.append(str(home / localized))
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            return Path(candidate)
    return home / canonical


def _expand_profile_alias(raw: str) -> str:
    """Ersetzt 'Dokumente' / 'Downloads' usw. durch den echten Benutzerordner."""
    text = str(raw or "").strip().strip('"')
    if not text:
        return text
    low = text.lower()
    for suffix in (" ordner", " verzeichnis", " folder"):
        if low.endswith(suffix):
            text = text[: -len(suffix)].strip()
            low = text.lower()
            break
    if low in _PROFILE_ALIASES:
        return str(_profile_dir(_PROFILE_ALIASES[low]))
    parts = Path(text).parts
    if parts and parts[0].lower() in _PROFILE_ALIASES:
        return str(_profile_dir(_PROFILE_ALIASES[parts[0].lower()])
                   / Path(*parts[1:]))
    return text


def _prepare_path_text(raw: str) -> str:
    """Pfadtext aufbereiten: Alias, ~, Umgebungsvariablen, Windows-Schreibweise."""
    text = str(raw or "").strip().strip('"')
    if not text:
        return text
    text = _expand_profile_alias(text)
    if os.name != "nt":
        # Windows-Laufwerkspfad (C:/...) ist unter Linux kein gueltiger Pfad -
        # nicht versehentlich relativ zum Workspace aufloesen.
        if re.match(r"^[A-Za-z]:[\\/]", text):
            text = "/" + text
        low = text.lower()
        for var, target in (
            ("%userprofile%", "~"), ("%homepath%", "~"),
            ("%appdata%", "~/AppData/Roaming"),
            ("%localappdata%", "~/AppData/Local"),
        ):
            if low.startswith(var):
                text = target + text[len(var):]
                break
        if "\\" in text:
            text = text.replace("\\", "/")
    text = os.path.expandvars(os.path.expanduser(text))
    if os.name != "nt":
        # "~/Documents/x" soll auch auf deutsch lokalisierten Systemen
        # (~/Dokumente/x) funktionieren - und umgekehrt.
        home = os.path.expanduser("~").rstrip("/")
        prefix = home + "/"
        if text.startswith(prefix):
            head, _, tail = text[len(prefix):].partition("/")
            canonical = None
            for canon, localized in _LOCALIZED_PROFILE_FOLDERS.items():
                if head == canon or head in localized:
                    canonical = canon
                    break
            if canonical is not None:
                folder = _profile_dir(canonical)
                if folder.name != head and folder.is_dir():
                    text = str(folder) + ("/" + tail if tail else "")
    return text


def workspace_dir() -> Path:
    return Path(_workspace_dir())


def allowed_roots() -> list[Path]:
    """Alle Ordner, in denen gelesen/geschrieben werden darf."""
    roots: list[Path] = []
    try:
        roots.append(workspace_dir().resolve())
    except OSError:
        pass
    for name in PROFILE_FOLDERS:
        folder = _profile_dir(name)
        try:
            resolved = folder.resolve()
        except OSError:
            continue
        if resolved.is_dir() and resolved not in roots:
            roots.append(resolved)
    return roots


def _inside_allowed(resolved: Path) -> bool:
    return any(resolved == root or root in resolved.parents
               for root in allowed_roots())


def resolve_path(raw_path: str) -> Path:
    """Loest einen Pfad innerhalb der erlaubten Ordner auf (Safety-Gate)."""
    raw = str(raw_path or "").strip().strip('"')
    if not raw:
        raise ValueError("Leerer Pfad.")
    expanded = _prepare_path_text(raw)
    candidate = Path(expanded)
    workspace = workspace_dir().resolve()
    if not candidate.is_absolute():
        candidate = workspace / candidate
    resolved = candidate.resolve()
    if not _inside_allowed(resolved):
        raise ValueError(
            f"Zugriff verweigert: '{raw}' liegt ausserhalb der erlaubten Ordner "
            "(Arbeitsordner, Dokumente, Desktop, Downloads, Bilder, Musik, "
            "Videos). Das ist keine fehlende Systemberechtigung - bitte einen "
            "dieser Ordner nennen."
        )
    if is_credential_path(str(resolved)):
        raise ValueError(
            "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus "
            "Sicherheitsgruenden weder gelesen noch veraendert werden."
        )
    if resolved.suffix.lower() not in ALLOWED_EXTENSIONS:
        raise ValueError(
            f"Dateityp '{resolved.suffix or '?'}' ist nicht erlaubt. "
            f"Erlaubt: {', '.join(sorted(ALLOWED_EXTENSIONS))}"
        )
    return resolved


def resolve_existing_path(raw_path: str) -> Path:
    """Loest einen Pfad fuer reine Existenz-/Lesezwecke auf (Safety-Gate).

    Wie ``resolve_path`` (nur erlaubte Ordner, keine Anmeldedaten), aber ohne
    die Lese-/Schreib-Endungsallowlist. Fuer Tools, die Dokumente (PDF, DOCX,
    XLSX) oder Ordner nur pruefen/lesen duerfen, ohne sie zu veraendern.
    """
    raw = str(raw_path or "").strip().strip('"')
    if not raw:
        raise ValueError("Leerer Pfad.")
    expanded = _prepare_path_text(raw)
    candidate = Path(expanded)
    workspace = workspace_dir().resolve()
    if not candidate.is_absolute():
        candidate = workspace / candidate
    resolved = candidate.resolve()
    if not _inside_allowed(resolved):
        raise ValueError(
            f"Zugriff verweigert: '{raw}' liegt ausserhalb der erlaubten Ordner "
            "(Arbeitsordner, Dokumente, Desktop, Downloads, Bilder, Musik, "
            "Videos). Das ist keine fehlende Systemberechtigung - bitte einen "
            "dieser Ordner nennen."
        )
    if is_credential_path(str(resolved)):
        raise ValueError(
            "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus "
            "Sicherheitsgruenden weder gelesen noch veraendert werden."
        )
    return resolved


# Rekursive Suche: harte Obergrenzen, damit eine Anfrage nie minutenlang
# haengt oder eine riesige Tool-Antwort den naechsten LLM-Prompt aufblaeht.
LIST_MAX_RESULTS = 250
SEARCH_MAX_RESULTS = 60
LIST_MAX_CHARS = 12000
SEARCH_MAX_SECONDS = 8.0
ZIP_MAX_ENTRIES = 1000
ZIP_MAX_TOTAL_SIZE = 200_000_000  # 200 MB entpackte Groesse pro Archiv
HASH_MAX_BYTES = 100_000_000        # 100 MB max. pro Datei (Hash-Vergleich)
REPORT_THRESHOLD = 25               # ab dieser Trefferzahl wird ein Bericht geschrieben
REPORT_FILE_NAME = "Suchbericht.md"

# Ordner, die beim rekursiven Durchlaufen nichts zur Dateisuche beitragen,
# aber sehr viele Eintraege enthalten (und teils gesperrt sind).
_SKIP_DIR_NAMES = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".pytest_cache",
    "venv", ".venv", "site-packages", "appdata", "$recycle.bin",
    "system volume information",
}

# Sensible Zusatzkatalog fuer die Dateisuche: Ordner, die offensichtlich
# Passwort-/Secret-Speicher enthalten. Beim rekursiven Durchlaufen werden sie
# nicht betreten (Sicherheitsauftrag: sensible Pfade frueh ausschliessen).
_SEARCH_SENSITIVE_DIR_NAMES = {
    "passwords", "passwort", "passwortordner", "credentials",
    "credential", "secrets", "secret", "tokens", "token", "keyring",
}

# Dateiendungen, deren Inhalt bei content=True durchsucht wird. Alles andere
# (PDF, EXE, Bilder ...) wird nur ueber den Dateinamen gefunden.
_TEXT_SEARCH_EXTENSIONS = ALLOWED_EXTENSIONS | {".ps1", ".bat", ".cmd", ".toml", ".rst", ".sql"}


def _human_size(size: int) -> str:
    try:
        value = float(max(0, int(size)))
    except (TypeError, ValueError):
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} GB"


def _display_path(path: Path) -> str:
    """Kurzer, lesbarer Pfad (Workspace relativ, sonst ~\\...)."""
    for root in allowed_roots():
        try:
            return str(path.relative_to(root))
        except ValueError:
            pass
    try:
        return "~" + os.sep + str(path.relative_to(Path(os.path.expanduser("~"))))
    except ValueError:
        return str(path)


def _resolve_list_roots(raw_path: str, searching: bool) -> Tuple[list[Path], str]:
    """Loest den Suchordner auf - ohne die Endungs-Beschraenkung von resolve_path.

    ``list_files``/``search_files`` duerfen ALLE Dateitypen auflisten (PDF,
    Bilder, Videos ...). Schreibende Tools bleiben weiter auf Textformate
    beschraenkt. Ohne Pfad wird der Workspace bzw. bei einer Suche der ganze
    erlaubte Benutzerbereich (Dokumente, Desktop, Downloads ...) durchsucht.
    """
    base = workspace_dir().resolve()
    raw_requested = str(raw_path or "").strip().strip('"')
    if not raw_requested:
        roots = allowed_roots() if searching else [base]
        if len(roots) == 1:
            scope = str(roots[0])
        else:
            scope = ", ".join(root.name for root in roots)
        return roots, scope
    requested = _prepare_path_text(raw_requested)
    expanded = requested
    home = Path(os.path.expanduser("~")).resolve()
    candidate = Path(expanded)
    if not candidate.is_absolute():
        candidate = base / candidate
    resolved = candidate.resolve()
    # "~" / Benutzerordner: bewusst nur die erlaubten Unterordner scannen,
    # nicht das komplette Profil inkl. AppData.
    if resolved == home:
        return allowed_roots(), str(home)
    if not _inside_allowed(resolved):
        raise ValueError(
            f"Zugriff verweigert: '{requested}' liegt ausserhalb der erlaubten "
            "Ordner (Arbeitsordner, Dokumente, Desktop, Downloads, Bilder, "
            "Musik, Videos). Das ist keine fehlende Systemberechtigung - bitte "
            "einen dieser Ordner nennen."
        )
    if is_credential_path(str(resolved)):
        raise ValueError(
            f"Zugriff verweigert: '{requested}' liegt in einem Bereich mit "
            "Passwoertern oder Anmeldedaten (Sicherheitsrichtlinie)."
        )
    if not resolved.exists():
        raise ValueError(f"Ordner oder Datei nicht gefunden: {resolved}")
    return [resolved], str(resolved)


def _matches_query(path: Path, query: str) -> bool:
    """True, wenn Dateiname/Pfad zur Suchanfrage passt (UND-Verknuepfung)."""
    text = str(path).lower()
    name = path.name.lower()
    q = (query or "").strip().lower()
    if not q:
        return True
    # Glob ("*.pdf", "rechnung*") direkt auf den Dateinamen anwenden.
    if any(ch in q for ch in "*?[]"):
        return fnmatch.fnmatch(name, q) or fnmatch.fnmatch(text, f"*{q}*")
    tokens = [t for t in re.split(r"[\s,;]+", q) if t]
    return all(tok in text for tok in tokens)


def _iter_files(root: Path, deadline: float) -> Iterable[Path]:
    """Rekursiver Datei-Durchlauf mit Ordner-Pruning und Zeitbudget."""
    if root.is_file():
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(
        root, topdown=True, onerror=lambda _exc: None, followlinks=False
    ):
        if time.monotonic() > deadline:
            return
        dirnames[:] = [
            d for d in dirnames
            if d.lower() not in _SKIP_DIR_NAMES
            and d.lower() not in _SEARCH_SENSITIVE_DIR_NAMES
        ]
        for name in filenames:
            yield Path(dirpath) / name


def _is_sensitive_path(path: Path) -> bool:
    """True, wenn der Pfad als sensibel eingestuft wird (fail-closed bei Fehlern)."""
    try:
        return bool(is_credential_path(str(path)))
    except Exception:
        # Fail-closed: unklassifizierbare Pfade werden nicht durchsucht/geöffnet.
        return True


def _content_matches(path: Path, query: str, max_bytes: int = 1_500_000) -> bool:
    """Sucht den Suchbegriff im Textinhalt (nur lesbare Textformate)."""
    try:
        if _is_sensitive_path(path):
            # Sicherheitsanforderung: gesperrte/sensible Pfade werden nie
            # geoeffnet/gelesen - nicht beim Inhaltssuchen, nicht beim Hashing.
            return False
        if path.suffix.lower() not in _TEXT_SEARCH_EXTENSIONS:
            return False
        if path.stat().st_size > max_bytes:
            return False
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return query.lower() in fh.read().lower()
    except (OSError, ValueError):
        return False


def _default_max_results() -> int:
    """Konfigurierbares Such-Ergebnislimit (Job 5.1 / AP 5.1)."""
    try:
        return max(1, int(getattr(Settings(), "search_max_results", SEARCH_MAX_RESULTS) or SEARCH_MAX_RESULTS))
    except Exception:
        return SEARCH_MAX_RESULTS


def _default_max_seconds() -> float:
    """Konfigurierbares Such-Zeitlimit pro Durchlauf in Sekunden (Job 5.1 / AP 5.1)."""
    try:
        return max(0.5, float(getattr(Settings(), "search_max_seconds", SEARCH_MAX_SECONDS) or SEARCH_MAX_SECONDS))
    except Exception:
        return SEARCH_MAX_SECONDS


def _validate_search_params(
    query: Optional[str],
    content: Optional[bool],
    max_results: Optional[int],
    ext: Optional[str],
    since: Optional[str],
    min_size: Optional[int],
    max_seconds: Optional[float],
) -> Optional[str]:
    """Such-Gate (Job 5.6 / AP 5.6): prueft Such-Eingaben vor dem Suchlauf.

    Gibt None zurueck, wenn alle Parameter gueltig sind, sonst einen
    verstaendlichen Fehlerstring. Ungueltige Werte fuehren zu einem klaren
    Fehler (Such-Gate) statt stillschweigender Ignorierung oder Filter-
    Deaktivierung.
    """
    if not isinstance(content, bool):
        return f"Ungueltiger Parameter content='{content}' (erwartet bool)."
    if max_results is not None:
        try:
            mr_val = int(max_results)
        except (TypeError, ValueError):
            return f"Ungueltig: max_results='{max_results}' (erlaubt 1..1000)."
        if isinstance(max_results, bool) or mr_val < 1 or mr_val > 1000:
            return f"Ungueltig: max_results='{max_results}' (erlaubt 1..1000)."
    ext_clean_v = str(ext or "").strip().lower().lstrip(".")
    if ext_clean_v and not all(ch.isalnum() or ch == "." for ch in ext_clean_v):
        return f"Ungueltig: Endung '{ext}' (nur Buchstaben/Ziffern/Punkte erlaubt)."
    since_clean_v = str(since or "").strip()
    if since_clean_v:
        try:
            datetime.datetime.fromisoformat(since_clean_v)
        except ValueError:
            return f"Ungueltig: Datum 'since'='{since_clean_v}' (ISO-Format erwartet, z.B. '2026-10-01')."
    try:
        min_size_v = int(min_size) if min_size is not None else 0
    except (TypeError, ValueError):
        return f"Ungueltig: min_size='{min_size}' (erwartet Ganzzahl >= 0)."
    if isinstance(min_size, bool) or min_size_v < 0:
        return f"Ungueltig: min_size='{min_size}' (nicht negativ)."
    if max_seconds is not None:
        try:
            max_seconds_v = float(max_seconds)
        except (TypeError, ValueError):
            return f"Ungueltig: max_seconds='{max_seconds}' (erwartet Zahl > 0)."
        if max_seconds_v <= 0:
            return f"Ungueltig: max_seconds='{max_seconds}' (muss > 0 sein)."
    return None


def list_workspace_files(
    path: str = "",
    query: str = "",
    content: bool = False,
    max_results: Optional[int] = None,
    ext: str = "",
    since: str = "",
    min_size: int = 0,
    max_seconds: Optional[float] = None,
) -> Tuple[bool, str]:
    """Listet Dateien rekursiv - optional gefiltert und inkl. Unterordnern.

    ``path``     Ordner (oder Datei) relativ zum Workspace, absolut oder "~".
    ``query``    Suchbegriff/Glob, z.B. "rechnung", "*.pdf", "urlaub 2026".
    ``content``  True = auch im Textinhalt suchen (langsamer).
    ``max_results`` Obergrenze der Treffer (1..1000, Standard LIST_MAX_RESULTS);
                  bei ``search_files`` kann None ueber ``search_max_results``
                  konfiguriert werden (Job 5.1).
    ``ext``      Optionale Dateierweiterung fuer die Treffer (z.B. ".pdf").
    ``since``    Optionales Datum (ISO, z.B. "2026-10-01") ab (Einschliessung).
    ``min_size`` Optionale Mindestgroesse der Dateien (Bytes).
    ``max_seconds`` Such-Zeitlimit in Sekunden; None = konfigurierbar ueber
                 ``search_max_seconds`` (Job 5.1).

    Listet wird rekursiv ueber alle Unterordner des Suchordners. Bei mehr als
    ``REPORT_THRESHOLD`` Treffern wird ein Suchbericht im Workspace gespeichert
    und stattdessen nur die kurze Referenz zurueckgegeben (Job 5.5).
    Vor dem Suchlauf wird der Such-Gate geprueft (Job 5.6 / AP 5.6); ungueltige
    Parameter fuehren zu einem klaren Fehler statt stillschweigender Ignorierung.
    """
    started = time.monotonic()
    gate_error = _validate_search_params(query, content, max_results, ext, since, min_size, max_seconds)
    if gate_error is not None:
        return False, f"Such-Gate: {gate_error}"
    max_seconds_eff = float(max_seconds if max_seconds is not None else _default_max_seconds())
    deadline = started + max_seconds_eff
    query = str(query or "").strip()
    content = bool(content)
    ext_clean = str(ext or "").strip().lower().lstrip(".")
    since_clean = str(since or "").strip()
    min_size_eff = int(min_size or 0)
    since_dt: Optional[datetime.datetime] = None
    if since_clean:
        try:
            since_dt = datetime.datetime.fromisoformat(since_clean)
        except ValueError:
            since_dt = None
    try:
        limit = max(1, min(1000, int(max_results if max_results is not None else LIST_MAX_RESULTS)))
    except (TypeError, ValueError):
        limit = LIST_MAX_RESULTS
    try:
        roots, scope = _resolve_list_roots(path, searching=bool(query))
    except ValueError as exc:
        return False, str(exc)
    except OSError as exc:
        return False, f"Ordner konnte nicht aufgeloest werden: {exc}"

    hits: list[tuple[Path, int, float]] = []
    scanned = 0
    timed_out = False
    try:
        for root in roots:
            # Zeitlimit je Wurzel (Job 5.1 / AP 5.1): pro Suchlauf ab jetzt.
            root_deadline = started + max_seconds_eff
            for item in _iter_files(root, root_deadline):
                if time.monotonic() > root_deadline:
                    timed_out = True
                    break
                scanned += 1
                try:
                    if not item.is_file():
                        continue
                    name_match = _matches_query(item, query)
                    # Job 5.1: optionale Endungs-Filterung (z.B. nur .pdf).
                    if ext_clean and item.suffix.lower().lstrip(".") != ext_clean:
                        continue
                    # Dateinamen werden IMMER aufgelistet: frueher wurden
                    # Treffer wie client_secret_*.json stillschweigend
                    # verschluckt - die Suche behauptete dann "nicht
                    # gefunden", obwohl die Datei da war. Der Inhalt solcher
                    # Dateien wird weiterhin nicht gelesen (siehe
                    # _content_matches/read_file).
                    if query and content and _is_sensitive_path(item):
                        continue
                    # Inhaltssuche gilt zusaetzlich: eine Datei darf auch dann
                    # treffen, wenn der Begriff nur im Text steht (nicht im Namen).
                    if query and content:
                        if not name_match and not _content_matches(item, query):
                            continue
                    elif not name_match:
                        continue
                    stat = item.stat()
                    # Job 5.1: optionale Datums- und Größen-Filterung.
                    if since_dt is not None and datetime.datetime.fromtimestamp(stat.st_mtime) < since_dt:
                        continue
                    if int(stat.st_size) < min_size_eff:
                        continue
                    hits.append((item, int(stat.st_size), float(stat.st_mtime)))
                    if len(hits) >= limit:
                        break
                except (OSError, ValueError):
                    continue
            if len(hits) >= limit or timed_out:
                break
    except Exception as exc:
        return False, f"Ordner konnte nicht gelesen werden: {exc}"

    hits.sort(key=lambda entry: entry[2], reverse=True)
    if query and len(hits) > REPORT_THRESHOLD:
        report_path = workspace_dir().resolve() / REPORT_FILE_NAME
        if report_path.exists():
            return False, (
                f"Suchbericht existiert bereits: {REPORT_FILE_NAME} - "
                "kein Ueberschreiben."
            )
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H%M")
        report_lines = [f"# Suchbericht - Suche: '{query}'", f"Erfasst: {stamp}"]
        filter_bits = [f"max. {limit} Treffer"]
        if content:
            filter_bits.append("Inhalt")
        if ext_clean:
            filter_bits.append(f"Endung .{ext_clean}")
        if since_clean:
            filter_bits.append(f"seit {since_clean}")
        if min_size_eff:
            filter_bits.append(f"ab {min_size_eff} Byte")
        if timed_out:
            filter_bits.append(f"Zeitlimit {max_seconds_eff:.0f} s erreicht")
        report_lines.append("Filter: " + ", ".join(filter_bits) + ".")
        report_lines.append("")
        for item, size, mtime in hits:
            line = (
                f"- {_display_path(item)} ({_human_size(size)}, "
                f"{datetime.datetime.fromtimestamp(mtime).strftime('%d.%m.%Y')})"
            )
            report_lines.append(str(line).replace("\r", " ").replace("\n", " "))
        report_path.write_text("\n".join(report_lines) + "\n", encoding="utf-8")
        report_rel = report_path.relative_to(workspace_dir().resolve())
        tail = ""
        if len(hits) >= limit:
            tail = f"\nObergrenze {limit} Treffer erreicht - Suchbegriff enger fassen."
        elif timed_out:
            tail = f"\nZeitlimit {max_seconds_eff:.0f} s erreicht - Suche eingegrenzt."
        return True, (
            f"Mehr als {REPORT_THRESHOLD} Treffer fuer '{query}' - Suchbericht "
            f"gespeichert: '{report_rel}'. Kurze Referenz statt voller Liste."
            + tail
        )
    duration = time.monotonic() - started
    if not hits:
        if query:
            return True, (
                f"Keine Datei gefunden fuer '{query}' (durchsucht: {scope}, "
                f"rekursiv, {scanned} Dateien, {duration:.1f} s)."
            )
        return True, f"Ordner {scope} ist leer (rekursiv durchsucht)."

    header = (
        f"{len(hits)} Treffer fuer '{query}' (rekursiv in {scope}"
        f"{', inkl. Inhalt' if content else ''}, {duration:.1f} s):"
        if query else
        f"{len(hits)} Dateien in {scope} (rekursiv):"
    )
    lines: list[str] = []
    used = len(header)
    for item, size, mtime in hits:
        stamp = datetime.datetime.fromtimestamp(mtime).strftime("%d.%m.%Y")
        line = f"- {_display_path(item)} ({_human_size(size)}, {stamp})"
        if used + len(line) + 1 > LIST_MAX_CHARS:
            lines.append("- ... (Anzeige gekuerzt, weitere Treffer vorhanden)")
            break
        lines.append(line)
        used += len(line) + 1

    notes = []
    if len(hits) >= limit:
        notes.append(f"Obergrenze {limit} Treffer erreicht - Suchbegriff enger fassen.")
    if timed_out:
        notes.append(f"Zeitlimit {max_seconds_eff:.0f} s erreicht - Suche eingegrenzt.")
    if scanned and not timed_out and len(hits) < limit:
        notes.append(f"{scanned} Dateien geprueft.")
    suffix = ("\n" + "\n".join(notes)) if notes else ""
    return True, header + "\n" + "\n".join(lines) + suffix


def search_files(
    query: str,
    path: str = "",
    content: bool = False,
    max_results: Optional[int] = None,
    ext: str = "",
    since: str = "",
    min_size: int = 0,
    max_seconds: Optional[float] = None,
) -> Tuple[bool, str]:
    """Sucht rekursiv nach Dateien (Name/Pfad, optional Inhalt).

    Kurzform fuer das Modell: ``search_files(query="rechnung", path="Downloads")``.
    Ohne ``path`` werden alle erlaubten Benutzerordner durchsucht.

    Job 5.1 (AP 5.1): ``max_results`` - konfigurierbares Ergebnislimit ueber
    Settings ``search_max_results`` oder pro Aufruf; ``ext`` - Dateierweiterung
    (z.B. ".pdf"); ``since`` - Datum ab (ISO, z.B. "2026-10-01");
    ``min_size`` - Mindestgroesse in Bytes; ``max_seconds`` - Such-Zeitlimit.
    """
    text = str(query or "").strip()
    if not text:
        return False, "Kein Suchbegriff angegeben (z.B. query='rechnung')."
    eff_max_results = max_results if max_results is not None else _default_max_results()
    return list_workspace_files(
        path=path, query=text, content=content, max_results=eff_max_results,
        ext=ext, since=since, min_size=min_size, max_seconds=max_seconds,
    )


def read_file(path: str) -> Tuple[bool, str]:
    """Liest eine Textdatei aus dem Workspace."""
    try:
        target = resolve_path(path)
    except ValueError as exc:
        return False, str(exc)
    if not target.is_file():
        return False, f"Datei nicht gefunden: {target.name}. Nutze list_files fuer den Ueberblick."
    try:
        # Nur den sichtbaren Ausschnitt lesen (nicht die ganze Datei in den
        # Speicher laden - grosse Logs wuerden sonst RAM kosten).
        with open(target, "r", encoding="utf-8", errors="replace") as fh:
            content = fh.read(MAX_READ_CHARS + 1)
    except Exception as exc:
        return False, f"Datei konnte nicht gelesen werden: {exc}"
    note = ""
    if len(content) > MAX_READ_CHARS:
        content = content[:MAX_READ_CHARS]
        note = "\n\n[... Text gekuerzt ...]"
    try:
        header = target.relative_to(workspace_dir().resolve())
    except ValueError:
        header = target.name
    return True, f"Inhalt von '{header}':\n{content}{note}"


def write_file(path: str, content: str) -> Tuple[bool, str]:
    """Erstellt oder ueberschreibt eine Datei im Workspace."""
    try:
        target = resolve_path(path)
    except ValueError as exc:
        return False, str(exc)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        target.write_text(str(content or ""), encoding="utf-8")
        latest_item.remember_item(target.name, str(target))
        action = "ueberschrieben" if existed else "erstellt"
        size = target.stat().st_size
        return True, (
            f"Datei '{target.name}' {action} ({size} Bytes) in "
            f"{target.parent}."
        )
    except Exception as exc:
        return False, f"Datei konnte nicht geschrieben werden: {exc}"


def append_file(path: str, content: str) -> Tuple[bool, str]:
    """Haengt Text an eine bestehende Datei an (legt sie ggf. an)."""
    try:
        target = resolve_path(path)
    except ValueError as exc:
        return False, str(exc)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(str(content or ""))
        latest_item.remember_item(target.name, str(target))
        size = target.stat().st_size
        return True, f"Text an '{target.name}' angehaengt (gesamt: {size} Bytes)."
    except Exception as exc:
        return False, f"Anhaengen fehlgeschlagen: {exc}"


def replace_in_file(path: str, find: str, replace: str, all: bool = False) -> Tuple[bool, str]:
    """Ersetzt gezielt einen Text-Schnipsel in einer bestehenden Textdatei.

    ``find`` muss exakt vorkommen. Ohne ``all=True`` muss der Schnipsel genau
    einmal vorkommen (sonst ist die Stelle mehrdeutig und es wird nichts
    geaendert). Geschrieben wird atomar ueber eine temporaere Datei im selben
    Ordner, damit die Datei bei einem Fehler nicht halb kaputt bleibt.
    """
    import tempfile

    needle = str(find if find is not None else "")
    replacement = str(replace if replace is not None else "")
    if not needle:
        return False, "Der zu suchende Text (find) ist leer."
    try:
        target = resolve_path(path)
    except ValueError as exc:
        return False, str(exc)
    if not target.is_file():
        return False, f"Datei nicht gefunden: {target.name}. Nutze list_files fuer den Ueberblick."
    try:
        content = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return False, f"'{target.name}' ist keine UTF-8-Textdatei und kann nicht per Textersetzung bearbeitet werden."
    except Exception as exc:
        return False, f"Datei konnte nicht gelesen werden: {exc}"
    count = content.count(needle)
    if count == 0:
        return False, ("Text nicht gefunden in '" + target.name + "'. "
                       "Bitte den exakten Ausschnitt inkl. Leerzeichen/Zeilenumbruechen angeben.")
    if not all and count != 1:
        return False, (f"Text kommt {count}-mal in '{target.name}' vor - nicht eindeutig. "
                       "Bitte mehr Kontext angeben oder all=true setzen, um alle Stellen zu ersetzen.")
    updated = content.replace(needle, replacement) if all else content.replace(needle, replacement, 1)
    if updated == content:
        return True, f"Keine Aenderung in '{target.name}' (Text war bereits identisch)."
    temp_path = ""
    try:
        fd, temp_path = tempfile.mkstemp(prefix=".jarvis_tmp_", dir=str(target.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(updated)
        try:
            os.chmod(temp_path, target.stat().st_mode & 0o7777)
        except OSError:
            pass
        os.replace(temp_path, target)
        temp_path = ""
    except Exception as exc:
        if temp_path:
            try:
                os.remove(temp_path)
            except OSError:
                pass
        return False, f"Aenderung konnte nicht geschrieben werden: {exc}"
    latest_item.remember_item(target.name, str(target))
    replaced = count if all else 1
    return True, f"{replaced} Stelle(n) in '{target.name}' ersetzt (jetzt {target.stat().st_size} Bytes)."


def create_folder(path: str) -> Tuple[bool, str]:
    """Erstellt einen Ordner (inkl. Unterordner) im Workspace."""
    raw = str(path or "").strip().strip('"')
    if not raw:
        return False, "Leerer Pfad."
    base = workspace_dir().resolve()
    try:
        prepared = _prepare_path_text(raw)
        target = Path(prepared)
        target = target.resolve() if target.is_absolute() else (base / target).resolve()
        if not _inside_allowed(target):
            return False, (
                f"Zugriff verweigert: '{raw}' liegt ausserhalb der erlaubten Ordner "
                "(Arbeitsordner, Dokumente, Desktop, Downloads, Bilder, Musik, "
                "Videos)."
            )
        if is_credential_path(str(target)):
            return False, (
                "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus "
                "Sicherheitsgruenden nicht veraendert werden."
            )
        target.mkdir(parents=True, exist_ok=True)
        latest_item.remember_item(target.name, str(target))
        return True, f"Ordner '{_display_path(target)}' ist bereit."
    except Exception as exc:
        return False, f"Ordner konnte nicht erstellt werden: {exc}"


def _source_file(source: str) -> Tuple[Optional[Path], Optional[str]]:
    """Loest eine Quelldatei innerhalb der erlaubten Ordner auf (Safety-Gate)."""
    try:
        target = resolve_path(source)
    except ValueError as exc:
        return None, str(exc)
    except OSError as exc:
        return None, f"Quelldatei konnte nicht aufgeloest werden: {exc}"
    if not target.is_file():
        return None, f"Datei nicht gefunden: {target.name}."
    return target, None


def _target_path(destination: str) -> Tuple[Optional[Path], Optional[str]]:
    """Loest einen Zielpfad im erlaubten Bereich auf (Safety-Gate, ohne Existenz-Check)."""
    dst_raw = str(destination or "").strip().strip('"')
    if not dst_raw:
        return None, "Kein Zielpfad angegeben."
    dst = Path(_prepare_path_text(dst_raw))
    base = workspace_dir().resolve()
    dst = dst.resolve() if dst.is_absolute() else (base / dst).resolve()
    if not _inside_allowed(dst):
        return None, (
            f"Zugriff verweigert: Zielpfad '{dst_raw}' liegt ausserhalb der "
            "erlaubten Ordner (Arbeitsordner, Dokumente, Desktop, Downloads, "
            "Bilder, Musik, Videos)."
        )
    if is_credential_path(str(dst)):
        return None, (
            "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus "
            "Sicherheitsgruenden nicht veraendert werden."
        )
    if dst.suffix.lower() not in ALLOWED_EXTENSIONS:
        return None, f"Ziel-Dateityp '{dst.suffix or '?'}' ist nicht erlaubt."
    return dst, None


def copy_file(source: str, destination: str) -> Tuple[bool, str]:
    """Kopiert eine Datei in einen NEUEN Zielpfad (ohne Ueberschreiben)."""
    src, src_err = _source_file(source)
    if src_err is not None:
        return False, src_err
    dst, dst_err = _target_path(destination)
    if dst_err is not None:
        return False, dst_err
    tmp: Optional[Path] = None
    try:
        if dst.exists():
            return False, f"Zieldatei existiert bereits: {dst.name}."
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.parent / f".{dst.name}.jarvis_tmp"
        if tmp.exists():
            tmp.unlink()
        shutil.copyfile(src, tmp)
        if not tmp.is_file() or tmp.stat().st_size != src.stat().st_size:
            raise OSError("Teilkopie unvollstaendig.")
        if dst.exists():
            tmp.unlink(missing_ok=True)
            return False, f"Zieldatei existiert bereits: {dst.name}."
        os.rename(tmp, dst)
        tmp = None
        latest_item.remember_item(dst.name, str(dst))
        try:
            rel = dst.relative_to(workspace_dir().resolve())
        except ValueError:
            rel = dst.name
        return True, f"Datei '{src.name}' kopiert nach '{rel}'."
    except Exception as exc:
        if tmp is not None and tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
        return False, f"Datei konnte nicht kopiert werden: {exc}"


def rename_file(source: str, destination: str) -> Tuple[bool, str]:
    """Umbenennt eine Datei (Quell -> Ziel; Ziel darf nicht existieren)."""
    src, src_err = _source_file(source)
    if src_err is not None:
        return False, src_err
    dst, dst_err = _target_path(destination)
    if dst_err is not None:
        return False, dst_err
    try:
        if dst.exists():
            return False, f"Zieldatei existiert bereits: {dst.name}."
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        latest_item.forget_item(str(src))
        latest_item.remember_item(dst.name, str(dst))
        try:
            rel = dst.relative_to(workspace_dir().resolve())
        except ValueError:
            rel = dst.name
        return True, f"Datei '{src.name}' umbenannt nach '{rel}'."
    except Exception as exc:
        return False, f"Umbenennen fehlgeschlagen: {exc}"


def move_file(source: str, destination: str) -> Tuple[bool, str]:
    """Verschiebt/benennt eine Datei innerhalb des Workspaces um."""
    try:
        src = resolve_path(source)
        dst, dst_err = _target_path(destination)
        if dst_err is not None:
            return False, dst_err
        if not src.is_file():
            return False, f"Quelldatei nicht gefunden: {src.name}."
        if dst.exists():
            return False, f"Zieldatei existiert bereits: {dst.name}."
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        latest_item.forget_item(str(src))
        latest_item.remember_item(dst.name, str(dst))
        return True, f"'{src.name}' verschoben nach '{_display_path(dst)}'."
    except ValueError as exc:
        return False, str(exc)
    except Exception as exc:
        return False, f"Verschieben fehlgeschlagen: {exc}"


def move_to_recycle_bin(source: str) -> Tuple[bool, str]:
    """Verschiebt eine Datei in den Papierkorb (nicht endgueltig loeschbar)."""
    src, src_err = _source_file(source)
    if src_err is not None:
        return False, src_err
    from jarvis.utils import platform_compat

    if platform_compat.IS_LINUX:
        ok, message = platform_compat.trash_path(str(src))
        if ok:
            latest_item.forget_item(str(src))
        return ok, message
    try:
        import subprocess

        safe_src = str(src).replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName Microsoft.VisualBasic; "
            f"[Microsoft.VisualBasic.FileIO.FileSystem]::MoveFileToRecycleBin('{safe_src}')"
        )
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
            capture_output=True, text=True, timeout=60, check=False,
        )
        if proc.returncode != 0:
            return False, (
                f"Datei konnte nicht in den Papierkorb verschoben werden "
                f"(PowerShell-Fehler {proc.returncode}: "
                f"{(proc.stderr or proc.stdout or '').strip()[:200]})."
            )
        latest_item.forget_item(str(src))
        return True, f"Datei '{src.name}' in den Papierkorb verschoben."
    except Exception as exc:
        return False, f"Papierkorb-Verschieben fehlgeschlagen: {exc}"


def _hash_file(path: Path, max_bytes: int = HASH_MAX_BYTES) -> Optional[str]:
    """SHA-256 des Dateinamens-Inhalts (fuer Duplikaterkennung, read-only)."""
    try:
        if _is_sensitive_path(path):
            # Sensible Dateien werden nicht gehasht (Sicherheitsauftrag:
            # keine Inhaltsverarbeitung sensibler Pfade).
            return None
        if path.stat().st_size > max_bytes:
            return None
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except (OSError, ValueError):
        return None


def zip_files(paths: List[str]) -> Tuple[bool, str]:
    """Erstellt eine ZIP-Datei aus den angegebenen Dateien im Arbeitsverzeichnis."""
    files: list = []
    seen: set = set()
    for raw in paths or []:
        src, src_err = _source_file(str(raw))
        if src_err is not None:
            return False, f"Quelldatei nicht verfuegbar: {src_err}"
        key = str(src)
        if key in seen:
            continue
        seen.add(key)
        files.append(src)
    if not files:
        return False, "Keine Dateien zum Ziehen angeben."
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    target = workspace_dir().resolve() / f"jarvis_backup_{stamp}.zip"
    if target.exists():
        return False, f"Backup-Zip existiert bereits: {target.name}."
    base_w = workspace_dir().resolve()
    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            for src in files:
                arcname = str(src.relative_to(base_w)) if base_w in src.parents else src.name
                zf.write(str(src), arcname=arcname)
        size = target.stat().st_size
        return True, f"ZIP erstellt: '{target.name}' mit {len(files)} Dateien ({size} Bytes)."
    except Exception as exc:
        try:
            target.unlink()
        except OSError:
            pass
        return False, f"ZIP konnte nicht erstellt werden: {exc}"


def unzip_file(zippfad: str, zielordner: str) -> Tuple[bool, str]:
    """Entpackt eine ZIP-Datei in einen Ordner (kein Ueberschreiben, begrenzte Groesse)."""
    raw_zip = str(zippfad or "").strip().strip('"')
    if not raw_zip:
        return False, "Kein Zip-Pfad angegeben."
    zip_path = Path(_prepare_path_text(raw_zip))
    resolved_zip = zip_path.resolve() if zip_path.is_absolute() else (workspace_dir().resolve() / zip_path).resolve()
    if not _inside_allowed(resolved_zip):
        return False, f"Zugriff verweigert: Zip-Pfad '{raw_zip}' liegt ausserhalb der erlaubten Ordner."
    if is_credential_path(str(resolved_zip)):
        return False, "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus Sicherheitsgruenden nicht gelesen werden."
    if not resolved_zip.is_file():
        return False, f"Zip-Datei nicht gefunden: {resolved_zip.name}."
    raw_target = str(zielordner or "").strip().strip('"')
    if not raw_target:
        return False, "Kein Zielordner angegeben."
    base_w = workspace_dir().resolve()
    t = Path(_prepare_path_text(raw_target))
    t = t.resolve() if t.is_absolute() else (base_w / t).resolve()
    if not _inside_allowed(t):
        return False, f"Zugriff verweigert: Zielordner '{zielordner}' liegt ausserhalb der erlaubten Ordner."
    if is_credential_path(str(t)):
        return False, "Zugriff verweigert: Zielordner liegt in einem Bereich mit Passwoertern oder Anmeldedaten."
    try:
        with zipfile.ZipFile(resolved_zip, "r") as zf:
            names = zf.namelist()
            if len(names) > ZIP_MAX_ENTRIES:
                return False, f"Zip enthaelt zu viele Eintraege (max. {ZIP_MAX_ENTRIES})."
            infos = [i for i in zf.infolist() if not i.is_dir()]
            if sum(int(i.file_size) for i in infos) > ZIP_MAX_TOTAL_SIZE:
                return False, f"Entpackte Groesse des Zips uebersteigt das Limit von {ZIP_MAX_TOTAL_SIZE} Bytes."
            clean: list = []
            for info in infos:
                name = str(info.filename).replace("\\", "/").strip("/")
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if not parts:
                    continue
                if any(p == ".." for p in parts):
                    return False, f"Path Traversal im Zip erkannt: {info.filename}"
                dest = (t / Path(*parts)).resolve()
                if t != dest and t not in dest.parents:
                    return False, f"Ziel ausserhalb des Ziels: {info.filename}"
                if dest.exists():
                    return False, f"Ziel existiert bereits: {dest.name}."
                clean.append((info, dest))
            created = []
            try:
                for info, dest in clean:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out)
                    created.append(dest)
            except Exception as exc:
                for p in created:
                    try:
                        p.unlink()
                    except OSError:
                        pass
                return False, f"Entpacken fehlgeschlagen: {exc}"
        return True, f"ZIP entpackt: {len(clean)} Dateien nach '{t.name or t}'."
    except zipfile.BadZipFile as exc:
        return False, f"Zip-Datei ist beschaechtig: {exc}"
    except Exception as exc:
        return False, f"Entpacken fehlgeschlagen: {exc}"


def find_duplicates(zielordner: str, mode: str = "hash") -> Tuple[bool, str]:
    """Erkennt Duplikate in einem Ordner anhand des Inhalts-Hashs (read-only)."""
    if str(mode or "hash").strip().lower() != "hash":
        return False, f"Unbekannter Modus: {mode}. Erlaubt: 'hash'."
    raw = str(zielordner or "").strip().strip('"')
    if not raw:
        return False, "Kein Ordner angegeben."
    folder = Path(_prepare_path_text(raw))
    base_w = workspace_dir().resolve()
    f = folder.resolve() if folder.is_absolute() else (base_w / folder).resolve()
    if not _inside_allowed(f):
        return False, f"Zugriff verweigert: Ordner '{raw}' liegt ausserhalb der erlaubten Ordner."
    if is_credential_path(str(f)):
        return False, "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus Sicherheitsgruenden nicht gelesen werden."
    if not f.is_dir():
        return False, f"Ordner nicht gefunden: {f.name}."
    deadline = time.monotonic() + SEARCH_MAX_SECONDS
    groups: dict = {}
    scanned = 0
    for item in _iter_files(f, deadline):
        if time.monotonic() > deadline:
            break
        scanned += 1
        try:
            if not item.is_file():
                continue
            size = int(item.stat().st_size)
        except OSError:
            continue
        h = _hash_file(item)
        if not h:
            continue
        groups.setdefault(h, []).append((item, size))
    duplicates = {h: entries for h, entries in groups.items() if len(entries) > 1}
    if not duplicates:
        return True, f"Keine Duplikate gefunden in '{f.name}' ({scanned} Dateien geprueft)."
    lines = []
    for h, entries in sorted(duplicates.items()):
        for item, size in sorted(entries, key=lambda e: e[1]):
            lines.append(f"- {_display_path(item)} ({size} Bytes, sha256 {h[:16]}...)")
    return True, f"{len(duplicates)} Duplikat-Gruppen in '{f.name}' gefunden:\n" + "\n".join(lines)


_BINARY_MAGIC: tuple = (
    (b"\x89PNG\r\n\x1a\n", "PNG"),
    (b"\xff\xd8\xff", "JPEG"),
    (b"GIF87a", "GIF"),
    (b"GIF89a", "GIF"),
    (b"BM", "BMP"),
    (b"%PDF", "PDF"),
    (b"\x7fELF", "ELF"),
    (b"MZ", "PE"),
    (b"OggS", "OGG"),
    (b"ftyp", "MP4"),
    (b"ID3", "MP3"),
    (b"\xff\xfb", "MP3"),
    (b"fLaC", "FLAC"),
    (b"RIFF", "RIFF"),
    (b"\x1f\x8b", "GZIP"),
    (b"ustar", "TAR"),
    (b"SQLite format 3", "SQLite"),
)


def _detect_file_format(head: bytes, size: int) -> str:
    """Erkennt Dateiformat anhand von Signatur/Headern (read-only, begrenzt)."""
    if size <= 0:
        return "leer"
    if len(head) >= 262 and head[257:262] == b"ustar":
        return "TAR"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "MP4"
    for magic, name in _BINARY_MAGIC:
        if head.startswith(magic):
            return name
    try:
        head.decode("utf-8")
        return "Text"
    except (UnicodeDecodeError, ValueError):
        return "Binär (unbekannt)"


def binary_info(path: str) -> Tuple[bool, str]:
    """Erkennt Dateiformat/Groesse anhand von Signatur/Headern (read-only, Metadaten).

    Liest nur den begrenzten Header (max. 8192 Bytes) - nie den Inhalt.
    """
    raw = str(path or "").strip().strip('"')
    if not raw:
        return False, "Leerer Pfad."
    candidate = Path(_prepare_path_text(raw))
    base_w = workspace_dir().resolve()
    resolved = candidate.resolve() if candidate.is_absolute() else (base_w / candidate).resolve()
    if not _inside_allowed(resolved):
        return False, f"Zugriff verweigert: '{raw}' liegt ausserhalb der erlaubten Ordner."
    if is_credential_path(str(resolved)):
        return False, "Zugriff verweigert: Passwoerter oder Anmeldedaten duerfen aus Sicherheitsgründen nicht gelesen werden."
    if not resolved.is_file():
        return False, f"Datei nicht gefunden: {resolved.name}."
    try:
        size = int(resolved.stat().st_size)
        with open(resolved, "rb") as fh:
            head = fh.read(min(size, 8192))
    except OSError as exc:
        return False, f"Datei konnte nicht gelesen werden: {exc}."
    fmt = _detect_file_format(head, size)
    kind = "Text" if fmt == "Text" else ("leer" if fmt == "leer" else "Binär")
    return True, f"Datei '{resolved.name}': {size} Bytes, Typ: {kind}, Format: {fmt} (Signatur-basiert)."


def delete_file(path: str) -> Tuple[bool, str]:
    """Loescht eine Datei im Workspace (riskant, wird bestätigt)."""
    try:
        target = resolve_path(path)
    except ValueError as exc:
        return False, str(exc)
    try:
        if not target.is_file():
            return False, f"Datei nicht gefunden: {target.name}."
        size = target.stat().st_size
        target.unlink()
        latest_item.forget_item(str(target))
        return True, f"Datei '{target.name}' geloescht ({size} Bytes)."
    except Exception as exc:
        return False, f"Loeschen fehlgeschlagen: {exc}"


NOTES_FILE = "Notizen.md"


def take_note(text: str) -> Tuple[bool, str]:
    """Haengt eine Notiz (mit Zeitstempel) an die Notiz-Datei im Workspace an."""
    content = str(text or "").strip()
    if not content:
        return False, "Keine Notiz angegeben."
    try:
        target = workspace_dir() / NOTES_FILE
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        with open(target, "a", encoding="utf-8") as fh:
            fh.write(f"- [{stamp}] {content}\n")
        return True, "Notiz gespeichert."
    except Exception as exc:  # noqa: BLE001
        return False, f"Notiz konnte nicht gespeichert werden: {exc}"


def show_notes() -> Tuple[bool, str]:
    """Liest alle Notizen aus dem Workspace."""
    try:
        target = workspace_dir() / NOTES_FILE
        if not target.exists():
            return True, "(Noch keine Notizen.)"
        text = target.read_text(encoding="utf-8").strip()
        if not text:
            return True, "(Noch keine Notizen.)"
        if len(text) > 3000:
            text = text[:3000] + "\n[...]"
        return True, f"Notizen:\n{text}"
    except Exception as exc:  # noqa: BLE001
        return False, f"Notizen konnten nicht gelesen werden: {exc}"
