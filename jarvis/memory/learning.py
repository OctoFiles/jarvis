"""Lern-Schleife fuer Jarvis (lokal, SQLite).

Idee von Hermes Agent uebernommen, aber bewusst klein und ohne Cloud:

- Lektionen: Werkzeug-Fehler (Werkzeug, Argumente, echter Fehlertext) und
  Nutzer-Korrekturen ("das war falsch") der letzten Aktion. Ein spaeterer
  Erfolg desselben Werkzeugs markiert die Lektion als geloest.
- Ablaeufe (skills): erfolgreiche mehrstufige Tool-Ketten zu einer Anfrage,
  damit Jarvis dieselbe Aufgabe beim naechsten Mal direkt wiederholen kann.

``prompt_block()`` baut daraus einen kurzen Textblock fuer den System-Prompt.
Alles liegt unter %JARVIS_ROOT%/data/learning.db und verlaesst den PC nicht.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

LEARNING_DB = os.path.join(data_dir(), "learning.db")

MAX_LESSONS = 200        # Obergrenze gespeicherter Lektionen
MAX_SKILLS = 120         # Obergrenze gespeicherter Ablaeufe
MAX_CORRECTIONS = 20     # so viele Korrekturen bleiben erhalten
MAX_PROMPT_LESSONS = 3   # Lektionen pro Prompt
PROMPT_CHAR_LIMIT = 900  # Prompt-Budget fuer den gelernten Block

_LOCK = threading.RLock()
_CONN: Optional[sqlite3.Connection] = None

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lessons (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    kind      TEXT NOT NULL,
    subject   TEXT NOT NULL,
    trigger   TEXT NOT NULL DEFAULT '',
    lesson    TEXT NOT NULL,
    request   TEXT NOT NULL DEFAULT '',
    hits      INTEGER NOT NULL DEFAULT 1,
    resolved  INTEGER NOT NULL DEFAULT 0,
    created   REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS lessons_lookup ON lessons(kind, subject, resolved);
CREATE TABLE IF NOT EXISTS skills (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    request  TEXT NOT NULL UNIQUE,
    keywords TEXT NOT NULL DEFAULT '',
    steps    TEXT NOT NULL,
    uses     INTEGER NOT NULL DEFAULT 1,
    created  REAL NOT NULL,
    updated  REAL NOT NULL
);
"""


def _connect() -> sqlite3.Connection:
    """Oeffnet (einmalig) die Lern-Datenbank und legt das Schema an."""
    global _CONN
    with _LOCK:
        if _CONN is None:
            os.makedirs(data_dir(), exist_ok=True)
            conn = sqlite3.connect(LEARNING_DB, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.executescript(_SCHEMA)
            conn.commit()
            _CONN = conn
        return _CONN


# Woerter, die fuer den Abgleich "passt diese Anfrage zu diesem Ablauf?"
# nichts aussagen.
_STOPWORDS = {
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem",
    "einer", "und", "oder", "aber", "mit", "ohne", "fuer", "für", "auf", "aus",
    "ist", "sind", "war", "waren", "bin", "bist", "hat", "habe", "hast", "hatte",
    "ich", "du", "er", "sie", "es", "wir", "mir", "dir", "mich", "dich", "uns",
    "bitte", "mal", "jetzt", "noch", "schon", "auch", "sehr", "dann", "danach",
    "hey", "jarvis", "kannst", "koenntest", "könntest", "wuerdest", "würdest",
    "mach", "mache", "macht", "soll", "sollst", "will", "willst", "nicht",
    "mein", "meine", "meinen", "meinem", "meiner", "dein", "deine",
}


def _keywords(text: str) -> List[str]:
    """Wesentliche Woerter einer Anfrage (klein, ohne Fuellwoerter)."""
    words = re.findall(r"[A-Za-z0-9\u00c0-\u017f]+", (text or "").lower())
    out: List[str] = []
    for word in words:
        if len(word) < 3 or word in _STOPWORDS or word in out:
            continue
        out.append(word)
    return out[:12]


def _norm_request(text: str) -> str:
    """Anfrage fuer Speicherung/Vergleich vereinheitlichen."""
    clean = " ".join(str(text or "").split())
    clean = re.sub(r"^(?:hey\s+)?jarvis[,:.\s]+", "", clean, flags=re.IGNORECASE)
    return clean.strip(" .!?").lower()[:160]


def _brief_args(arguments: Any) -> str:
    """Argumente kompakt als Text (fuer Lektion und Ablauf)."""
    try:
        packed = json.dumps(arguments or {}, ensure_ascii=False, sort_keys=True)
    except Exception:
        packed = str(arguments)
    packed = " ".join(packed.split())
    return packed[:120]


def _clean_error(text: str) -> str:
    """Fehlertext auf eine kurze, stabile Zeile bringen.

    Pfade und lange Zahlen machen aus demselben Fehler sonst jedes Mal eine
    neue Lektion - sie werden ersetzt.
    """
    line = " ".join(str(text or "").split())
    line = re.sub(r"[A-Za-z]:\\[^\s,;\"'()]+", "<pfad>", line)
    line = re.sub(r"\b\d{4,}\b", "#", line)
    return line[:220]


def _prune(conn: sqlite3.Connection) -> None:
    """Haelt beide Tabellen im Rahmen (aelteste Eintraege fliegen raus)."""
    conn.execute(
        "DELETE FROM lessons WHERE id IN ("
        "SELECT id FROM lessons ORDER BY last_seen DESC LIMIT -1 OFFSET ?)",
        (MAX_LESSONS,),
    )
    conn.execute(
        "DELETE FROM skills WHERE id IN ("
        "SELECT id FROM skills ORDER BY updated DESC LIMIT -1 OFFSET ?)",
        (MAX_SKILLS,),
    )


def record_tool_error(
    tool: str, arguments: Any, error: str, request: str = ""
) -> None:
    """Merkt sich, dass ein Werkzeug mit diesen Argumenten gescheitert ist."""
    subject = str(tool or "").strip()
    if not subject:
        return
    trigger = _brief_args(arguments)
    lesson = f"{subject} mit {trigger} scheiterte: {_clean_error(error)}"
    now = time.time()
    with _LOCK:
        conn = _connect()
        row = conn.execute(
            "SELECT id FROM lessons WHERE kind='tool_error' AND subject=? AND trigger=?",
            (subject, trigger),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE lessons SET lesson=?, request=?, hits=hits+1, resolved=0, "
                "last_seen=? WHERE id=?",
                (lesson, _norm_request(request), now, row[0]),
            )
        else:
            conn.execute(
                "INSERT INTO lessons(kind, subject, trigger, lesson, request, hits, "
                "resolved, created, last_seen) VALUES ('tool_error', ?, ?, ?, ?, 1, 0, ?, ?)",
                (subject, trigger, lesson, _norm_request(request), now, now),
            )
        _prune(conn)
        conn.commit()
    log.info("Lern-Schleife: Fehler notiert (%s)", subject)


def mark_tool_ok(tool: str) -> None:
    """Markiert offene Lektionen eines Werkzeugs als geloest."""
    subject = str(tool or "").strip()
    if not subject:
        return
    with _LOCK:
        conn = _connect()
        cur = conn.execute(
            "UPDATE lessons SET resolved=1, last_seen=? "
            "WHERE kind='tool_error' AND subject=? AND resolved=0",
            (time.time(), subject),
        )
        if cur.rowcount:
            conn.commit()
            log.info("Lern-Schleife: %d Lektion(en) fuer '%s' geloest",
                     cur.rowcount, subject)


def record_correction(request: str = "", correction: str = "", tool: str = "") -> None:
    """Speichert eine Nutzer-Korrektur zur zuletzt ausgefuehrten Aktion."""
    text = _clean_error(correction)
    if not text:
        return
    subject = str(tool or "").strip() or "antwort"
    lesson = f'Nutzer korrigierte ({subject}): "{text}"'
    now = time.time()
    with _LOCK:
        conn = _connect()
        row = conn.execute(
            "SELECT id FROM lessons WHERE kind='user_correction' AND lesson=?",
            (lesson,),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE lessons SET hits=hits+1, resolved=0, last_seen=?, request=? "
                "WHERE id=?",
                (now, _norm_request(request), row[0]),
            )
        else:
            conn.execute(
                "INSERT INTO lessons(kind, subject, trigger, lesson, request, hits, "
                "resolved, created, last_seen) "
                "VALUES ('user_correction', ?, '', ?, ?, 1, 0, ?, ?)",
                (subject, lesson, _norm_request(request), now, now),
            )
        conn.execute(
            "DELETE FROM lessons WHERE kind='user_correction' AND id NOT IN ("
            "SELECT id FROM lessons WHERE kind='user_correction' "
            "ORDER BY last_seen DESC LIMIT ?)",
            (MAX_CORRECTIONS,),
        )
        _prune(conn)
        conn.commit()
    log.info("Lern-Schleife: Korrektur gespeichert (%s)", subject)


def record_skill(request: str, steps: Iterable[Any]) -> None:
    """Merkt sich eine erfolgreiche mehrstufige Tool-Kette zu einer Anfrage.

    ``steps`` ist eine Liste von (tool_name, arguments)-Paaren.
    """
    key = _norm_request(request)
    if len(key) < 3:
        return
    sequence: List[Tuple[str, Any]] = []
    for step in steps or []:
        try:
            name, arguments = step
        except (TypeError, ValueError):
            continue
        name = str(name or "").strip()
        if not name:
            continue
        if sequence and sequence[-1][0] == name and _brief_args(
            sequence[-1][1]
        ) == _brief_args(arguments):
            continue  # versehentliche Doppel-Aufrufe nicht als Ablauf speichern
        sequence.append((name, arguments))
    if len(sequence) < 2:
        return
    packed = " ".join(f"{name}({_brief_args(args)})" for name, args in sequence)
    keywords = " ".join(_keywords(key))
    now = time.time()
    with _LOCK:
        conn = _connect()
        row = conn.execute(
            "SELECT id FROM skills WHERE request=?", (key,)
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE skills SET steps=?, keywords=?, uses=uses+1, updated=? WHERE id=?",
                (packed[:600], keywords, now, row[0]),
            )
        else:
            conn.execute(
                "INSERT INTO skills(request, keywords, steps, uses, created, updated) "
                "VALUES (?, ?, ?, 1, ?, ?)",
                (key, keywords, packed[:600], now, now),
            )
        _prune(conn)
        conn.commit()
    log.info("Lern-Schleife: Ablauf fuer '%s' gespeichert", key[:60])


def suggest_skill(query: str) -> str:
    """Liefert den am besten passenden gespeicherten Ablauf (oder "")."""
    words: Set[str] = set(_keywords(query))
    if not words:
        return ""
    with _LOCK:
        conn = _connect()
        rows = conn.execute(
            "SELECT request, keywords, steps FROM skills "
            "ORDER BY uses DESC, updated DESC LIMIT 80"
        ).fetchall()
    best: Optional[Tuple[str, str]] = None
    best_score = 0
    best_words = 0
    for request, keywords, steps in rows:
        known = set((keywords or "").split())
        if not known:
            continue
        score = len(words & known)
        if score > best_score:
            best_score, best_words = score, len(known)
            best = (request, steps)
    if best is None:
        return ""
    # Kurze Anfragen ("mach lauter") brauchen nur ein gemeinsames Wort,
    # laengere mindestens zwei - sonst greift der Ablauf zu oft daneben.
    needed = 1 if best_words <= 2 else 2
    if best_score < needed:
        return ""
    request, steps = best
    return f'Anfrage "{request}" -> {steps}'


def _active_lessons(tools: Optional[Set[str]] = None) -> List[str]:
    """Offene Lektionen, gefiltert auf die Werkzeuge dieser Anfrage."""
    with _LOCK:
        conn = _connect()
        rows = conn.execute(
            "SELECT kind, subject, lesson, hits FROM lessons WHERE resolved=0 "
            "ORDER BY hits DESC, last_seen DESC LIMIT 40"
        ).fetchall()
    out: List[str] = []
    seen: Set[str] = set()
    for kind, subject, lesson, hits in rows:
        # Nutzer-Korrekturen gelten immer; Werkzeug-Fehler nur fuer Werkzeuge,
        # die in dieser Anfrage ueberhaupt zur Verfuegung stehen.
        if tools is not None and kind != "user_correction" and subject not in tools:
            continue
        if lesson in seen:
            continue
        seen.add(lesson)
        out.append(lesson if int(hits or 1) <= 1 else f"{lesson} (schon {hits}x)")
        if len(out) >= MAX_PROMPT_LESSONS:
            break
    return out


def prompt_block(query: str = "", tools: Optional[Set[str]] = None) -> str:
    """Kompakter Block fuer den System-Prompt ("" wenn nichts gelernt ist)."""
    parts: List[str] = []
    lessons = _active_lessons(tools)
    if lessons:
        lines = [
            "# Gelernt (echte Fehler aus frueheren Runden - bitte nicht wiederholen)"
        ]
        lines += [f"- {lesson}" for lesson in lessons]
        parts.append("\n".join(lines))
    skill = suggest_skill(query)
    if skill:
        parts.append(
            "# Bewaehrter Ablauf (hat schon einmal funktioniert, gern so wiederholen)\n"
            f"- {skill}"
        )
    text = "\n\n".join(parts)
    if len(text) > PROMPT_CHAR_LIMIT:
        text = text[:PROMPT_CHAR_LIMIT].rstrip() + " ..."
    return text


def counts() -> Dict[str, int]:
    """Anzahl offener Lektionen und gespeicherter Ablaeufe (fuer Logs/Tests)."""
    with _LOCK:
        conn = _connect()
        open_lessons = conn.execute(
            "SELECT COUNT(*) FROM lessons WHERE resolved=0"
        ).fetchone()[0]
        skills = conn.execute("SELECT COUNT(*) FROM skills").fetchone()[0]
    return {"lessons": int(open_lessons), "skills": int(skills)}
