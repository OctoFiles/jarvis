"""Voll-lokales Gedaechtnis (SQLite + FTS5) fuer Jarvis.

Langzeit- (scope='lt') und Kurzzeit-Erinnerungen (scope='st') in EINER
Datenbank unter %JARVIS_ROOT%/data/memory.db. Thread-sicher per Lock;
Ausfuehraufrufe koennen aus GUI-, Agent- und Bridge-Threads kommen.
Ueber FTS5 (Volle-Text-Suche) wird nach Stichworten in Schluessel, Inhalt
und Tags gesucht; fällt FTS5 aus, greift eine LIKE-Suche als Fallback.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

MEMORY_DB = os.path.join(data_dir(), "memory.db")

# Maximale automatisch behaltene Kurzzeit-Konversationseintraege.
SHORT_TERM_MAX = 40
# Maximale Eintraege, die im System-Prompt landen.
CONTEXT_LIMIT = 15
# Maximale Eintraege bei der JSON-Migration.
MEMORY_LIMIT = 500

_LOCK = threading.RLock()
_CONN: Optional[sqlite3.Connection] = None
_FTS_OK = True
_MIGRATED = False


def fts5_available() -> bool:
    """True, wenn Fuer-5 (Volle-Text-Suche) aktive ist."""
    _connect()
    return bool(_FTS_OK)

_SCHEMA_BASE = """
CREATE TABLE IF NOT EXISTS memories (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    key      TEXT NOT NULL,
    content  TEXT NOT NULL,
    tags     TEXT NOT NULL DEFAULT '',
    scope    TEXT NOT NULL DEFAULT 'lt',
    created  REAL NOT NULL,
    updated  REAL NOT NULL,
    uses     INTEGER NOT NULL DEFAULT 0
);
"""

_SCHEMA_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    key, content, tags,
    content='memories',
    content_rowid='id'
);
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, key, content, tags)
    VALUES (new.id, new.key, new.content, new.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, key, content, tags)
    VALUES ('delete', old.id, old.key, old.content, old.tags);
END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, key, content, tags)
    VALUES ('delete', old.id, old.key, old.content, old.tags);
    INSERT INTO memories_fts(rowid, key, content, tags)
    VALUES (new.id, new.key, new.content, new.tags);
END;
"""


def _connect() -> Tuple[sqlite3.Connection, bool]:
    """Oeffnet (einmalig) die Verbindung und legt das Schema an.

    FTS5 wird versucht; falls die SQLite-Build es nicht kann, laeuft der
    Store ohne Voller-Text-Suche (LIKE-Fallback) weiter.
    """
    global _CONN, _FTS_OK, _MIGRATED
    with _LOCK:
        if _CONN is None:
            os.makedirs(data_dir(), exist_ok=True)
            conn = sqlite3.connect(MEMORY_DB, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.executescript(_SCHEMA_BASE)
            try:
                conn.executescript(_SCHEMA_FTS)
                _FTS_OK = True
            except sqlite3.Error:
                _FTS_OK = False
                log.warning("FTS5 nicht verfuegbar - Gedaechtnis nutzt LIKE-Suche.")
            conn.commit()
            _CONN = conn
            if not _MIGRATED:
                _MIGRATED = True
                _migrate_json(conn)
        return _CONN, _FTS_OK


def _migrate_json(conn: sqlite3.Connection) -> None:
    """Uebernimmt einmalig vorhandene Eintraege aus der alten memory.json.

    Key-Value-Paare (subject/detail) wandern als Langzeit-Eintraege in die
    neue SQLite-DB. Die JSON-Datei bleibt unveraendert als Archiv stehen.
    """
    try:
        legacy = os.path.join(data_dir(), "memory.json")
        if not os.path.isfile(legacy):
            return
        count = conn.execute("SELECT COUNT(*) FROM memories WHERE scope='lt'").fetchone()[0]
        if count:
            return  # schon migriert / DB bereits gefuellt
        with open(legacy, "r", encoding="utf-8") as fh:
            raw = json.loads(fh.read())
        entries: List[Tuple[str, str]] = []
        if isinstance(raw, list):
            for e in raw:
                if isinstance(e, dict) and e.get("subject") and e.get("detail"):
                    entries.append((str(e["subject"]), str(e["detail"])))
        elif isinstance(raw, dict):
            entries = [(str(k), str(v)) for k, v in raw.items()]
        now = time.time()
        for subject, detail in entries[:MEMORY_LIMIT]:
            if not subject.strip() or not detail.strip():
                continue
            exists = conn.execute(
                "SELECT 1 FROM memories WHERE lower(key)=lower(?) AND scope='lt'",
                (subject,),
            ).fetchone()
            if exists:
                continue
            conn.execute(
                "INSERT INTO memories(key, content, tags, scope, created, updated) "
                "VALUES (?, ?, '', 'lt', ?, ?)",
                (subject.strip(), detail.strip(), now, now),
            )
        conn.commit()
        if entries:
            log.info(
                "Gedaechtnis migriert: %d alte Eintraege aus memory.json uebernommen",
                len(entries),
            )
    except Exception:
        log.exception("Gedaechtnis-Migration aus memory.json fehlgeschlagen")


def _normalize_tags(tags: Optional[Sequence[str]]) -> str:
    if not tags:
        return ""
    if isinstance(tags, str):
        parts = [t.strip() for t in tags.replace(";", ",").split(",")]
    else:
        parts = []
        for t in tags:
            parts += [p.strip() for p in str(t).replace(";", ",").split(",")]
    seen: Dict[str, bool] = {}
    cleaned = []
    for p in parts:
        if p and p not in seen:
            seen[p] = True
            cleaned.append(p)
    return ", ".join(cleaned[:12])


def _like_pattern(text: str) -> str:
    escaped = (
        (text or "")
        .replace("\\", "\\\\")
        .replace("%", "\\%")
        .replace("_", "\\_")
    )
    return f"%{escaped}%"


def _fts_query(query: str) -> Optional[str]:
    """Baut aus der Freitextanfrage einen FTS5-MATCH-Ausdruck.

    Nur Woerter >= 2 Zeichen; jede Wortform wird per OR verkettet, damit
    schon ein einzelner Treffer in key/content/tags genuegt.
    """
    words = re.findall(r"[\w\u00c0-\u017f]+", query or "", re.UNICODE)
    words = [w for w in words if len(w) >= 2]
    if not words:
        return None
    return " OR ".join(f'"{w.replace(chr(34), chr(39))}"*' for w in words[:12])


def remember(
    key_or_topic: str,
    content: str,
    tags: Optional[Sequence[str]] = None,
    scope: str = "lt",
) -> Tuple[bool, str]:
    """Speichert eine Erinnerung dauerhaft. Ueberschreibt den gleichen
    Schluessel (gleiche Scope), bzw. fuegt einen neuen Eintrag hinzu."""
    key = (key_or_topic or "").strip()
    content = (content or "").strip()
    if not key or not content:
        return False, "Schluessel und Inhalt werden benoetigt."
    if scope not in ("lt", "st", "scratch"):
        scope = "lt"
    now = time.time()
    tag_text = _normalize_tags(tags)
    with _LOCK:
        conn, _ = _connect()
        row = conn.execute(
            "SELECT id FROM memories WHERE lower(key)=lower(?) AND scope=? ORDER BY updated DESC LIMIT 1",
            (key, scope),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE memories SET content=?, tags=?, updated=?, uses=uses+1 WHERE id=?",
                (content, tag_text, now, row[0]),
            )
        else:
            conn.execute(
                "INSERT INTO memories(key, content, tags, scope, created, updated) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (key, content, tag_text, scope, now, now),
            )
        conn.commit()
    log.info("Gedaechtnis (%s): '%s' gespeichert", scope, key)
    return True, f"Gemerk: {key}"


def search(
    query: str = "",
    limit: int = 5,
    scope: str = "",
    min_chars: int = 0,
) -> List[Dict[str, Any]]:
    """Durchsucht das Gedaechtnis (FTS5, sonst LIKE). Gibt Eintraege zurueck."""
    limit = max(1, min(int(limit or 5), 50))
    params: List[Any] = []
    where: List[str] = []
    with _LOCK:
        conn, fts_ok = _connect()
        fts_expr = _fts_query(query) if query else None
        if fts_ok and fts_expr:
            where.append(
                "id IN (SELECT rowid FROM memories_fts WHERE memories_fts MATCH ?)"
            )
            params.append(fts_expr)
        elif query:
            like = _like_pattern(query.strip())
            where.append(
                "(key LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')"
            )
            params += [like, like, like]
        if scope in ("lt", "st", "scratch"):
            where.append("scope = ?")
            params.append(scope)
        if min_chars > 0:
            where.append("length(content) >= ?")
            params.append(int(min_chars))
        sql = "SELECT id, key, content, tags, scope, created, updated, uses FROM memories"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY updated DESC LIMIT ?"
        params.append(limit)
        try:
            rows = conn.execute(sql, params).fetchall()
        except sqlite3.Error:
            # z.B. FTS-Ausdruck ungueltig -> WITHOUT FTS auswerten.
            rows = []
        if not rows and fts_ok and fts_expr:
            # FTS5 findet keine Compound-Woerter (z.B. 'Farbe' in
            # 'Lieblingsfarbe') -> soften LIKE-Fallback.
            like = _like_pattern(query.strip())
            where = [
                "(key LIKE ? ESCAPE '\\' OR content LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')"
            ]
            params = [like, like, like]
            if scope in ("lt", "st", "scratch"):
                where.append("scope = ?")
                params.append(scope)
            if min_chars > 0:
                where.append("length(content) >= ?")
                params.append(int(min_chars))
            sql = "SELECT id, key, content, tags, scope, created, updated, uses FROM memories"
            sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY updated DESC LIMIT ?"
            params.append(limit)
            try:
                rows = conn.execute(sql, params).fetchall()
            except sqlite3.Error:
                rows = []
        entries = [
            {
                "id": r[0],
                "key": r[1],
                "content": r[2],
                "tags": [t for t in (r[3] or "").split(",") if t],
                "scope": r[4],
                "created": r[5],
                "updated": r[6],
                "uses": r[7],
            }
            for r in rows
        ]
    return entries


def recall(query: str = "", limit: int = 5) -> Tuple[bool, str]:
    """Liest relevante Erinnerungen als formatierten Text (fuer Tools)."""
    entries = search(query, limit=limit, scope="")
    if not entries:
        return False, "Ich habe dazu nichts gespeichert."
    lines = []
    for e in entries:
        tag_note = f" [{', '.join(e['tags'])}]" if e["tags"] else ""
        lines.append(f"- {e['key']}: {e['content']}{tag_note}")
    return True, ("Gespeicherte Erinnerungen:\n" + "\n".join(lines))


def forget(key_or_topic: str) -> Tuple[bool, str]:
    """Loescht Eintraege, deren Schluessel oder Inhalt das Stichwort enthaelt."""
    q = (key_or_topic or "").strip().lower()
    if not q:
        return False, "Was soll ich vergessen? Nenne ein Stichwort."
    with _LOCK:
        conn, _ = _connect()
        rows = conn.execute(
            "SELECT id FROM memories WHERE lower(key) LIKE ? ESCAPE '\\' "
            "OR lower(content) LIKE ? ESCAPE '\\'",
            (_like_pattern(q), _like_pattern(q)),
        ).fetchall()
        if not rows:
            return False, f"Nichts gefunden zu '{key_or_topic}'."
        conn.executemany("DELETE FROM memories WHERE id = ?", [(r[0],) for r in rows])
        conn.commit()
    log.info("Gedaechtnis: %d Eintrag(e) zu '%s' geloescht", len(rows), q)
    suffix = "" if len(rows) == 1 else f" ({len(rows)} Eintraege)"
    return True, f"Gelöscht: {key_or_topic}{suffix}"


def forget_all() -> Tuple[bool, str]:
    """Leert das komplette Gedaechtnis (LT + ST)."""
    with _LOCK:
        conn, _ = _connect()
        conn.execute("DELETE FROM memories")
        conn.commit()
    log.info("Gedaechtnis vollstaendig geleert")
    return True, "Gedaechtnis vollstaendig geleert."


def remember_conversation(
    user_text: str,
    assistant_text: str,
    max_st: int = SHORT_TERM_MAX,
) -> Optional[Tuple[bool, str]]:
    """Speichert ein Gesprächspaar als Kurzzeit-Erinnerung (ST).

    Hält den ST-Bestand im Rahmen und entfernt aelteste automatisch.
    """
    user_text = (user_text or "").strip()
    assistant_text = (assistant_text or "").strip()
    if not user_text:
        return None
    content = f"{user_text[:600]}\n-> {assistant_text[:1200]}"
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    msec = int((time.time() % 1) * 1000)
    result = remember(f"Gespräch {stamp}.{msec:03d}", content, tags=["konversation"], scope="st")
    _prune_short_term(max_st)
    return result


def _prune_short_term(max_st: int) -> None:
    max_st = max(10, int(max_st))
    with _LOCK:
        conn, _ = _connect()
        rows = conn.execute(
            "SELECT id FROM memories WHERE scope='st' ORDER BY updated DESC LIMIT -1 OFFSET ?",
            (max_st,),
        ).fetchall()
        if rows:
            conn.executemany("DELETE FROM memories WHERE id = ?", [(r[0],) for r in rows])
            conn.commit()


def memory_context_text(query: str = "", limit: int = CONTEXT_LIMIT) -> str:
    """Kompakter Gedaechtnis-Auszug fuer den System-Prompt (CURRENT_MEMORY).

    Sticht langzeit Relevante + die letzten Kurzzeit-Runden auf und haelt
    das Prompt-Budget klein.
    """
    parts: List[str] = []
    lt = search(query, limit=max(1, int(limit or CONTEXT_LIMIT) - 2), scope="lt")
    for e in lt:
        tag_note = f" [{', '.join(e['tags'])}]" if e["tags"] else ""
        parts.append(f"- {e['key']}: {e['content'][:300]}{tag_note}")

    st = search("", limit=3, scope="st")
    if st:
        conv = []
        for e in st:
            first_line = e["content"].splitlines()[0][:160]
            conv.append(f"  * {first_line}")
        parts.append("Letzter Gesprächs-Kontext:\n" + "\n".join(conv))
    if not parts:
        return ""
    return "CURRENT_MEMORY (relevant für diese Anfrage):\n" + "\n".join(parts)


def count() -> int:
    with _LOCK:
        conn, _ = _connect()
        row = conn.execute("SELECT COUNT(*) FROM memories").fetchone()
        return int(row[0]) if row else 0