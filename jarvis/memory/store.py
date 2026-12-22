"""Voll-lokales Gedaechtnis (SQLite + FTS5) fuer Jarvis.

Langzeit- (scope='lt'), Kurzzeit-Erinnerungen (scope='st') und verdichtete
Gesprächs-Zusammenfassungen (scope='summary') in EINER Datenbank unter
%JARVIS_ROOT%/data/memory.db. Thread-sicher per Lock; Ausfuehraufrufe koennen
aus GUI-, Agent- und Bridge-Threads kommen. Ueber FTS5 (Volle-Text-Suche) wird
nach Stichworten in Schluessel, Inhalt und Tags gesucht; faellt FTS5 aus,
greift eine LIKE-Suche als Fallback.

Schritt 11:
- Automatischer Abruf der 3 bis 5 relevantesten Erinnerungen mit Token-Limit.
- Aeltere Gespraechsrunden werden verdichtet in einer rollenden
  Zusammenfassung gespeichert, statt still geloescht zu werden.
- Doppelte und veraltete Eintraege werden konservativ zusammengefuehrt.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

MEMORY_DB = os.path.join(data_dir(), "memory.db")

# Maximale automatisch behaltene Kurzzeit-Konversationseintraege.
SHORT_TERM_MAX = 40
# Automatischer Abruf: 3 bis 5 relevanteste Eintraege, hartes Token-Budget.
CONTEXT_MIN_RESULTS = 3
CONTEXT_MAX_RESULTS = 5
CONTEXT_LIMIT = CONTEXT_MAX_RESULTS
CONTEXT_TOKEN_LIMIT = 320
# Maximale Eintraege bei der JSON-Migration.
MEMORY_LIMIT = 500
# Verdichtung alter Gespraeche: ab > SUMMARY_TRIGGER ST-Eintraegen werden die
# aeltesten bis auf SUMMARY_KEEP_ST Stueck zusammengefasst.
SUMMARY_SCOPE = "summary"
SUMMARY_KEY = "Gesprächszusammenfassung"
SUMMARY_TRIGGER = 8
SUMMARY_KEEP_ST = 5
SUMMARY_MAX_BULLETS = 24
SUMMARY_MAX_CHARS = 2400
SUMMARY_CHUNK_THRESHOLD = 8
SUMMARY_CHUNK_SIZE = 8
SCRATCH_TTL_SECONDS = 7 * 24 * 3600

_VALID_SCOPES = ("lt", "st", "scratch", "summary")

# Fuellwoerter, die fuer die Relevanzbewertung von Erinnerungen nichts
# aussagen. "Wie geht es dir?" besteht nur daraus und zieht so nicht laufend
# zufaellige Kurzzeit-Gespraeche in den Small-Talk-Prompt.
_CONTEXT_STOPWORDS = {
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem",
    "einer", "und", "oder", "aber", "mit", "von", "vom", "zum", "zur", "auf",
    "aus", "bei", "beim", "nach", "fuer", "für", "ueber", "über", "unter",
    "ist", "sind", "war", "waren", "sein", "bin", "bist", "hat", "habe",
    "hast", "hatte", "haben", "ich", "du", "er", "sie", "es", "wir", "mir",
    "dir", "mich", "dich", "uns", "mein", "meine", "meinen", "meinem",
    "meiner", "dein", "deine", "deinen", "wie", "was", "wer", "wo", "wann",
    "warum", "wieso", "weshalb", "geht", "gehts", "mal", "bitte", "jetzt",
    "noch", "schon", "auch", "sehr", "dann", "doch", "nur", "im", "in", "am",
    "an", "zu", "man", "kann", "kannst", "konnte", "koennte", "möchte",
    "moechte", "mehr", "immer", "nicht", "kein", "keine", "keinen", "dieser",
    "diese", "dieses", "hey", "hallo", "jarvis",
}

_LOCK = threading.RLock()
_CONN: Optional[sqlite3.Connection] = None
_FTS_OK = True
_MIGRATED = False


def estimate_tokens(text: str) -> int:
    """Konservative Token-Schaetzung (~3 Zeichen pro Token, mind. 1).

    Deutsche Texte brauchen eher mehr als 4 Zeichen/Token; 3 Zeichen/Token
    ist deshalb eine sichere Obergrenze fuer das Prompt-Budget.
    """
    raw = str(text or "")
    if not raw:
        return 0
    return max(1, (len(raw) + 2) // 3)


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
            # Automatische Pflege beim Verbindungsaufbau: Dubletten/Altlasten
            # zusammenfuehren und alte ST-Bestaende verdichten, damit auch ein
            # grosser Altbestand ohne manuellen Aufruf aufgeraeumt wird.
            try:
                _maintenance_locked(conn, summarize=True)
                conn.commit()
            except Exception:
                log.exception("Gedaechtnis: automatische Pflege fehlgeschlagen")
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


def _merge_tags(*tag_texts: str) -> str:
    seen: Dict[str, str] = {}
    for raw in tag_texts:
        for part in str(raw or "").split(","):
            p = part.strip()
            if p and p.lower() not in seen:
                seen[p.lower()] = p
    return ", ".join(list(seen.values())[:12])


def _norm_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _query_keywords(text: str) -> List[str]:
    words = re.findall(r"[a-z0-9\u00e4\u00f6\u00fc\u00df]+", (text or "").lower())
    out: List[str] = []
    for word in words:
        # Zahlen (auch einstellig) sind oft entscheidend ("Fakt 0", "17*4").
        if (len(word) < 3 and not word.isdigit()) or word in _CONTEXT_STOPWORDS or word in out:
            continue
        out.append(word)
    return out[:10]


def _has_word(word: str, hay_lower: str) -> bool:
    """Ganzes Wort treffen - "Auto" trifft nicht "Autobahn"."""
    if not word:
        return False
    return re.search(
        r"(?<![a-z0-9\u00e4\u00f6\u00fc\u00df])" + re.escape(word)
        + r"(?![a-z0-9\u00e4\u00f6\u00fc\u00df])",
        hay_lower,
    ) is not None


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


def _row_to_entry(r: Sequence[Any]) -> Dict[str, Any]:
    return {
        "id": r[0],
        "key": r[1],
        "content": r[2],
        "tags": [t.strip() for t in (r[3] or "").split(",") if t.strip()],
        "scope": r[4],
        "created": r[5],
        "updated": r[6],
        "uses": r[7],
    }


def _fetch_rows(conn: sqlite3.Connection, sql: str,
                params: Sequence[Any] = ()) -> List[Dict[str, Any]]:
    rows = conn.execute(sql, params).fetchall()
    return [_row_to_entry(r) for r in rows]


def _dedupe_rows_locked(conn: sqlite3.Connection,
                        scopes: Sequence[str]) -> int:
    """Fuehrt doppelte Eintraege zusammen (gleicher Schluessel ODER Inhalt).

    Konservativ: nur exakt normalisierte Gleichheit (Whitespace/Case), keine
    inhaltliche Vermutung. Neuester Inhalt und vereinigte Tags bleiben
    erhalten; bei Langzeit-Eintraegen bleibt der stabile (aelteste) Schluessel.
    Gibt die Zahl geloeschter Duplikate zurueck.
    """
    scopes = [s for s in scopes if s in _VALID_SCOPES]
    if not scopes:
        return 0
    placeholders = ",".join("?" for _ in scopes)
    rows = _fetch_rows(
        conn,
        "SELECT id, key, content, tags, scope, created, updated, uses "
        f"FROM memories WHERE scope IN ({placeholders}) "
        "ORDER BY updated DESC, id DESC",
        tuple(scopes),
    )
    if len(rows) < 2:
        return 0
    removed = 0
    for scope in scopes:
        scoped = [r for r in rows if r["scope"] == scope]
        if len(scoped) < 2:
            continue
        parent = list(range(len(scoped)))

        def find(i: int) -> int:
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        by_key: Dict[str, int] = {}
        by_content: Dict[str, int] = {}
        for i, row in enumerate(scoped):
            nk = _norm_text(row["key"])
            if nk:
                if nk in by_key:
                    union(i, by_key[nk])
                else:
                    by_key[nk] = i
            nc = _norm_text(row["content"])
            if nc:
                if nc in by_content:
                    union(i, by_content[nc])
                else:
                    by_content[nc] = i
        groups: Dict[int, List[Dict[str, Any]]] = {}
        for i, row in enumerate(scoped):
            groups.setdefault(find(i), []).append(row)
        for members in groups.values():
            if len(members) < 2:
                continue
            if scope == "st":
                keeper = max(members, key=lambda r: (r["updated"], r["id"]))
            else:
                keeper = min(members, key=lambda r: (r["created"], r["id"]))
            newest = max(members, key=lambda r: (r["updated"], r["id"]))
            content = newest["content"]
            tags = _merge_tags(*(m["tags"] and ",".join(m["tags"]) or ""
                                 for m in members))
            uses = sum(int(m.get("uses") or 0) for m in members)
            created = min(float(m["created"]) for m in members)
            updated = max(float(m["updated"]) for m in members)
            conn.execute(
                "UPDATE memories SET content=?, tags=?, created=?, updated=?, "
                "uses=? WHERE id=?",
                (content, tags, created, updated, uses, keeper["id"]),
            )
            delete_ids = [(m["id"],) for m in members if m["id"] != keeper["id"]]
            conn.executemany("DELETE FROM memories WHERE id=?", delete_ids)
            removed += len(delete_ids)
    return removed


def remember(
    key_or_topic: str,
    content: str,
    tags: Optional[Sequence[str]] = None,
    scope: str = "lt",
) -> Tuple[bool, str]:
    """Speichert eine Erinnerung dauerhaft. Ueberschreibt den gleichen
    Schluessel (gleiche Scope), bzw. fuegt einen neuen Eintrag hinzu.

    Doppelte Inhalte mit anderem Schluessel werden sofort konservativ
    zusammengefuehrt (Schritt 11).
    """
    key = (key_or_topic or "").strip()
    content = (content or "").strip()
    if not key or not content:
        return False, "Schluessel und Inhalt werden benoetigt."
    if scope not in _VALID_SCOPES:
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
        if scope != "scratch":
            _dedupe_rows_locked(conn, (scope,))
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
    limit = max(1, min(int(limit or 5), 500))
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
        if scope in _VALID_SCOPES:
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
            if scope in _VALID_SCOPES:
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
        entries = [_row_to_entry(r) for r in rows]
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
    """Leert das komplette Gedaechtnis (LT + ST + Zusammenfassungen)."""
    with _LOCK:
        conn, _ = _connect()
        conn.execute("DELETE FROM memories")
        conn.commit()
    log.info("Gedaechtnis vollstaendig geleert")
    return True, "Gedaechtnis vollstaendig geleert."


def _conversation_parts(content: str) -> Tuple[str, str]:
    lines = [re.sub(r"\s+", " ", line).strip()
             for line in str(content or "").splitlines() if line.strip()]
    if not lines:
        return "", ""
    user = lines[0]
    answer = re.sub(r"^->\s*", "", " ".join(lines[1:]))
    return user, answer


def _conversation_bullet(content: str) -> str:
    user, answer = _conversation_parts(content)
    if not user:
        return ""
    return f"- {user[:120]}" + (f" -> {answer[:160]}" if answer else "")


def _summarize_rows_bullets(rows_newest_first: Sequence[Sequence[Any]]) -> List[str]:
    """Alle alten ST-Runden in Bullets ueberfuehren (grosse Stapel gechunked).

    Bei <= SUMMARY_CHUNK_THRESHOLD Runden wird jede Runde einzeln knapp
    zusammengefasst; groessere Bestaende werden in 8er-Chunks verdichtet,
    sodass jede Runde in einem Bullet erhalten bleibt, bevor geloescht wird.
    """
    chronological = list(reversed(list(rows_newest_first)))
    bullets: List[str] = []
    if len(chronological) <= SUMMARY_CHUNK_THRESHOLD:
        for _id, content in chronological:
            bullet = _conversation_bullet(content)
            if bullet:
                bullets.append(bullet)
    else:
        for start in range(0, len(chronological), SUMMARY_CHUNK_SIZE):
            chunk = chronological[start:start + SUMMARY_CHUNK_SIZE]
            parts: List[str] = []
            for _id, content in chunk:
                user, answer = _conversation_parts(content)
                if not user:
                    continue
                piece = user[:55]
                if answer:
                    piece += " -> " + answer[:70]
                parts.append(piece)
            if parts:
                bullets.append("- " + "; ".join(parts))  # wird unten gekuerzt
    deduped: List[str] = []
    seen: set[str] = set()
    for bullet in bullets:
        bullet = re.sub(r"\s+", " ", bullet).strip()
        if len(bullet) > 340:
            bullet = bullet[:337].rstrip() + "..."
        norm = _norm_text(bullet.lstrip("- ").strip())
        if not norm or norm in seen:
            continue
        seen.add(norm)
        deduped.append(bullet)
    return deduped


def _merge_summary_bullets_locked(conn: sqlite3.Connection,
                                  new_bullets: Sequence[str]) -> bool:
    """Rollende Zusammenfassung aktualisieren (Bullets entdoppeln, kuerzen)."""
    cleaned: List[str] = []
    for raw in new_bullets:
        text = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not text:
            continue
        if not text.startswith("- "):
            text = "- " + text.lstrip("-•* ").strip()
        if len(text) < 4:
            continue
        cleaned.append(text[:360])
    existing = conn.execute(
        "SELECT id, content, created, uses FROM memories "
        "WHERE scope='summary' AND lower(key)=lower(?) "
        "ORDER BY updated DESC LIMIT 1",
        (SUMMARY_KEY,),
    ).fetchone()
    combined: List[str] = []
    if existing is not None:
        combined.extend(str(existing[1] or "").splitlines())
    combined.extend(cleaned)
    deduped: List[str] = []
    seen: Dict[str, int] = {}
    for bullet in combined:
        key = _norm_text(bullet.lstrip("- ").strip())
        if not key:
            continue
        if key in seen:
            # Neueste Formulierung gewinnt, Reihenfolge bleibt kompakt.
            deduped[seen[key]] = bullet
        else:
            seen[key] = len(deduped)
            deduped.append(bullet)
    # Ueberlauf nicht still wegwerfen: aelteste Bullets paarweise zu einem
    # komprimierten Bullet verschmelzen (beide Teile bleiben als Gist erhalten).
    while deduped and (
        len(deduped) > SUMMARY_MAX_BULLETS
        or len("\n".join(deduped)) > SUMMARY_MAX_CHARS
    ):
        if len(deduped) == 1:
            deduped[0] = deduped[0][:SUMMARY_MAX_CHARS].rstrip()
            break
        first = deduped[0].lstrip("- ").strip()[:150]
        second = deduped[1].lstrip("- ").strip()[:150]
        merged = "- " + first.rstrip() + " | " + second.rstrip()
        deduped = [merged] + deduped[2:]
    if not deduped:
        return False
    content = "\n".join(deduped)[-SUMMARY_MAX_CHARS:]
    now = time.time()
    tags = "zusammenfassung, konversation"
    if existing is not None:
        conn.execute(
            "UPDATE memories SET content=?, tags=?, updated=?, uses=uses+1 WHERE id=?",
            (content, tags, now, existing[0]),
        )
    else:
        conn.execute(
            "INSERT INTO memories(key, content, tags, scope, created, updated, uses) "
            "VALUES (?, ?, ?, ?, ?, ?, 1)",
            (SUMMARY_KEY, content, tags, SUMMARY_SCOPE, now, now),
        )
    return True


def _summarize_old_conversations_locked(
    conn: sqlite3.Connection,
    threshold: Optional[int] = SUMMARY_TRIGGER,
    keep: int = SUMMARY_KEEP_ST,
) -> int:
    """Aelteste ST-Runden in die rollende Zusammenfassung ueberfuehren."""
    rows = conn.execute(
        "SELECT id, content FROM memories WHERE scope='st' "
        "ORDER BY updated DESC, id DESC"
    ).fetchall()
    if not rows:
        return 0
    keep = max(0, int(keep))
    if threshold is not None and len(rows) <= max(0, int(threshold)):
        return 0
    if len(rows) <= keep:
        return 0
    old_rows = rows[keep:] if keep > 0 else rows
    if not old_rows:
        return 0
    bullets = _summarize_rows_bullets(old_rows)
    if bullets:
        if not _merge_summary_bullets_locked(conn, bullets):
            return 0
    conn.executemany(
        "DELETE FROM memories WHERE id=?",
        [(r[0],) for r in old_rows],
    )
    return len(old_rows)


def remember_conversation(
    user_text: str,
    assistant_text: str,
    max_st: int = SHORT_TERM_MAX,
    origin: str = "unknown",
) -> Optional[Tuple[bool, str]]:
    """Speichert ein Gesprächspaar als Kurzzeit-Erinnerung (ST).

    Hält den ST-Bestand im Rahmen: doppelte Runden werden zusammengefuehrt,
    aeltere Runden ab SUMMARY_TRIGGER automatisch zu einer rollenden
    Zusammenfassung verdichtet und erst danach (falls noetig) gekuerzt.
    """
    origin = str(origin or "unknown").strip().lower()
    if origin == "internal":
        return None
    user_text = (user_text or "").strip()
    assistant_text = (assistant_text or "").strip()
    if not user_text:
        return None
    content = f"{user_text[:600]}\n-> {assistant_text[:1200]}"
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    msec = int((time.time() % 1) * 1000)
    # Eindeutiger Schluessel: mehrere Runden in derselben Millisekunde durften
    # sich nicht mehr gegenseitig ueberschreiben.
    key = f"Gespräch {stamp}.{msec:03d} {secrets.token_hex(2)}"
    result = remember(key, content, tags=["konversation"], scope="st")
    effective_max = max(10, int(max_st))
    keep = min(SUMMARY_KEEP_ST, max(1, effective_max - 1))
    with _LOCK:
        conn, _ = _connect()
        _dedupe_rows_locked(conn, ("st",))
        _summarize_old_conversations_locked(
            conn, threshold=min(SUMMARY_TRIGGER, effective_max), keep=keep)
        conn.commit()
    _prune_short_term(effective_max)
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


def summarize_old_conversations(
    keep: int = 0, force: bool = True
) -> Tuple[bool, str]:
    """Verdichtet aeltere Kurzzeit-Runden manuell/gefuerzt zur Zusammenfassung."""
    with _LOCK:
        conn, _ = _connect()
        count = _summarize_old_conversations_locked(
            conn,
            threshold=None if force else SUMMARY_TRIGGER,
            keep=keep,
        )
        conn.commit()
    if count <= 0:
        return False, "Keine aelteren Gespraechsteile zum Zusammenfassen."
    log.info("Gedaechtnis: %d Gespraechsrunde(n) zusammengefasst", count)
    return True, f"{count} Gespraechsrunde(n) zusammengefasst."


def record_conversation_summary(summary: str) -> Tuple[bool, str]:
    """Uebernimmt eine (z.B. per LLM erzeugte) Gespraechs-Zusammenfassung.

    Mehrere Aufrufe werden zu einer rollenden, entdoppelten Zusammenfassung
    im scope='summary' zusammengefuehrt.
    """
    raw = str(summary or "").strip()
    if not raw:
        return False, "Leere Zusammenfassung."
    bullets = [line.strip() for line in raw.splitlines() if line.strip()]
    if not bullets:
        return False, "Leere Zusammenfassung."
    with _LOCK:
        conn, _ = _connect()
        _merge_summary_bullets_locked(conn, bullets)
        _dedupe_rows_locked(conn, (SUMMARY_SCOPE,))
        conn.commit()
    log.info("Gedaechtnis: Gespraechszusammenfassung aktualisiert")
    return True, "Zusammenfassung gespeichert."


def _maintenance_locked(conn: sqlite3.Connection,
                        summarize: bool = True) -> Dict[str, int]:
    """Gemeinsame Pflege: Dubletten, alte scratch-Notizen, alte ST-Runden."""
    removed = _dedupe_rows_locked(conn, ("lt", "st", SUMMARY_SCOPE))
    cur = conn.execute(
        "DELETE FROM memories WHERE scope='scratch' AND updated < ?",
        (time.time() - SCRATCH_TTL_SECONDS,),
    )
    stale_scratch = max(0, int(cur.rowcount or 0))
    summarized = 0
    if summarize:
        summarized = _summarize_old_conversations_locked(conn)
        removed += _dedupe_rows_locked(conn, ("lt", "st", SUMMARY_SCOPE))
    return {
        "removed_duplicates": int(removed),
        "summarized": int(summarized),
        "stale_removed": int(stale_scratch),
    }


def consolidate_memories(summarize: bool = True) -> Dict[str, int]:
    """Fuehrt Duplikate zusammen und bereinigt veraltete Eintraege.

    - exakte inhaltliche/key-Duplikate in lt/st/summary werden gemergt
    - alte scratch-Notizen (> 7 Tage) werden entfernt
    - aeltere ST-Runden werden (falls summarize=True) verdichtet
    Laeuft zusaetzlich automatisch beim Verbindungsaufbau (_connect).
    """
    with _LOCK:
        conn, _ = _connect()
        stats = _maintenance_locked(conn, summarize=summarize)
        conn.commit()
    return stats


def relevant_memories(
    query: str = "", limit: int = CONTEXT_MAX_RESULTS
) -> List[Dict[str, Any]]:
    """Liefert die 1 bis 5 relevantesten Erinnerungen fuer eine Anfrage.

    Relevanz = Stichwort-Treffer in Schluessel/Inhalt/Tags, gewichtet nach
    Scope (Langzeit/Zusammenfassung vor Kurzzeit), Nutzung und Aktualitaet.
    Hat die Anfrage keine inhaltlichen Stichworte (Small Talk), werden nur
    langfristige Fakten/Zusammenfassungen genommen; bei leerer Anfrage die
    neuesten Eintraege. So bleiben 3 bis 5 Eintraege das Ziel, ohne bei
    "Wie geht es dir?" zufaellige Testgespraeche einzublenden.
    """
    limit = max(1, min(int(limit or CONTEXT_MAX_RESULTS), CONTEXT_MAX_RESULTS))
    q = str(query or "").strip()
    keywords = _query_keywords(q)
    scope_bonus = {"lt": 2.0, "summary": 1.5, "st": 0.8, "scratch": 0.0}
    now = time.time()
    recent_lt: List[Dict[str, Any]] = []
    with _LOCK:
        conn, _ = _connect()
        if keywords:
            clauses: List[str] = []
            params: List[Any] = []
            for kw in keywords:
                like = _like_pattern(kw)
                clauses.append(
                    "(lower(key) LIKE ? ESCAPE '\\' OR lower(content) LIKE ? ESCAPE '\\' "
                    "OR lower(tags) LIKE ? ESCAPE '\\')"
                )
                params += [like, like, like]
            entries = _fetch_rows(
                conn,
                "SELECT id, key, content, tags, scope, created, updated, uses "
                "FROM memories WHERE scope IN ('lt','st','summary') AND ("
                + " OR ".join(clauses) + ") ORDER BY updated DESC, id DESC LIMIT 2000",
                tuple(params),
            )
            recent_lt = _fetch_rows(
                conn,
                "SELECT id, key, content, tags, scope, created, updated, uses "
                "FROM memories WHERE scope='lt' "
                "ORDER BY updated DESC, id DESC LIMIT 300",
            )
        else:
            entries = _fetch_rows(
                conn,
                "SELECT id, key, content, tags, scope, created, updated, uses "
                "FROM memories WHERE scope IN ('lt','st','summary') "
                "ORDER BY updated DESC, id DESC LIMIT 500",
            )
            recent_lt = [e for e in entries if e.get("scope") == "lt"][:300]

    def score(entry: Dict[str, Any], overlap: int) -> float:
        age_days = max(0.0, now - float(entry.get("updated") or 0)) / 86400.0
        recency = max(0.0, 1.0 - age_days / 30.0) * 0.5
        return (
            overlap * 10.0
            + scope_bonus.get(entry.get("scope", ""), 0.0)
            + min(int(entry.get("uses") or 0), 5) * 0.4
            + recency
        )

    seen_content: set[str] = set()

    def add(selected: List[Dict[str, Any]], entry: Dict[str, Any]) -> bool:
        norm = _norm_text(entry.get("content", ""))
        if norm in seen_content:
            return False
        seen_content.add(norm)
        selected.append(entry)
        return True

    selected: List[Dict[str, Any]] = []
    if keywords:
        scored: List[Tuple[float, Dict[str, Any]]] = []
        for entry in entries:
            hay = " ".join([
                str(entry.get("key") or ""),
                str(entry.get("content") or ""),
                " ".join(entry.get("tags") or []),
            ]).lower()
            overlap = sum(1 for kw in keywords if _has_word(kw, hay))
            if overlap:
                scored.append((score(entry, overlap), entry))
        scored.sort(key=lambda pair: (pair[0], float(pair[1].get("updated") or 0)),
                    reverse=True)
        for _sc, entry in scored:
            if len(selected) >= limit:
                break
            add(selected, entry)
        minimum = min(CONTEXT_MIN_RESULTS, limit)
        if len(selected) < minimum:
            # Zu wenig Stichwort-Treffer: mit kurzen, aktuellen langfristigen
            # Fakten auffuellen. Teilstring-Treffer wie "Autobahn" zu "Auto"
            # und lange Zusammenfassungen bleiben draussen.
            for entry in recent_lt:
                if len(selected) >= minimum:
                    break
                if len(str(entry.get("content") or "")) > 400:
                    continue
                hay = " ".join([
                    str(entry.get("key") or ""),
                    str(entry.get("content") or ""),
                    " ".join(entry.get("tags") or []),
                ]).lower()
                if any(kw in hay for kw in keywords):
                    continue
                add(selected, entry)
    elif not q:
        target = min(CONTEXT_MIN_RESULTS, limit)
        for entry in entries:
            if len(selected) >= target:
                break
            add(selected, entry)
    else:
        # Reine Begruessung/Small Talk: nur 3 dauerhafte Fakten (scope='lt'),
        # weder Kurzzeit-Geplauder noch lange Gespraechs-Zusammenfassungen.
        target = min(CONTEXT_MIN_RESULTS, limit)
        for entry in entries:
            if len(selected) >= target:
                break
            if entry.get("scope") == "lt":
                add(selected, entry)
    return selected


def memory_context_text(
    query: str = "",
    limit: int = CONTEXT_LIMIT,
    token_limit: int = CONTEXT_TOKEN_LIMIT,
) -> str:
    """Kompakter Gedaechtnis-Auszug fuer den System-Prompt (CURRENT_MEMORY).

    Liefert automatisch die 3 bis 5 relevantesten Erinnerungen innerhalb des
    harten Token-Limits (Schaetzung ~4 Zeichen/Token). Der Block wird im
    System-Prompt ganz ans Ende gesetzt, damit der Prefix-Cache stabil bleibt.
    """
    try:
        token_limit = max(1, int(token_limit or CONTEXT_TOKEN_LIMIT))
    except (TypeError, ValueError):
        token_limit = CONTEXT_TOKEN_LIMIT
    if token_limit < 16:
        return ""
    entries = relevant_memories(query, limit=limit)
    if not entries:
        return ""
    header = "CURRENT_MEMORY (relevant für diese Anfrage):"
    char_budget = token_limit * 3
    lines: List[str] = [header]
    used = len(header)
    for idx, entry in enumerate(entries):
        raw_content = str(entry.get("content") or "")
        if entry.get("scope") == SUMMARY_SCOPE:
            bullets = [line.strip().lstrip("- ").strip()
                       for line in raw_content.splitlines() if line.strip()]
            content = " | ".join(bullets)[:220]
        else:
            content = re.sub(r"\s+", " ", raw_content).strip()[:260]
        tags = entry.get("tags") or []
        tag_note = ""
        if tags and entry.get("scope") != SUMMARY_SCOPE:
            tag_note = f" [{', '.join(tags[:2])}]"
        prefix = f"- {entry.get('key', '')}: "
        line = prefix + content + tag_note
        remaining = char_budget - used - 1
        if remaining <= 0:
            break
        if len(line) > remaining:
            suffix_reserve = len(tag_note)
            available = remaining - len(prefix) - suffix_reserve
            if idx == 0:
                # Erster Eintrag darf notfalls gekuerzt werden, damit ueberhaupt
                # ein relevanter Kontext ankommt.
                line = line[:remaining].rstrip()
                if len(line) < len(prefix) + 4:
                    line = ""
            elif available >= 28:
                line = prefix + content[:available - 3].rstrip() + "..." + tag_note
            else:
                line = ""
        if not line:
            if idx == 0:
                continue
            break
        lines.append(line)
        used += 1 + len(line)
    if len(lines) <= 1:
        return ""
    result = "\n".join(lines)
    if len(result) > char_budget:
        result = result[:char_budget].rstrip()
    return result


def count() -> int:
    with _LOCK:
        conn, _ = _connect()
        row = conn.execute("SELECT COUNT(*) FROM memories").fetchone()
        return int(row[0]) if row else 0
