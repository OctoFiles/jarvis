"""Presets (Makros): benannte Aktionsketten, gespeichert in data/presets.json.

Ein Preset ist eine Liste von Schritten; jeder Schritt ist ein echter
Jarvis-Tool-Aufruf {"tool": "...", "args": {...}} und wird beim Ausfuehren
nacheinander ueber die normale Tool-Registry ausgefuehrt.

Verwaltung (erstellen/loeschen/erweitern) laeuft ueber registrierte Tools,
die das Sprachmodell bei Saetzen wie "erstelle preset schlafen" oder
"fuege zu preset schlafen brave hinzu" aufruft. Das AUSSFUEHREN macht die
GUI direkt lokal (Schnellpfad, ohne LLM -> sofort).
"""
from __future__ import annotations

import json
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

_LOCK = threading.Lock()

# Preset-Namen: Buchstaben/Zahlen/Bindestrich, 2-24 Zeichen
_NAME_RE = re.compile(r"^[a-z\u00e4\u00f6\u00fc0-9][a-z\u00e4\u00f6\u00fc0-9 _-]{1,23}$",
                      re.IGNORECASE)


def _file_path() -> str:
    return os.path.join(data_dir(), "presets.json")


def _load_all() -> Dict[str, Dict[str, Any]]:
    try:
        with open(_file_path(), encoding="utf-8") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        # NICHT einfach {} zurueckgeben: der naechste _save_all wuerde
        # damit alle Presets ueberschreiben. Defekte Datei sichern.
        log.exception("presets.json konnte nicht gelesen werden (%s)", exc)
        try:
            import shutil
            shutil.copy(_file_path(), _file_path() + ".corrupt")
            log.error("Backup angelegt: %s.corrupt", _file_path())
        except OSError:
            pass
        return {}


def _save_all(presets: Dict[str, Dict[str, Any]]) -> None:
    tmp = _file_path() + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(presets, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, _file_path())
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", str(name or "").strip().lower())


# Nutzer sagen den Namen oft anders als der gespeicherte (z.B. 'stromsparmodus'
# statt des Standard-Presets 'stromspar'). Diese Aliase beim ABRUF/AUSFUEHREN
# aufloesen, damit 'preset stromsparmodus' direkt funktioniert.
_NAME_ALIASES = {
    "stromsparmodus": "stromspar",
    "energiesparmodus": "stromspar",
}


def resolve_name(name: str) -> str:
    """Loest Alias-Schreibweisen auf gespeicherte Preset-Namen auf."""
    n = normalize_name(name)
    return _NAME_ALIASES.get(n, n)


def alias_keys() -> List[str]:
    """Alle Alias-Schreibweisen (fuer Fastpath-Erkennung im Text)."""
    return sorted(_NAME_ALIASES.keys())


def lookup_key(name: str, alle: Optional[Dict[str, Any]] = None) -> str:
    """Ordnet einen Namen dem tatsaechlichen Preset zu: exakt, sonst Alias.

    Ein selbst erstelltes 'stromsparmodus' hat Vorrang vor dem Alias auf
    'stromspar'.
    """
    if alle is None:
        alle = _user_presets(_load_all())
    n = normalize_name(name)
    if n in alle:
        return n
    a = _NAME_ALIASES.get(n)
    return a if a and a in alle else n


# ----------------------------------------------------------------------
# Standard-Presets: werden beim ersten Start angelegt. Loescht der Nutzer
# eines davon, wird es via "_meta.deleted_defaults" gemerkt und kommt
# NICHT wieder (eigene Presets bleiben unberuehrt).
# ----------------------------------------------------------------------
_DEFAULTS: Dict[str, List[Dict[str, Any]]] = {
    "schlafen": [
        {"tool": "set_brightness", "args": {"level": 0}},
        {"tool": "open_app", "args": {"name": "Brave"}},
        {"tool": "open_url", "args": {"url": "https://www.youtube.com"}},
        {"tool": "move_windows_to_monitor", "args": {"von": 1, "nach": 2}},
        {"tool": "power_action", "args": {
            "action": "shutdown", "delay_min": 120}},
    ],
    "gaming": [
        {"tool": "set_brightness", "args": {"level": 100}},
        {"tool": "open_app", "args": {"name": "Discord"}},
        {"tool": "open_app", "args": {"name": "Spotify"}},
        {"tool": "set_system_volume", "args": {"volume": 80}},
    ],
    "kino": [
        {"tool": "set_brightness", "args": {"level": 15}},
        {"tool": "set_system_volume", "args": {"volume": 90}},
        {"tool": "open_url", "args": {"url": "https://www.netflix.com"}},
        {"tool": "window_control", "args": {"action": "fullscreen"}},
    ],
    "arbeit": [
        {"tool": "open_app", "args": {"name": "Chrome"}},
        {"tool": "open_path", "args": {"path": "~"}},
        {"tool": "set_system_volume", "args": {"volume": 25}},
    ],
    "party": [
        {"tool": "set_brightness", "args": {"level": 80}},
        {"tool": "set_system_volume", "args": {"volume": 95}},
        {"tool": "open_app", "args": {"name": "Spotify"}},
    ],
    "ruhe": [
        {"tool": "mute_system", "args": {"muted": "on"}},
        {"tool": "set_brightness", "args": {"level": 35}},
    ],
    "stromspar": [
        {"tool": "close_all_apps", "args": {}},
        {"tool": "set_brightness", "args": {"level": 0}},
        {"tool": "set_system_volume", "args": {"volume": 0}},
        {"tool": "mute_system", "args": {"muted": "on"}},
        {"tool": "set_radio", "args": {"device": "bluetooth", "enabled": "off"}},
        {"tool": "set_radio", "args": {"device": "wlan", "enabled": "off"}},
        {"tool": "set_focus_mode", "args": {"enabled": True}},
    ],
}


def _user_presets(alle: Dict[str, Any]) -> Dict[str, Any]:
    """Nur echte Presets - '_meta' & Co. sind intern."""
    return {k: v for k, v in alle.items() if not k.startswith("_")}


def _load_meta(alle: Dict[str, Any]) -> Dict[str, Any]:
    meta = alle.get("_meta")
    return meta if isinstance(meta, dict) else {}


def ensure_seed() -> None:
    """Legt fehlende Standard-Presets an (Niemals ueber Nutzerwillfahren)."""
    try:
        with _LOCK:
            alle = _load_all()
            meta = _load_meta(alle)
            gone = set(meta.get("deleted_defaults", []))
            geaendert = False
            for name, schritte in _DEFAULTS.items():
                if name in alle or name in gone:
                    continue
                alle[name] = {"steps": [dict(s) for s in schritte]}
                log.info("Standard-Preset '%s' angelegt.", name)
                geaendert = True
            if "_meta" not in alle:
                alle["_meta"] = {"deleted_defaults": sorted(gone)}
                geaendert = True
            if geaendert:
                _save_all(alle)
    except Exception:
        log.exception("Standard-Presets konnten nicht erstellt werden")


def is_default(name: str) -> bool:
    return normalize_name(name) in _DEFAULTS


# ----------------------------------------------------------------------
# Verwaltungs-Funktionen (werden als Tools registriert)
# ----------------------------------------------------------------------
def create_preset(name: str) -> Tuple[bool, str]:
    n = normalize_name(name)
    if not _NAME_RE.match(n):
        return False, (f"Ungueltiger Preset-Name '{name}'. "
                       "Erlaubt: 2-24 Zeichen Buchstaben/Zahlen.")
    with _LOCK:
        alle = _load_all()
        if n in _user_presets(alle):
            return False, f"Preset '{n}' existiert bereits."
        alle[n] = {"steps": []}
        # Falls frueher als Standard geloescht: Grabstein raus.
        meta = _load_meta(alle)
        gone = [g for g in meta.get("deleted_defaults", []) if g != n]
        if gone != meta.get("deleted_defaults"):
            alle["_meta"] = {**meta, "deleted_defaults": gone}
        try:
            _save_all(alle)
        except OSError as exc:
            log.exception("Preset konnte nicht gespeichert werden")
            return False, f"Preset konnte nicht gespeichert werden: {exc}"
    return True, f"Preset '{n}' erstellt. Fuege jetzt Schritte hinzu."


def delete_preset(name: str) -> Tuple[bool, str]:
    with _LOCK:
        alle = _load_all()
        n = lookup_key(name, alle)
        if n not in _user_presets(alle):
            return False, f"Preset '{name}' existiert nicht."
        del alle[n]
        meta = _load_meta(alle)
        if is_default(n):
            gone = sorted(set(meta.get("deleted_defaults", [])) | {n})
            alle["_meta"] = {**meta, "deleted_defaults": gone}
        try:
            _save_all(alle)
        except OSError as exc:
            log.exception("Preset konnte nicht geloescht werden")
            return False, f"Preset konnte nicht geloescht werden: {exc}"
    return True, f"Preset '{n}' geloescht."


def add_to_preset(name: str, tool: str, arguments: str) -> Tuple[bool, str]:
    """Haengt einen Schritt an. arguments = JSON-Objekt als Text (oder dict)."""
    tool_name = str(tool or "").strip()
    if not tool_name:
        return False, "Kein Tool-Name angegeben."
    try:
        if isinstance(arguments, dict):
            args = arguments
        else:
            args = json.loads(arguments) if str(arguments or "").strip() else {}
        if not isinstance(args, dict):
            raise ValueError("arguments muss ein JSON-Objekt sein")
    except Exception as exc:
        return False, (f"Ungueltige Argumente '{arguments}': {exc}. "
                       'Beispiel: {"name": "Brave"}')
    # Spitzfindigkeit: bekannte Alias-Schreibweisen des Modells mappen
    alias = {
        "helligkeit": "brightness",
        "brightness_percent": "brightness",
        "app": "name",
        "programm": "name",
        "url": "url",
        "aktion": "action",
    }
    fixed_args = {alias.get(k, k): v for k, v in args.items()}
    with _LOCK:
        alle = _load_all()
        n = lookup_key(name, alle)
        if n not in _user_presets(alle):
            return False, f"Preset '{name}' existiert nicht. Erst erstellen."
        eintrag = alle[n]
        if not isinstance(eintrag, dict):
            eintrag = alle[n] = {"steps": []}
        steps = eintrag.setdefault("steps", [])
        if not isinstance(steps, list):
            steps = eintrag["steps"] = []
        steps.append({"tool": tool_name, "args": fixed_args})
        anzahl = len(steps)
        try:
            _save_all(alle)
        except OSError as exc:
            log.exception("Preset-Schritt konnte nicht gespeichert werden")
            return False, f"Schritt konnte nicht gespeichert werden: {exc}"
    return True, f"Schritt hinzugefuegt: {tool_name}({fixed_args}) -> '{n}' hat jetzt {anzahl} Schritte."


def remove_step(name: str, nummer: int) -> Tuple[bool, str]:
    try:
        num = int(nummer)
    except (TypeError, ValueError):
        return False, f"Ungueltige Schritt-Nummer '{nummer}' (erwartet eine Zahl ab 1)."
    with _LOCK:
        alle = _load_all()
        n = lookup_key(name, alle)
        if n not in alle:
            return False, f"Preset '{name}' existiert nicht."
        steps = alle[n].get("steps", [])
        i = num - 1
        if i < 0 or i >= len(steps):
            return False, f"Schritt {nummer} gibt es nicht (1-{len(steps)})."
        weg = steps.pop(i)
        try:
            _save_all(alle)
        except OSError as exc:
            log.exception("Preset-Schritt konnte nicht entfernt werden")
            return False, f"Schritt konnte nicht entfernt werden: {exc}"
    return True, f"Schritt {nummer} ({weg.get('tool')}) entfernt. Noch {len(steps)} Schritte."


def list_presets() -> Tuple[bool, str]:
    alle = _user_presets(_load_all())
    if not alle:
        return True, "Noch keine Presets angelegt."
    teile = []
    for name, daten in sorted(alle.items()):
        schritte = [s.get("tool", "?") for s in daten.get("steps", [])]
        teile.append(f"{name} ({len(schritte)} Schritte: "
                     + ", ".join(schritte[:6]) + ("..." if len(schritte) > 6 else "") + ")")
    return True, "Deine Presets: " + "; ".join(teile) + "."


def show_preset(name: str) -> Tuple[bool, str]:
    alle = _user_presets(_load_all())
    n = lookup_key(name, alle)
    if n not in alle:
        return False, f"Preset '{name}' existiert nicht."
    schritte = alle[n].get("steps", [])
    if not schritte:
        return True, f"Preset '{n}' ist leer."
    teile = [f"{i+1}. {s.get('tool')}({json.dumps(s.get('args', {}), ensure_ascii=False)})"
             for i, s in enumerate(schritte)]
    return True, f"Preset '{n}': " + " | ".join(teile)


def get_steps(name: str) -> List[Dict[str, Any]]:
    """Nur Lesen - fuer den GUI-Schnellpfad."""
    alle = _user_presets(_load_all())
    n = lookup_key(name, alle)
    return list(alle.get(n, {}).get("steps", []))


def preset_names() -> List[str]:
    return sorted(_user_presets(_load_all()).keys())


def preset_names_message() -> str:
    """Kurze Namensliste OHNE Schritte/Funktionen (fuer den Sprach-Schnellpfad)."""
    alle = preset_names()
    if not alle:
        return "Du hast noch keine Presets."
    return "Deine Presets: " + ", ".join(alle) + "."


# ----------------------------------------------------------------------
# ensure_seed() oben bei den Standard-Presets definiert.
