"""Kompatibilitaets-Shim: altes memory_store -> neues jarvis.memory.

Alle bisherigen Aufrufer (Registry-Tools remember/recall/forget_memory und
system_prompt.py) importieren dieses Modul. Die eigentliche Logik liegt
jetzt in jarvis/memory (SQLite + FTS5). Diese Datei reicht nur durch.
"""
from __future__ import annotations

import os
from typing import List, Optional, Tuple

from jarvis.config.settings import data_dir
from jarvis.memory.store import (
    forget,
    forget_all,
    memory_context_text as _memory_context_text,
    recall,
    remember,
)
from jarvis.utils.logger import log

APP_DIR = data_dir()
MEMORY_FILE = os.path.join(APP_DIR, "memory.json")  # nur noch Archiv-Referenz
MEMORY_LIMIT = 300
MAX_CONTEXT_ENTRIES = 50

# Alias fuer Code, der weiterhin auf die neuen Namen zaehlt.
from jarvis.memory.store import remember_conversation as remember_conversation  # noqa: E402,F401

__all__ = [
    "remember",
    "recall",
    "forget_memory",
    "memory_context_text",
    "remember_conversation",
    "forget_all",
]


def load_memory() -> List[dict]:
    """Liest alle Langzeit-Eintraege als Dictionaries (Kompatibilitaet)."""
    from jarvis.memory.store import search
    entries = []
    for e in search("", limit=500, scope="lt"):
        entries.append({
            "subject": e["key"],
            "detail": e["content"],
            "ts": e["updated"],
        })
    return entries


def save_memory(entries: List[dict]) -> None:
    """Ersetzt den Langzeit-Bestand (Kompatibilitaet, wird selten genutzt)."""
    try:
        from jarvis.memory import store as _mem
        now = _mem.time.time()
        # Gleiche Schluessel (ohne Gross/Klein-Unterschied) nur einmal, der
        # letzte Stand gewinnt - wie bei remember(). Sonst entstehen Dubletten.
        deduped = {}
        for e in entries[-MEMORY_LIMIT:]:
            key = str(e.get("subject") or "").strip()
            detail = str(e.get("detail") or "").strip()
            if not key or not detail:
                continue
            ts = e.get("ts")
            try:
                stamp = float(ts) if ts is not None else now
            except (TypeError, ValueError):
                stamp = now
            deduped[key.lower()] = (key, detail, stamp, stamp)
        rows = list(deduped.values())
        with _mem._LOCK:
            _conn, _ = _mem._connect()
            try:
                _conn.execute("DELETE FROM memories WHERE scope='lt'")
                _conn.executemany(
                    "INSERT INTO memories(key, content, tags, scope, created, updated) "
                    "VALUES (?, ?, '', 'lt', ?, ?)",
                    rows,
                )
                _conn.commit()
            except Exception:
                _conn.rollback()
                raise
    except Exception:
        log.exception("Langzeit-Gedaechtnis konnte nicht gespeichert werden")


def forget_memory(subject: str = "") -> Tuple[bool, str]:
    return forget(subject)


def memory_context_text() -> str:
    return _memory_context_text("")