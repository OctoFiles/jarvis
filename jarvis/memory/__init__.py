"""Gedaechtnis-System fuer Jarvis (voll-lokal, SQLite + FTS5).

Langzeit-Gedaechtnis (scope='lt', ueberlebt Neustarts) und kurzzeitiges
Gesprächs-Gedaechtnis (scope='st', wird automatisch gepflegt) in einer
Datenbank unter %JARVIS_ROOT%/data/memory.db. API:

- remember(key_or_topic, content, tags=[]) -> (bool, msg)
- recall(query="", limit=5) -> (bool, text)
- forget(key_or_topic) -> (bool, msg)
- search(query="", limit=5, scope="") -> [entry]
- memory_context_text(query="", limit=15) -> fuer die System-Prompt-Injektion
"""
from jarvis.memory.store import (
    MEMORY_DB,
    remember,
    recall,
    forget,
    search,
    remember_conversation,
    forget_all,
    memory_context_text,
)
from jarvis.memory.store import fts5_available as fts5_available

__all__ = [
    "MEMORY_DB",
    "remember",
    "recall",
    "forget",
    "search",
    "remember_conversation",
    "forget_all",
    "memory_context_text",
    "fts5_available",
]