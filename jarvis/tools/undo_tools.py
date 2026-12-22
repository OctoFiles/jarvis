"""Schritt 10: Sicheres Rueckgaengigmachen (Tool ``undo``).

Nur Aktionen mit einem verlaesslichen, umkehrbaren Zustand werden aufgezeichnet:

* ``move_to_recycle_bin`` -> Datei/Ordner aus dem Papierkorb zurueckholen
  (Linux/Freedesktop-Trash; unter Windows ehrlich nicht unterstuetzt).
* Fenster-Aktionen (minimieren/maximieren) -> Fenster per
  ``system_tools.restore_window`` wiederherstellen. ``restore_window`` und
  Vollbild werden bewusst nicht aufgezeichnet (kein sicherer Vorzustand).
* ``focus_window`` -> vorheriges aktives Fenster per
  ``platform_compat.restore_window`` zurueckholen.

Alle anderen Aktionen (Loeschen, Schreiben, Einstellungen...) sind nicht
sicher umkehrbar und werden bewusst NICHT aufgezeichnet.
"""
from __future__ import annotations

import os
import shutil
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from jarvis.tools import file_tools, system_tools
from jarvis.utils import platform_compat
from jarvis.utils.logger import log

WINDOW_TOOLS = frozenset({
    "minimize_window", "maximize_window",
})
# Nur Aktionen, deren Undo (Fenster wiederherstellen) den Vorzustand wirklich
# sinnvoll umkehrt. restore_window/fullscreen werden bewusst NICHT aufgezeichnet,
# weil restore erneut aufzurufen kein sicherer Undo ist.
WINDOW_ACTIONS = frozenset({"minimize", "maximize"})


def _active_info() -> Optional[Dict[str, object]]:
    try:
        info = platform_compat.active_window_info()
    except Exception:
        return None
    return dict(info) if isinstance(info, dict) and info else None


def _info_title(info: Optional[Dict[str, object]]) -> str:
    if not isinstance(info, dict):
        return ""
    return str(info.get("caption") or info.get("title") or "").strip()


def snapshot_for_tool(tool_name: str, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Erzeugt vor der Ausfuehrung einen Undo-Snapshot (oder None)."""
    name = str(tool_name or "").strip()
    work = args if isinstance(args, dict) else {}
    try:
        if name == "move_to_recycle_bin":
            raw = (work.get("path") or work.get("source") or work.get("file") or "")
            if not str(raw).strip():
                return None
            resolved = file_tools.resolve_existing_path(str(raw))
            if not resolved.exists():
                return None
            return {
                "undo_type": "trash",
                "original": str(resolved),
                "name": resolved.name,
                "is_dir": resolved.is_dir(),
                "description": f"Datei/Ordner '{resolved.name}' aus dem Papierkorb zurueckholen",
            }
        if name == "focus_window":
            previous = _active_info()
            title = _info_title(previous)
            if previous is None and not title:
                return None
            return {
                "undo_type": "focus",
                "previous": previous,
                "title": title,
                "description": (f"Fokus auf '{title}' zurueckholen"
                                if title else "Vorheriges Fenster fokussieren"),
            }
        if name in WINDOW_TOOLS:
            title = str(work.get("title") or work.get("window") or work.get("name") or "").strip()
            active = None
            if not title:
                active = _active_info()
                title = _info_title(active)
            if not title:
                return None
            return {
                "undo_type": "window",
                "title": title,
                "action": name,
                "description": f"Fenster '{title}' wiederherstellen",
            }
        if name == "window_control":
            action = str(work.get("action") or "").strip().lower()
            if action not in WINDOW_ACTIONS:
                return None
            active = _active_info()
            title = _info_title(active)
            if not title:
                return None
            return {
                "undo_type": "window",
                "title": title,
                "action": action,
                "previous": active,
                "description": f"Fenster '{title}' wiederherstellen",
            }
    except Exception:
        log.debug("Undo-Snapshot fuer %s nicht moeglich", name, exc_info=True)
        return None
    return None


def _trash_dir() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share")
    return Path(data_home) / "Trash"


def restore_from_trash(original: str) -> Tuple[bool, str]:
    """Holt eine Datei/einen Ordner aus dem Freedesktop-Papierkorb zurueck."""
    if platform_compat.IS_WINDOWS:
        return False, ("Papierkorb-Wiederherstellung wird derzeit nur unter "
                       "Linux unterstuetzt.")
    target = Path(os.path.abspath(os.path.expanduser(str(original or ""))))
    if not str(original or "").strip():
        return False, "Kein urspruenglicher Pfad fuer die Wiederherstellung."
    trash = _trash_dir()
    info_dir = trash / "info"
    files_dir = trash / "files"
    if not info_dir.is_dir() or not files_dir.is_dir():
        return False, "Kein Papierkorb gefunden."
    wanted = os.path.normpath(str(target))
    match_info: Optional[Path] = None
    for info_file in sorted(info_dir.glob("*.trashinfo")):
        try:
            content = info_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        path_value = ""
        for line in content.splitlines():
            if line.lower().startswith("path="):
                path_value = line.split("=", 1)[1].strip()
                break
        if not path_value:
            continue
        decoded = urllib.parse.unquote(path_value)
        if os.path.normpath(decoded) == wanted:
            match_info = info_file
            break
    if match_info is None:
        return False, (f"'{target.name}' wurde im Papierkorb nicht gefunden "
                       "(oder der Eintrag ist nicht mehr vorhanden).")
    source = files_dir / match_info.stem
    if not source.exists():
        return False, (f"Die Datei zu diesem Papierkorb-Eintrag fehlt "
                       f"({source.name}).")
    if target.exists():
        return False, (f"Ziel existiert bereits: '{target}'. Nichts wurde "
                       "ueberschrieben.")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
        try:
            match_info.unlink()
        except OSError:
            pass
    except OSError as exc:
        return False, f"Wiederherstellen aus dem Papierkorb fehlgeschlagen: {exc}"
    return True, f"'{target.name}' wurde aus dem Papierkorb wiederhergestellt."


def perform_undo(entry: Dict[str, Any]) -> Tuple[bool, str]:
    """Fuehrt einen aufgezeichneten Undo-Eintrag aus."""
    if not isinstance(entry, dict):
        return False, "Ungueltiger Undo-Eintrag."
    kind = str(entry.get("undo_type") or "")
    if kind == "trash":
        return restore_from_trash(str(entry.get("original") or ""))
    if kind == "focus":
        previous = entry.get("previous")
        if isinstance(previous, dict) and previous:
            try:
                result = platform_compat.restore_window(previous)
                if isinstance(result, tuple) and len(result) == 2:
                    return bool(result[0]), str(result[1])
                if result:
                    return True, "Vorheriges Fenster hat den Fokus zurueck."
            except Exception as exc:
                log.debug("Fenster-Fokus-Restore fehlgeschlagen: %s", exc)
        title = str(entry.get("title") or "").strip()
        if title:
            return system_tools.restore_window(title)
        return False, "Kein vorheriges Fenster gemerkt."
    if kind == "window":
        title = str(entry.get("title") or "").strip()
        if not title:
            return False, "Kein Fenstertitel gemerkt."
        return system_tools.restore_window(title)
    return False, "Dieser Undo-Eintrag wird nicht unterstuetzt."
