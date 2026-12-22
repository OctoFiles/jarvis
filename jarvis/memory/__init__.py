"""Gedaechtnis-System fuer Jarvis (voll-lokal, SQLite + FTS5).

Langzeit-Gedaechtnis (scope='lt', ueberlebt Neustarts), kurzzeitiges
Gesprächs-Gedaechtnis (scope='st', wird automatisch gepflegt) und verdichtete
Gespraechs-Zusammenfassungen (scope='summary') in einer Datenbank unter
%JARVIS_ROOT%/data/memory.db. API:

- remember(key_or_topic, content, tags=[]) -> (bool, msg)
- recall(query="", limit=5) -> (bool, text)
- forget(key_or_topic) -> (bool, msg)
- search(query="", limit=5, scope="") -> [entry]
- memory_context_text(query="", limit=5, token_limit=320) -> System-Prompt
- relevant_memories(query="", limit=5) -> relevanz-sortierte Eintraege
- consolidate_memories(summarize=True) -> Duplikate/Altlasten zusammenfuehren
- summarize_old_conversations(keep=0, force=True) -> alte ST-Runden verdichten
- record_conversation_summary(summary) -> rollende Zusammenfassung speichern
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
    relevant_memories,
    consolidate_memories,
    summarize_old_conversations,
    record_conversation_summary,
    estimate_tokens,
    SUMMARY_SCOPE,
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
    "relevant_memories",
    "consolidate_memories",
    "summarize_old_conversations",
    "record_conversation_summary",
    "estimate_tokens",
    "SUMMARY_SCOPE",
    "fts5_available",
]
