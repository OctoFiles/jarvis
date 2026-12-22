"""Schritt 10: Nutzerprofil - feste Fakten mit begrenztem Prompt-Anteil.

Speichert dauerhaft eine kleine Menge fester Fakten ueber den Nutzer
(z.B. Name, Beruf, Wohnort, Vorlieben) in ``data/profile.json``. Das Profil
wird im System-Prompt als kompakter Block mit hoechstens ``PROFILE_PROMPT_LINES``
Zeilen injiziert. Es ist damit bewusst getrennt vom durchsuchten Gedaechtnis
(``memory``) und von Notizen: feste Profilfakten sollen immer und kompakt
verfuegbar sein, nicht erst nach einer Relevanzsuche.
"""
from __future__ import annotations

import json
import os
import re
import threading
from typing import Any, Dict, List, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

PROFILE_FILE = "profile.json"
PROFILE_PROMPT_LINES = 30
PROFILE_MAX_FACTS = 80
PROFILE_MAX_KEY_CHARS = 60
PROFILE_MAX_VALUE_CHARS = 240
PROFILE_MAX_LINE_CHARS = 180
PROFILE_MAX_BLOCK_CHARS = 3200

_LOCK = threading.RLock()


def _profile_path() -> str:
    return os.path.join(data_dir(), PROFILE_FILE)


def _clean_text(value: Any, limit: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:limit]


def _load() -> Dict[str, str]:
    path = _profile_path()
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        log.warning("Profil konnte nicht gelesen werden: %s", path)
        return {}
    facts: Dict[str, str] = {}
    if isinstance(raw, dict):
        items = raw.get("facts", raw)
        if isinstance(items, dict):
            for key, value in items.items():
                k = _clean_text(key, PROFILE_MAX_KEY_CHARS)
                v = _clean_text(value, PROFILE_MAX_VALUE_CHARS)
                if k and v:
                    facts[k] = v
    return facts


def _save(facts: Dict[str, str]) -> None:
    path = _profile_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"facts": facts}, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def set_fact(key: str, value: str) -> Tuple[bool, str]:
    """Speichert oder aktualisiert einen festen Fakt (Schluessel case-insensitiv)."""
    k = _clean_text(key, PROFILE_MAX_KEY_CHARS)
    v = _clean_text(value, PROFILE_MAX_VALUE_CHARS)
    if not k:
        return False, "Bitte einen Schluessel (key) angeben, z.B. 'Name'."
    if not v:
        return False, "Bitte einen Wert (value) angeben."
    with _LOCK:
        facts = _load()
        existing = next((name for name in facts if name.lower() == k.lower()), None)
        if existing is None and len(facts) >= PROFILE_MAX_FACTS:
            return False, (f"Profil ist voll ({PROFILE_MAX_FACTS} Fakten). "
                           "Bitte zuerst einen Eintrag loeschen.")
        if existing is not None:
            k = existing
        facts[k] = v
        try:
            _save(facts)
        except OSError as exc:
            return False, f"Profil konnte nicht gespeichert werden: {exc}"
    log.info("Profil: Fakt '%s' gespeichert", k)
    return True, f"Profil gespeichert: {k} = {v}"


def get_fact(key: str) -> Tuple[bool, str]:
    query = _clean_text(key, PROFILE_MAX_KEY_CHARS).lower()
    if not query:
        return False, "Bitte einen Schluessel (key) angeben."
    with _LOCK:
        facts = _load()
    for name, value in facts.items():
        if name.lower() == query:
            return True, f"{name}: {value}"
    return False, f"Kein Profil-Fakt zu '{key}' gefunden."


def delete_fact(key: str) -> Tuple[bool, str]:
    query = _clean_text(key, PROFILE_MAX_KEY_CHARS).lower()
    if not query:
        return False, "Bitte einen Schluessel (key) angeben."
    with _LOCK:
        facts = _load()
        existing = next((name for name in facts if name.lower() == query), None)
        if existing is None:
            return False, f"Kein Profil-Fakt zu '{key}' gefunden."
        facts.pop(existing, None)
        try:
            _save(facts)
        except OSError as exc:
            return False, f"Profil konnte nicht gespeichert werden: {exc}"
    return True, f"Profil-Fakt geloescht: {existing}"


def clear_facts() -> Tuple[bool, str]:
    with _LOCK:
        try:
            _save({})
        except OSError as exc:
            return False, f"Profil konnte nicht gespeichert werden: {exc}"
    return True, "Profil geleert."


def list_facts() -> List[Tuple[str, str]]:
    with _LOCK:
        return list(_load().items())


def profile_prompt_text(max_lines: int = PROFILE_PROMPT_LINES) -> str:
    """Kompakter Profilblock fuer den System-Prompt (hoechstens max_lines Zeilen).

    Header zaehlt mit; bei mehr Fakten wird am Ende ``... (N weitere)``
    angehaengt, sodass die Gesamtzahl der Zeilen nie max_lines uebersteigt.
    Leeres Profil liefert ``""`` (kein Prompt-Anteil, Prefix bleibt gleich).
    """
    try:
        limit = max(2, min(int(max_lines or PROFILE_PROMPT_LINES), 60))
    except (TypeError, ValueError):
        limit = PROFILE_PROMPT_LINES
    facts = list_facts()
    if not facts:
        return ""
    lines = ["PROFILE (feste Fakten ueber den Nutzer):"]
    room = limit - 1
    shown = facts[:room]
    remaining = len(facts) - len(shown)
    if remaining > 0 and shown:
        shown = shown[:max(0, room - 1)]
        remaining = len(facts) - len(shown)
    for key, value in shown:
        line = _clean_text(f"- {key}: {value}", PROFILE_MAX_LINE_CHARS)
        if len(line) >= PROFILE_MAX_LINE_CHARS:
            line = line[:PROFILE_MAX_LINE_CHARS - 3].rstrip() + "..."
        lines.append(line)
        if len("\n".join(lines)) >= PROFILE_MAX_BLOCK_CHARS:
            lines = lines[:max(1, len(lines) - 1)]
            remaining = len(facts) - (len(lines) - 1)
            break
    if remaining > 0 and len(lines) >= limit:
        lines[-1] = f"- ... ({remaining} weitere Fakten)"
    elif remaining > 0:
        lines.append(f"- ... ({remaining} weitere Fakten)")
    text = "\n".join(lines[:limit])
    return text


def profile_call(action: str = "", key: str = "", value: str = "",
                 content: str = "") -> Tuple[bool, str]:
    """Tool-Funktion fuer ``profile`` (set/get/list/delete/clear)."""
    act = str(action or "").strip().lower()
    act = re.sub(r"[\s-]+", "_", act)
    if not act and not key and not value and not content:
        return profile_list()
    aliases = {
        "": "set", "set": "set", "save": "set", "add": "set", "remember": "set",
        "merken": "set", "speichern": "set", "aktualisieren": "set",
        "get": "get", "show": "get", "lesen": "get",
        "list": "list", "all": "list", "status": "list", "anzeigen": "list",
        "delete": "delete", "remove": "delete", "forget": "delete",
        "loeschen": "delete", "löschen": "delete",
        "clear": "clear", "reset": "clear", "leeren": "clear",
    }
    canonical = aliases.get(act)
    if canonical is None:
        return False, (f"Unbekannte Profil-Aktion '{action}'. Erlaubt: "
                       "set, get, list, delete, clear.")
    if canonical == "set":
        return set_fact(key, value or content)
    if canonical == "get":
        if key:
            return get_fact(key)
        return profile_list()
    if canonical == "list":
        return profile_list()
    if canonical == "delete":
        return delete_fact(key or content)
    return clear_facts()


def profile_list() -> Tuple[bool, str]:
    facts = list_facts()
    if not facts:
        return True, "Profil ist leer."
    lines = ["Profil (feste Fakten):"]
    lines.extend(f"- {key}: {value}" for key, value in facts)
    return True, "\n".join(lines)
