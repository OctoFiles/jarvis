"""Lokaler Tresor fuer Zugangsdaten (API-Keys, Tokens) und Zugriffsanfragen.

Warum: Jarvis konnte bisher sagen "dafuer habe ich keine Schnittstelle" - und
das war fuer alles richtig, was einen Key braucht. Damit er sich Werkzeuge
selbst bauen kann, muss er Zugangsdaten ANFORDERN koennen, ohne sie je zu
sehen: ``request()`` legt eine Anfrage an, die App zeigt ein Eingabefeld, der
Nutzer tippt den Key, ``fulfill()`` speichert ihn. Das Modell bekommt nur
"gespeichert" zurueck - niemals den Wert. Lesen kann ihn ausschliesslich
Werkzeug-Code (``get``).

Ablage: <JarvisData>/secrets.json (nur fuer den angemeldeten Benutzer,
Datei wird auf 0600 gesetzt). Klartext ist hier bewusst: ein lokal laufender
Assistent mit Vollzugriff auf den PC gewinnt durch Verschluesselung im selben
Prozess nichts, verliert aber die Nachvollziehbarkeit.

Mitwandernde Sicherung: jarvis/secrets_backup.json (gitignoriert, weil das
GitHub-Repo oeffentlich ist). Im Entwicklungsbetrieb werden Aenderungen
automatisch gespiegelt; auf einem frischen PC werden fehlende Eintraege aus
der Sicherung wiederhergestellt (siehe jarvis/code_backup.py).
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Dict, List, Optional

from jarvis import code_backup
from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{1,63}$")

_LOCK = threading.RLock()
# Offene Anfragen (Name -> Anfrage). Absichtlich auch auf Platte, damit eine
# Anfrage einen Neustart der App ueberlebt.
_PENDING: Dict[str, Dict[str, object]] = {}


def _secrets_path() -> str:
    return os.path.join(data_dir(), "secrets.json")


def _requests_path() -> str:
    return os.path.join(data_dir(), "secret_requests.json")


def valid_name(name: str) -> bool:
    return bool(_NAME_RE.match(str(name or "").strip()))


def _read_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception:
        log.exception("Zugangsdaten konnten nicht gelesen werden: %s", path)
        return {}


def _write_json(path: str, data: dict) -> bool:
    tmp = path + ".tmp"
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return True
    except Exception:
        log.exception("Zugangsdaten konnten nicht geschrieben werden: %s", path)
        return False


def _code_backup_path() -> str:
    """Ablage der Zugangs-Sicherung, die mit dem Projekt wandert."""
    return code_backup.backup_path("secrets_backup.json")


def _backup_active() -> bool:
    """Nur den echten Datenordner spiegeln - nie Tests oder Temp-Ordner."""
    return code_backup.active(data_dir())


def _clean_secrets(data: dict) -> Dict[str, str]:
    result: Dict[str, str] = {}
    if not isinstance(data, dict):
        return result
    for key, value in data.items():
        if not valid_name(str(key)) or not isinstance(value, str):
            continue
        value = value.strip()
        if value:
            result[str(key)] = value
    return result


def _write_code_backup(data: dict) -> bool:
    if not _backup_active():
        return False
    path = _code_backup_path()
    if code_backup.write(path, data, sort_keys=True):
        return True
    log.warning("Zugangs-Sicherung konnte nicht geschrieben werden: %s", path)
    return False


def sync_code_backup() -> None:
    """Gleicht Tresor und mitwandernde Sicherung ab.

    Fehlende Werte werden in beide Richtungen ergaenzt (ein frischer Login im
    Tresor hat Vorrang). So wandert der Google-Login auf einen anderen PC mit
    und ein leerer Tresor ist nach dem Start wieder gefuellt.
    """
    if not _backup_active():
        return
    live_path = _secrets_path()
    backup_path = _code_backup_path()
    with _LOCK:
        live = _clean_secrets(_read_json(live_path))
        backup = _clean_secrets(_read_json(backup_path))
        if not backup and not live:
            return
        merged = dict(backup)
        merged.update(live)
        live_new = dict(live)
        for key, value in merged.items():
            if not live_new.get(key):
                live_new[key] = value
        if live_new != live:
            _write_json(live_path, live_new)
            log.info("Zugangsdaten aus der Code-Sicherung ergaenzt (%d Eintraege)",
                     len(live_new) - len(live))
        if merged != backup:
            _write_code_backup(merged)


# ---------------------------------------------------------------------------
# Werte
# ---------------------------------------------------------------------------
def get(name: str) -> str:
    """Wert eines Zugangsdatums (leer, wenn nicht gesetzt)."""
    key = str(name or "").strip()
    if not key:
        return ""
    with _LOCK:
        value = _read_json(_secrets_path()).get(key)
    if isinstance(value, str) and value:
        return value
    return str(os.environ.get(key) or "")


def has(name: str) -> bool:
    return bool(get(name))


def set_value(name: str, value: str) -> bool:
    key = str(name or "").strip()
    if not valid_name(key):
        return False
    value = str(value or "").strip()
    if not value:
        return False
    with _LOCK:
        data = _read_json(_secrets_path())
        data[key] = value
        ok = _write_json(_secrets_path(), data)
        if ok and _backup_active():
            backup = _clean_secrets(_read_json(_code_backup_path()))
            if backup.get(key) != value:
                backup[key] = value
                _write_code_backup(backup)
    if ok:
        # Ein gesetztes Geheimnis erfuellt automatisch eine offene Anfrage.
        _PENDING.pop(key, None)
        _save_requests()
        log.info("Zugangsdatum '%s' gespeichert (%d Zeichen)", key, len(value))
    return ok


def delete(name: str) -> bool:
    key = str(name or "").strip()
    with _LOCK:
        data = _read_json(_secrets_path())
        in_live = key in data
        ok = False
        if in_live:
            data.pop(key, None)
            ok = _write_json(_secrets_path(), data)
        removed_backup = False
        if _backup_active():
            backup = _clean_secrets(_read_json(_code_backup_path()))
            if key in backup:
                backup.pop(key, None)
                removed_backup = _write_code_backup(backup)
        return bool((in_live and ok) or removed_backup)


def names() -> List[str]:
    return sorted(_read_json(_secrets_path()).keys())


def masked(name: str) -> str:
    """Kurzform eines Werts - nie der ganze Key (fuer Statusmeldungen)."""
    value = get(name)
    if not value:
        return "(nicht gesetzt)"
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-2:]} ({len(value)} Zeichen)"


# ---------------------------------------------------------------------------
# Anfragen ("gib mir Zugriff")
# ---------------------------------------------------------------------------
def _save_requests() -> None:
    _write_json(_requests_path(), _PENDING)


def _load_requests() -> None:
    global _PENDING
    data = _read_json(_requests_path())
    with _LOCK:
        _PENDING = {
            k: v for k, v in data.items()
            if isinstance(v, dict) and valid_name(k)
        }


def request(name: str, label: str = "", hint: str = "",
            url: str = "") -> Dict[str, object]:
    """Legt eine Zugriffsanfrage an (die App zeigt daraufhin ein Eingabefeld)."""
    key = str(name or "").strip()
    if not valid_name(key):
        raise ValueError(
            "Name muss ein Umgebungsvariablen-Name sein, z.B. GOOGLE_API_KEY")
    entry = {
        "name": key,
        "label": str(label or key)[:120],
        "hint": str(hint or "")[:400],
        "url": str(url or "")[:500],
        "created": time.time(),
    }
    with _LOCK:
        _PENDING[key] = entry
        _save_requests()
    log.info("Zugriff angefordert: %s", key)
    return entry


def pending() -> Optional[Dict[str, object]]:
    """Aelteste offene Anfrage (oder None)."""
    with _LOCK:
        if not _PENDING:
            return None
        entry = min(_PENDING.values(), key=lambda e: float(e.get("created") or 0))
        return dict(entry)


def fulfill(name: str, value: str) -> bool:
    return set_value(name, value)


def cancel(name: str) -> bool:
    key = str(name or "").strip()
    with _LOCK:
        if key not in _PENDING:
            return False
        _PENDING.pop(key, None)
        _save_requests()
    return True


def pending_count() -> int:
    with _LOCK:
        return len(_PENDING)


_load_requests()
sync_code_backup()
