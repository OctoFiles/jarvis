"""Mitwandernde Zugangs-Sicherung im Projektordner.

Warum: Beim Umzug auf einen anderen PC sollen Google-Login, Keep-Token und
LLM-API-Key erhalten bleiben. Die Sicherungen liegen neben dem Code
(``jarvis/secrets_backup.json`` und ``jarvis/config_backup.json``), werden von
den PyInstaller-Specs mit eingepackt und sind in ``.gitignore`` eingetragen:
das GitHub-Repo ist oeffentlich, dort duerfen keine Tokens landen.

Im Entwicklungsbetrieb (Datenordner = ``<Projekt>/JarvisData/data``) werden
Aenderungen gespiegelt. Tests und temporaere ``JARVIS_ROOT``-Ordner bleiben
unberuehrt. In der gebauten App wird die eingepackte Sicherung nur gelesen;
Schreibzugriffe in den temporaeren Entpackordner sind wirkungslos.
"""
from __future__ import annotations

import json
import os
import sys


def project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def backup_path(name: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), name)


def project_data_dir() -> str:
    return os.path.realpath(os.path.join(project_root(), "JarvisData", "data"))


def active(live_data_dir: str) -> bool:
    """True, wenn der echte Datenordner (nicht Test/Temp) vorliegt."""
    try:
        live = os.path.realpath(live_data_dir)
    except Exception:
        return False
    if live == project_data_dir():
        return True
    # Gebaute App: Datenordner liegt neben der exe, der Code in _MEIPASS.
    return bool(getattr(sys, "frozen", False)) and not os.environ.get("JARVIS_ROOT")


def read(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}


def write(path: str, data: dict, sort_keys: bool = False) -> bool:
    """Atomar schreiben, Rechte 0600. Liefert True bei Erfolg."""
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=sort_keys)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False
