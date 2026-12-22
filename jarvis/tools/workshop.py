"""Werkstatt: Jarvis baut sich fehlende Werkzeuge selbst.

Bisher endete jeder Wunsch nach einer neuen Faehigkeit ("trag das in meinen
Google Kalender ein") mit "dafuer habe ich keine Schnittstelle". Hier entsteht
die Gegenrichtung: Das Modell schreibt ein kleines Python-Werkzeug, die
Werkstatt prueft es (Syntax, Vertrag, Testaufruf) und registriert es SOFORT im
laufenden Prozess - ohne Neustart, ohne Neubau der EXE.

Ablage: <JarvisData>/skills/<name>.py. Jede Datei ist ein eigenstaendiges
Werkzeug mit genau zwei Dingen:

    TOOL = {
        "name": "google_news",              # = Dateiname
        "description": "Was es tut, wann es zu benutzen ist.",
        "parameters": {"query": {"type": "string", "description": "..."}},
        "required": ["query"],
        "tier": 1,                          # 1 = nur lesen, 2 = veraendert
    }

    def run(query: str):
        ...
        return True, "Text fuer das Modell"

Vertrag:
* ``run`` liefert IMMER ``(bool, str)`` - kein Werfen nach aussen.
* Nur Standardbibliothek (urllib, json, ...) - die EXE bringt keinen
  Paketinstaller mit. Zugangsdaten kommen aus ``jarvis.secrets_store.get``.
* Ein Werkzeug mit ``tier: 1`` darf nichts veraendern (nur lesen/abfragen).
"""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from jarvis.config.settings import data_dir
from jarvis.tools.registry import TIER_MODIFY, TIER_READ, Tool
from jarvis.utils.logger import log

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
_MAX_CODE_BYTES = 200_000

_REGISTRY = None


def skills_dir() -> str:
    path = os.path.join(data_dir(), "skills")
    os.makedirs(path, exist_ok=True)
    return path


def _backup_dir() -> str:
    path = os.path.join(data_dir(), "skills", "_backup")
    os.makedirs(path, exist_ok=True)
    return path


def bind(registry) -> None:
    """Merkt sich die Registry, damit neue Werkzeuge sofort aktiv werden."""
    global _REGISTRY
    _REGISTRY = registry


def _skill_path(name: str) -> str:
    return os.path.join(skills_dir(), f"{name}.py")


def valid_name(name: str) -> bool:
    return bool(_NAME_RE.match(str(name or "").strip()))


# Wirkung nach aussen: genau das unterscheidet ein echtes Werkzeug von einem
# Platzhalter, der nur "erfolgreich eingetragen" zurueckgibt. Genau so einer
# ging durch: Jarvis hat sich damit selbst einen Kalender-Termin bestaetigt,
# den es nie gab.
_IO_IMPORTS = {
    "urllib", "http", "socket", "requests", "httpx", "subprocess",
    "shutil", "webbrowser", "winreg", "smtplib", "ctypes", "os",
    "pathlib", "imaplib", "ftplib", "telnetlib", "xmlrpc", "paramiko",
}
_IO_CALLS = {
    "urlopen", "urlretrieve", "Request", "open", "write_text", "write_bytes",
    "send", "sendall", "Popen", "run", "check_output", "check_call",
    "system", "popen", "connect", "request", "mkdir", "rename", "replace",
    "remove", "unlink", "save_to_file", "urlencode",
}


def _has_external_effect(code: str) -> bool:
    """Tut der Code ueberhaupt etwas (Netz, Datei, Prozess)?"""
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] in _IO_IMPORTS:
                    return True
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] in _IO_IMPORTS:
                return True
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in _IO_CALLS:
                return True
            if isinstance(func, ast.Attribute) and func.attr in _IO_CALLS:
                return True
    return False


def _compile_check(code: str, name: str) -> Optional[str]:
    """Syntaxpruefung; liefert eine Fehlermeldung oder None."""
    try:
        compile(code, f"<skill:{name}>", "exec")
    except SyntaxError as exc:
        return f"Syntaxfehler in Zeile {exc.lineno}: {exc.msg}"
    return None


def _import_module(name: str, path: str):
    """Laedt eine Skill-Datei als eigenes Modul (ohne sys.path-Eingriff)."""
    mod_name = f"jarvis_skill_{name}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Skill '{name}' konnte nicht geladen werden")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _normalize(outcome: Any) -> Tuple[bool, str]:
    if isinstance(outcome, tuple) and len(outcome) == 2:
        ok, text = outcome
        return bool(ok), str(text)
    if isinstance(outcome, str):
        return True, outcome
    if outcome is None:
        return True, "Erledigt."
    return True, str(outcome)


def _make_tool(name: str, module) -> Tool:
    spec = getattr(module, "TOOL", None)
    if not isinstance(spec, dict):
        raise ValueError("Die Datei braucht ein TOOL = {...}-Dict")
    params = spec.get("parameters") or {}
    if not isinstance(params, dict):
        raise ValueError("TOOL['parameters'] muss ein Dict sein")
    required = [str(x) for x in (spec.get("required") or []) if str(x) in params]
    try:
        tier = int(spec.get("tier") or TIER_MODIFY)
    except (TypeError, ValueError):
        tier = TIER_MODIFY
    # Ein selbst geschriebenes Werkzeug wird nie zerstoerend eingestuft:
    # Stufe 3 bleibt den eingebauten Systemwerkzeugen vorbehalten.
    tier = TIER_READ if tier <= TIER_READ else TIER_MODIFY

    def _call(**kwargs):
        try:
            return _normalize(module.run(**kwargs))
        except Exception as exc:  # nie eine Ausnahme nach aussen
            log.exception("Selbst gebautes Werkzeug '%s' fehlgeschlagen", name)
            return False, f"'{name}' ist fehlgeschlagen: {exc}"

    return Tool(
        name=name,
        description=str(spec.get("description") or "").strip()
        or f"Selbst gebautes Werkzeug {name}",
        parameters={k: dict(v) for k, v in params.items()
                    if isinstance(v, dict)},
        required=required,
        func=_call,
        tier=tier,
    )


def install(name: str, description: str, code: str,
            registry=None) -> Tuple[bool, str]:
    """Prueft, speichert und registriert ein Werkzeug. Sofort aktiv."""
    registry = registry or _REGISTRY
    name = str(name or "").strip().lower()
    if not valid_name(name):
        return False, ("Name ungueltig: 2-41 Zeichen, klein, Ziffern und "
                       "Unterstrich, Beginn mit Buchstabe (z.B. 'google_news').")
    code = str(code or "")
    if not code.strip():
        return False, "Der Code ist leer."
    if len(code.encode("utf-8")) > _MAX_CODE_BYTES:
        return False, "Der Code ist zu gross (max. 200 KB)."
    if registry is None:
        return False, "Die Werkstatt ist noch nicht mit der Registry verbunden."
    err = _compile_check(code, name)
    if err:
        return False, err
    if not _has_external_effect(code):
        return False, (
            "Abgelehnt: dieses Werkzeug macht NICHTS (kein Netzaufruf, keine "
            "Datei, kein Prozess) - es gibt nur einen Text zurueck. Ein "
            "Erfolg waere gelogen. Baue den echten Aufruf "
            "(urllib.request.Request/urlopen, json, Tokens aus "
            "jarvis.secrets_store.get) - und wenn ein Zugang fehlt, fordere "
            "ihn zuerst mit request_secret an."
        )
    path = _skill_path(name)
    old = None
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                old = fh.read()
        except OSError:
            old = None
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(code if code.endswith("\n") else code + "\n")
        os.replace(tmp, path)
        module = _import_module(name, path)
        spec = getattr(module, "TOOL", None)
        if not isinstance(spec, dict):
            raise ValueError("Die Datei braucht ein TOOL = {...}-Dict")
        declared = str(spec.get("name") or name).strip().lower()
        if declared != name:
            raise ValueError(
                f"TOOL['name'] ist '{declared}', der Dateiname aber '{name}'")
        if not callable(getattr(module, "run", None)):
            raise ValueError("Es fehlt eine Funktion run(**kwargs)")
        if str(description or "").strip():
            spec["description"] = str(description).strip()
        tool = _make_tool(name, module)
        registry.unregister(name)
        registry.add_external(tool)
    except Exception as exc:
        # Nichts Halbes hinterlassen: alten Stand wiederherstellen.
        try:
            if old is not None:
                with open(path, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(old)
            elif os.path.isfile(path):
                os.remove(path)
        except OSError:
            log.exception("Rollback von Skill '%s' fehlgeschlagen", name)
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False, f"Werkzeug nicht uebernommen: {exc}"
    log.info("Werkzeug '%s' installiert (Stufe %d)", name, tool.tier)
    return True, (
        f"'{name}' ist fertig und ab sofort benutzbar "
        f"(Stufe {tool.tier}: {'nur lesen' if tool.tier == TIER_READ else 'veraendernd'})."
    )


def remove(name: str, registry=None) -> Tuple[bool, str]:
    registry = registry or _REGISTRY
    name = str(name or "").strip().lower()
    if not valid_name(name):
        return False, "Name ungueltig."
    path = _skill_path(name)
    if not os.path.isfile(path):
        return False, f"Es gibt kein Werkzeug '{name}'."
    stamp = time.strftime("%Y%m%d-%H%M%S")
    try:
        shutil.copy2(path, os.path.join(_backup_dir(), f"{name}-{stamp}.py"))
    except OSError:
        pass
    try:
        os.remove(path)
    except OSError as exc:
        return False, f"Datei liess sich nicht loeschen: {exc}"
    if registry is not None:
        registry.unregister(name)
    log.info("Werkzeug '%s' entfernt", name)
    return True, f"'{name}' ist entfernt (Sicherung liegt in skills/_backup)."


def _bundled_skills_dir() -> str:
    """Ordner der mitgelieferten Werkzeuge (Projekt bzw. PyInstaller-Paket)."""
    candidates = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.append(os.path.join(meipass, "skills"))
    root = os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    candidates.append(os.path.join(root, "skills"))
    for path in candidates:
        if os.path.isdir(path):
            return path
    return ""


def sync_bundled_skills() -> List[str]:
    """Kopiert fehlende mitgelieferte Werkzeuge in den Datenordner.

    Auf einem frischen Rechner (neuer JarvisData-Ordner) fehlen sonst die
    mitgelieferten Werkzeuge wie google_kalender/gmail/drive/google_keep,
    obwohl die Dateien im Projekt liegen. Vorhandene Werkzeuge werden nie
    ueberschrieben - selbst gebaute Aenderungen bleiben erhalten.
    """
    source = _bundled_skills_dir()
    if not source:
        return []
    target = skills_dir()
    copied: List[str] = []
    try:
        names = sorted(os.listdir(source))
    except OSError:
        return []
    for filename in names:
        if not filename.endswith(".py") or filename.startswith("_"):
            continue
        src = os.path.join(source, filename)
        dst = os.path.join(target, filename)
        if os.path.exists(dst) or not os.path.isfile(src):
            continue
        try:
            shutil.copyfile(src, dst)
            copied.append(filename[:-3])
        except OSError:
            log.exception("Mitgeliefertes Werkzeug '%s' konnte nicht kopiert "
                          "werden", filename)
    if copied:
        log.info("Mitgelieferte Werkzeuge uebernommen: %s", ", ".join(copied))
    return copied


def load_installed(registry) -> List[str]:
    """Registriert alle vorhandenen Werkzeuge; liefert Fehlertexte."""
    bind(registry)
    errors: List[str] = []
    sync_bundled_skills()
    try:
        files = sorted(f for f in os.listdir(skills_dir())
                       if f.endswith(".py") and not f.startswith("_"))
    except OSError:
        return errors
    for filename in files:
        name = filename[:-3]
        if not valid_name(name):
            continue
        try:
            module = _import_module(name, _skill_path(name))
            tool = _make_tool(name, module)
            registry.unregister(name)
            registry.add_external(tool)
        except Exception as exc:
            log.exception("Werkzeug '%s' konnte nicht geladen werden", name)
            errors.append(f"{name}: {exc}")
    return errors


def describe_all() -> str:
    """Kurzliste aller eigenen Werkzeuge fuer das Modell."""
    if _REGISTRY is None:
        return "Die Werkstatt ist noch nicht verbunden."
    rows: List[str] = []
    for filename in sorted(os.listdir(skills_dir())):
        if not filename.endswith(".py") or filename.startswith("_"):
            continue
        name = filename[:-3]
        tool = _REGISTRY.get(name)
        if tool is None:
            continue
        tier = "nur lesen" if tool.tier == TIER_READ else "veraendernd"
        desc = (tool.description or "").strip().replace("\n", " ")
        rows.append(f"- {name} ({tier}, Parameter: "
                    f"{', '.join(tool.parameters) or 'keine'}): {desc}")
    if not rows:
        return "Noch keine eigenen Werkzeuge vorhanden."
    return "\n".join(rows)


# ---------------------------------------------------------------------------
# Werkzeug-Funktionen (werden in der Registry angemeldet)
# ---------------------------------------------------------------------------
def tool_create(name: str, description: str = "", code: str = "",
                test_args: str = "") -> Tuple[bool, str]:
    ok, message = install(name, description, code)
    if not ok:
        return False, message
    tool = _REGISTRY.get(str(name).strip().lower()) if _REGISTRY else None
    if not tool:
        return True, message
    if not str(test_args or "").strip():
        return True, message + (" Tipp: mit test_args einmal ausprobieren, "
                                "bevor du es im Gespraech anbietest.")
    try:
        args = json.loads(test_args)
        if not isinstance(args, dict):
            raise ValueError("test_args muss ein JSON-Objekt sein")
    except Exception as exc:
        return True, f"{message} (Test uebersprungen: {exc})"
    required = list(tool.required)
    missing = [r for r in required if r not in args]
    if missing:
        return True, (f"{message} (Test uebersprungen: fehlende Parameter "
                      f"{', '.join(missing)})")
    ok_test, result = tool.func(**args)
    status = "Test OK" if ok_test else "Test FEHLGESCHLAGEN"
    return ok_test, f"{message}\n{status}: {result[:1500]}"


def tool_list() -> Tuple[bool, str]:
    return True, describe_all()


def tool_delete(name: str) -> Tuple[bool, str]:
    return remove(name)
