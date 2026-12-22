"""Zweite Hilfe: Jarvis liest und repariert seinen eigenen Code.

Zwei Ebenen:

* **Web-App (Handy/PC-Seite)** - ``bridge/static/*``: Aenderungen landen in
  ``<JarvisData>/static_override/``. Der Web-Server liefert Dateien aus diesem
  Ordner zuerst aus. Wirkung: sofort nach dem Neuladen der Seite, ohne Neubau.
  Damit kann Jarvis einen kaputten Button wirklich selbst reparieren.
* **Python-Quellcode** - ``jarvis/**.py`` (nur im Dev-Betrieb, nicht in der
  EXE): Vor dem Schreiben wird gesichert, danach kompiliert. Schlaegt die
  Syntaxpruefung fehl, wird der alte Stand automatisch zurueckgespielt. Die
  Aenderung wird erst nach einem Neustart aktiv.
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from typing import Optional, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

_STATIC_SUFFIXES = (".js", ".css", ".html", ".htm", ".json", ".svg")
_MAX_BYTES = 400_000


def _pkg_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def static_root() -> str:
    return os.path.join(_pkg_root(), "bridge", "static")


def override_root() -> str:
    path = os.path.join(data_dir(), "static_override")
    os.makedirs(path, exist_ok=True)
    return path


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _clean(name: str) -> str:
    rel = str(name or "").strip().replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    rel = rel.lstrip("/")
    if not rel:
        return ""
    if ".." in rel.split("/") or ":" in rel:
        raise ValueError("Pfad ungueltig (nur relative Pfade im Projekt).")
    return rel


def _static_tail(rel: str) -> Optional[str]:
    """Dateiname innerhalb von bridge/static (oder None)."""
    for prefix in ("bridge/static/", "static/"):
        if rel.startswith(prefix):
            return rel[len(prefix):]
    if "/" not in rel and rel.lower().endswith(_STATIC_SUFFIXES):
        return rel
    return None


def _inside(path: str) -> bool:
    """True, wenn der echte Pfad innerhalb des jarvis-Pakets liegt."""
    try:
        base = os.path.realpath(_pkg_root())
        real = os.path.realpath(path)
        return os.path.commonpath([base, real]) == base
    except (ValueError, OSError):
        return False


def _backup(path: str, rel: str) -> None:
    try:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target_dir = os.path.join(data_dir(), "backups", "self", stamp)
        os.makedirs(target_dir, exist_ok=True)
        flat = rel.replace("/", "__")
        shutil.copy2(path, os.path.join(target_dir, flat))
    except Exception:
        log.exception("Sicherung von %s fehlgeschlagen", rel)


def _read_text(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _listing(rel: str) -> Tuple[bool, str]:
    if rel.startswith("static") or rel.endswith("static/"):
        base = static_root()
        label = "bridge/static/"
    else:
        base = _pkg_root()
        label = "jarvis/"
    try:
        entries = sorted(os.listdir(base))
    except OSError as exc:
        return False, f"Ordner nicht lesbar: {exc}"
    rows = []
    for entry in entries:
        full = os.path.join(base, entry)
        if os.path.isdir(full):
            rows.append(f"{label}{entry}/")
        elif entry.endswith((".py",) + _STATIC_SUFFIXES):
            rows.append(f"{label}{entry} ({os.path.getsize(full)} Bytes)")
    return True, "\n".join(rows) or "Ordner ist leer."


def read_source(name: str) -> Tuple[bool, str]:
    try:
        rel = _clean(name)
    except ValueError as exc:
        return False, str(exc)
    if not rel or rel.endswith("/"):
        return _listing(rel)
    tail = _static_tail(rel)
    if tail is not None:
        override = os.path.join(override_root(), tail)
        if os.path.isfile(override):
            return True, _read_text(override)
        bundled = os.path.join(static_root(), tail)
        if os.path.isfile(bundled):
            return True, _read_text(bundled)
        return False, f"'{tail}' gibt es in der Web-App nicht."
    if not rel.endswith(".py"):
        return False, ("Nur .py-Dateien und die Web-App (static/...) sind "
                       "lesbar. Beispiel: static/app.js oder tools/registry.py")
    path = os.path.join(_pkg_root(), rel)
    if not _inside(path):
        return False, "Pfad liegt ausserhalb von Jarvis."
    real = os.path.realpath(path)
    if not os.path.isfile(real):
        return False, f"'{rel}' existiert nicht."
    return True, _read_text(real)


def write_source(name: str, content: str) -> Tuple[bool, str]:
    try:
        rel = _clean(name)
    except ValueError as exc:
        return False, str(exc)
    content = str(content or "")
    if not rel or not content.strip():
        return False, "Name und Inhalt duerfen nicht leer sein."
    if len(content.encode("utf-8")) > _MAX_BYTES:
        return False, "Inhalt zu gross (max. 400 KB)."
    tail = _static_tail(rel)
    if tail is not None:
        target = os.path.join(override_root(), tail)
        os.makedirs(os.path.dirname(target) or override_root(), exist_ok=True)
        try:
            with open(target, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(content)
        except OSError as exc:
            return False, f"Schreiben fehlgeschlagen: {exc}"
        log.info("Web-App-Datei ueberschrieben: %s", tail)
        return True, (
            f"'{tail}' ist geaendert und wird ab dem naechsten Neuladen der "
            "Seite ausgeliefert (kein Neustart noetig)."
        )
    if not rel.endswith(".py"):
        return False, ("Nur .py-Dateien und die Web-App (static/...) sind "
                       "schreibbar.")
    if frozen():
        return False, (
            "Der Python-Teil steckt im Programmpaket (Jarvis.exe) und ist zur "
            "Laufzeit nicht aenderbar. Die Web-App kann ich live reparieren "
            "(static/app.js, style.css ...); fuer Python-Aenderungen muss die "
            "EXE neu gebaut werden. Fuer neue Faehigkeiten nimm create_tool."
        )
    path = os.path.join(_pkg_root(), rel)
    if not _inside(path):
        return False, "Pfad liegt ausserhalb von Jarvis."
    real = os.path.realpath(path)
    backup_text = None
    if os.path.isfile(real):
        _backup(real, rel)
        backup_text = _read_text(real)
    try:
        with open(real, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        compile(content, rel, "exec")
    except Exception as exc:
        if backup_text is not None:
            try:
                with open(real, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(backup_text)
            except OSError:
                log.exception("Rollback von %s fehlgeschlagen", rel)
            return False, f"{exc} - alter Stand wiederhergestellt."
        try:
            os.remove(real)
        except OSError:
            pass
        return False, f"{exc} - Datei nicht geschrieben."
    log.info("Quellcode geaendert: %s", rel)
    return True, (f"'{rel}' ist gespeichert und kompiliert. Wirksam nach "
                  "einem Neustart von Jarvis.")
