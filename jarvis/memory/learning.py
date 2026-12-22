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
import sys
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

LEARNING_DB = os.path.join(data_dir(), "learning.db")

MAX_LESSONS = 200        # Obergrenze gespeicherter Lektionen
MAX_SKILLS = 120         # Obergrenze gespeicherter Ablaeufe
MAX_CORRECTIONS = 20     # so viele Korrektur-Lektionen bleiben erhalten
MAX_RULES = 50           # dauerhafte Nutzer-Regeln (Schritt 11)
MAX_PROMPT_LESSONS = 3   # Lektionen pro Prompt
RULES_PROMPT_LIMIT = 20  # dauerhafte Regeln pro Prompt (max. 50 gespeichert)
PROMPT_CHAR_LIMIT = 1500 # Prompt-Budget fuer den gelernten Block
RULES_CHAR_LIMIT = 900   # Budget fuer dauerhafte Regeln

# Unter Linux nicht nutzbare Windows-UIA-Werkzeuge (Altlasten).
_LINUX_BLOCKED_TOOLS = {
    "find_ui_element", "list_ui_elements", "click_ui_element", "get_ui_state",
    "set_ui_text", "focus_ui_element", "scroll_ui_element",
}
# Veraltete Lektionen: alte Remote-Rechte-Grenzen, UIA-Importfehler, Testprogramm.
# Diese Muster filtern nur die Prompt-Anzeige (nichts wird deshalb geloescht).
_STALE_LESSON_RES = (
    r"uiautomation", r"remote_[a-z_]*max_tier", r"max_tier\s*=",
    r"\bgesperrt\b", r"nichtlaufendes[- ]testprogramm", r"testprogramm-xyz",
    r"stufe\s*[23].*\bgesperrt\b", r"fehlt.*berechtigung",
)
# Nur eindeutig obsolete Kunst-/Altmuster duerfen beim Aufraeumen geloescht
# werden. Allgemeine Woerter wie "gesperrt" oder "Berechtigung" koennen
# legitime aktuelle Fehler sein und bleiben erhalten.
_DELETE_STALE_LESSON_RES = (
    r"uiautomation", r"remote_[a-z_]*max_tier", r"max_tier\s*=",
    r"nichtlaufendes[- ]testprogramm", r"testprogramm-xyz",
    r"stufe\s*[23].*\bgesperrt\b",
)

# Schritt 5: Lektionen und Ablaeufe funktionieren mit alten Tool-Namen und
# mit Gruppen-Aufrufen (Gruppenname + action). Die Abbildung kommt aus dem
# Alias-Layer der Registry; ohne Registry bleibt alles beim alten Verhalten.
_GROUP_MAPS_CACHE: Optional[Tuple[Dict[str, Tuple[str, str]],
                                  Dict[str, Dict[str, str]],
                                  Dict[str, str]]] = None


def _group_maps() -> Tuple[Dict[str, Tuple[str, str]],
                           Dict[str, Dict[str, str]],
                           Dict[str, str]]:
    """(alte Namen -> (Gruppe, Action), Gruppe -> Action -> alt, Gruppe -> alt)."""
    global _GROUP_MAPS_CACHE
    if _GROUP_MAPS_CACHE is not None:
        return _GROUP_MAPS_CACHE
    old_map: Dict[str, Tuple[str, str]] = {}
    group_actions: Dict[str, Dict[str, str]] = {}
    dyn_inv: Dict[str, str] = {}
    try:
        from jarvis.tools.registry import (
            TOOL_GROUP_ALIASES,
            TOOL_GROUP_DYNAMIC_ALIASES,
        )
        for old, target in TOOL_GROUP_ALIASES.items():
            group = str(target[0] or "").strip().lower()
            action = str(target[1] or "").strip().lower()
            old_name = str(old or "").strip().lower()
            if not (group and action and old_name):
                continue
            old_map[old_name] = (group, action)
            group_actions.setdefault(group, {})[action] = old_name
        for old, group in TOOL_GROUP_DYNAMIC_ALIASES.items():
            dyn_inv[str(group or "").strip().lower()] = str(
                old or "").strip().lower()
    except Exception:
        pass
    _GROUP_MAPS_CACHE = (old_map, group_actions, dyn_inv)
    return _GROUP_MAPS_CACHE


def _action_key(value: Any) -> str:
    return re.sub(r"[\s-]+", "_", str(value or "").strip().lower())


def _subject_info(tool: str, arguments: Any = None) -> Tuple[str, str]:
    """Liefert (kanonischer alter Werkzeugname, Gruppe) fuer Gruppen/Altnamen."""
    raw = str(tool or "").strip()
    if not raw:
        return "", ""
    low = raw.lower()
    args = arguments if isinstance(arguments, dict) else {}
    action = _action_key(args.get("action"))
    old_map, group_actions, dyn_inv = _group_maps()
    if low in old_map:
        group, _act = old_map[low]
        return low, group
    if low in group_actions or low in dyn_inv:
        if action:
            mapped = group_actions.get(low, {}).get(action)
            if mapped:
                return mapped, low
        if low in dyn_inv:
            return dyn_inv[low], low
        return low, low
    return raw, ""


def _clean_call_args(tool: str, arguments: Any, subject: str,
                     group: str) -> Any:
    """Entfernt beim Gruppenaufruf den action-Selektor fuer den Trigger.

    Statische Action-Tools kennen kein action-Argument; dynamische Alt-Tools
    (window_control/media_control) behalten es wie bisher.
    """
    if not isinstance(arguments, dict):
        return arguments
    args = dict(arguments)
    if group and str(tool or "").strip().lower() == group:
        _old_map, _group_actions, dyn_inv = _group_maps()
        if subject not in set(dyn_inv.values()):
            args.pop("action", None)
    return args


def _lesson_visible_for_tools(canonical: str, group: str, raw: str,
                              tools: Set[str]) -> bool:
    """Lektion passt zu sichtbaren Tools (Gruppe oder alter Einzelname)."""
    if raw in tools or canonical in tools:
        return True
    if group and group in tools:
        return True
    # Unter dem Gruppennamen gespeicherte Lektion ohne bekannte Action:
    # ein beliebiges sichtbares Alt-Tool der Gruppe reicht.
    if group and canonical == group:
        old_map, _group_actions, _dyn_inv = _group_maps()
        return any(old in tools for old, (g, _a) in old_map.items()
                   if g == group)
    return False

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
CREATE TABLE IF NOT EXISTS rules (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    rule      TEXT NOT NULL,
    pattern   TEXT NOT NULL UNIQUE,
    tool      TEXT NOT NULL DEFAULT '',
    hits      INTEGER NOT NULL DEFAULT 1,
    created   REAL NOT NULL,
    updated   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS rules_updated ON rules(updated);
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
            try:
                _consolidate_lessons_locked(conn)
                _cap_rules_locked(conn)
                conn.commit()
            except Exception:
                log.exception("Lern-Schleife: Bereinigung beim Start fehlgeschlagen")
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


def _norm_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _norm_rule(text: str) -> str:
    """Regeltext fuer Dedup/Vergleich normalisieren."""
    clean = re.sub(r"\s+", " ", str(text or "").strip().strip("\"' "))
    return clean.lower().strip(" .,!?;:")[:220]


def _cap_rules_locked(conn: sqlite3.Connection) -> None:
    conn.execute(
        "DELETE FROM rules WHERE id NOT IN ("
        "SELECT id FROM rules ORDER BY updated DESC, id DESC LIMIT ?)",
        (MAX_RULES,),
    )


def _consolidate_lessons_locked(conn: sqlite3.Connection) -> int:
    """Fuehrt doppelte Lektionen zusammen und entfernt veraltete Altlasten.

    - exakte Dubletten (kind + normalisierter Text) werden gemergt (hits summiert)
    - veraltete Tool-Fehler (_STALE_LESSON_RES) werden geloescht
    - geloeste Tool-Fehler aelter als 14 Tage werden geloescht
    - Nutzer-Korrektur-Lektionen bleiben als Audit erhalten (Regeln liegen in
      der Tabelle 'rules').
    """
    rows = conn.execute(
        "SELECT id, kind, subject, lesson, hits, resolved, created, last_seen "
        "FROM lessons ORDER BY last_seen DESC, hits DESC, id DESC"
    ).fetchall()
    if not rows:
        return 0
    now = time.time()
    stale_patterns = [re.compile(pat, re.IGNORECASE)
                      for pat in _DELETE_STALE_LESSON_RES]
    delete_ids: List[Tuple[int]] = []
    groups: Dict[Tuple[str, str], List[Any]] = {}
    for row in rows:
        rid, kind, subject, lesson, hits, resolved, created, last_seen = row
        kind_s = str(kind or "")
        lesson_s = str(lesson or "")
        if kind_s == "tool_error":
            low = lesson_s.lower()
            if any(pat.search(low) for pat in stale_patterns):
                delete_ids.append((rid,))
                continue
            if int(resolved or 0) and float(last_seen or 0) < now - 14 * 86400:
                delete_ids.append((rid,))
                continue
        key = (kind_s, _norm_text(lesson_s))
        groups.setdefault(key, []).append(row)
    removed = len(delete_ids)
    for members in groups.values():
        if len(members) <= 1:
            continue
        keeper = members[0]  # neueste zuerst sortiert
        total_hits = sum(int(m[4] or 0) for m in members)
        max_seen = max(float(m[7] or 0) for m in members)
        min_created = min(float(m[6] or 0) for m in members)
        unresolved = min(int(m[5] or 0) for m in members)
        conn.execute(
            "UPDATE lessons SET hits=?, last_seen=?, created=?, resolved=? WHERE id=?",
            (total_hits, max_seen, min_created, unresolved, keeper[0]),
        )
        for m in members[1:]:
            delete_ids.append((m[0],))
            removed += 1
    if delete_ids:
        conn.executemany("DELETE FROM lessons WHERE id=?", delete_ids)
    return removed


def _store_rule_locked(conn: sqlite3.Connection, text: str, tool: str,
                       now: float) -> None:
    """Speichert eine Nutzer-Korrektur als dauerhafte Regel (dedupliziert)."""
    rule_text = " ".join(str(text or "").split()).strip(" \"'")
    pattern = _norm_rule(rule_text)
    if len(pattern) < 3:
        return
    rows = conn.execute(
        "SELECT id, rule, pattern, hits, created FROM rules ORDER BY updated DESC"
    ).fetchall()
    exact = None
    similar = None
    for row in rows:
        rid, old_rule, old_pattern, hits, created = row
        ep = str(old_pattern or _norm_rule(str(old_rule or "")))
        if ep == pattern:
            exact = row
            break
        if similar is None and ep and pattern and (
            (len(ep) >= 10 and ep in pattern)
            or (len(pattern) >= 10 and pattern in ep)
        ):
            similar = row
    if exact is not None:
        rid, old_rule, _old_pattern, _hits, _created = exact
        merged_rule = (rule_text if len(rule_text) >= len(str(old_rule or ""))
                       else str(old_rule))
        conn.execute(
            "UPDATE rules SET rule=?, tool=?, hits=hits+1, updated=? WHERE id=?",
            (merged_rule, str(tool or ""), now, rid),
        )
        return
    if similar is not None:
        rid, old_rule, _old_pattern, _hits, _created = similar
        merged_rule = (rule_text if len(rule_text) >= len(str(old_rule or ""))
                       else str(old_rule))
        merged_pattern = _norm_rule(merged_rule)
        conn.execute(
            "DELETE FROM rules WHERE id<>? AND (pattern=? OR pattern=?)",
            (rid, merged_pattern, pattern),
        )
        for other in conn.execute(
            "SELECT id, pattern FROM rules WHERE id<>?", (rid,)
        ).fetchall():
            ep = str(other[1] or "")
            if ep and (ep in merged_pattern or merged_pattern in ep):
                conn.execute("DELETE FROM rules WHERE id=?", (other[0],))
        conn.execute(
            "UPDATE rules SET rule=?, pattern=?, tool=?, hits=hits+1, updated=? WHERE id=?",
            (merged_rule, merged_pattern, str(tool or ""), now, rid),
        )
        _cap_rules_locked(conn)
        return
    conn.execute(
        "INSERT INTO rules(rule, pattern, tool, hits, created, updated) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (rule_text, pattern, str(tool or ""), 1, now, now),
    )
    _cap_rules_locked(conn)


def _prune(conn: sqlite3.Connection, cleanup: bool = True) -> None:
    """Haelt alle Tabellen im Rahmen (Dubletten/Altes raus, dann Kappung)."""
    if cleanup:
        _consolidate_lessons_locked(conn)
    _cap_rules_locked(conn)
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
    subject, group = _subject_info(tool, arguments)
    if not subject:
        return
    clean_args = _clean_call_args(tool, arguments, subject, group)
    trigger = _brief_args(clean_args)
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


def mark_tool_ok(tool: str, arguments: Any = None) -> None:
    """Markiert offene Lektionen eines Werkzeugs als geloest.

    Funktioniert fuer alte Namen und Gruppen-Aufrufe (Gruppe + action);
    dadurch loesen sich auch Lektionen, die unter dem jeweils anderen Namen
    gespeichert wurden.
    """
    subject, group = _subject_info(tool, arguments)
    if not subject:
        return
    subjects = [subject]
    if group and group != subject:
        subjects.append(group)
    placeholders = ",".join("?" for _ in subjects)
    with _LOCK:
        conn = _connect()
        cur = conn.execute(
            "UPDATE lessons SET resolved=1, last_seen=? "
            "WHERE kind='tool_error' AND resolved=0 "
            f"AND subject IN ({placeholders})",
            (time.time(), *subjects),
        )
        if cur.rowcount:
            conn.commit()
            log.info("Lern-Schleife: %d Lektion(en) fuer '%s' geloest",
                     cur.rowcount, subject)


def record_correction(request: str = "", correction: str = "", tool: str = "") -> None:
    """Speichert eine Nutzer-Korrektur als Lektion UND dauerhafte Regel.

    Die Regel bleibt in der Tabelle 'rules' ueber Neustarts und Pruning
    erhalten und wird im Prompt immer mitgeschickt (nicht nur bei passenden
    Stichworten). Identische/aehnliche Korrekturen werden zusammengefuehrt.
    """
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
        _store_rule_locked(conn, text, subject, now)
        conn.execute(
            "DELETE FROM lessons WHERE kind='user_correction' AND id NOT IN ("
            "SELECT id FROM lessons WHERE kind='user_correction' "
            "ORDER BY last_seen DESC LIMIT ?)",
            (MAX_CORRECTIONS,),
        )
        _prune(conn)
        conn.commit()
    log.info("Lern-Schleife: Korrektur als Regel gespeichert (%s)", subject)


def _rules_rows(limit: int = RULES_PROMPT_LIMIT) -> List[Tuple[str, int]]:
    with _LOCK:
        conn = _connect()
        rows = conn.execute(
            "SELECT rule, hits FROM rules ORDER BY updated DESC, hits DESC LIMIT ?",
            (max(1, int(limit or RULES_PROMPT_LIMIT)),),
        ).fetchall()
    return [(str(r[0]), int(r[1] or 1)) for r in rows]


def _rules_total() -> int:
    with _LOCK:
        conn = _connect()
        row = conn.execute("SELECT COUNT(*) FROM rules").fetchone()
    return int(row[0]) if row else 0


def rules_prompt_block(limit: int = RULES_PROMPT_LIMIT,
                       max_chars: int = RULES_CHAR_LIMIT) -> str:
    """Kompakter, dauerhafter Regelblock aus Nutzer-Korrekturen."""
    rows = _rules_rows(limit)
    if not rows:
        return ""
    header = "# Dauerhafte Regeln (Nutzer-Korrekturen - immer befolgen)"
    lines = [header]
    used = len(header)
    max_chars = max(80, int(max_chars or RULES_CHAR_LIMIT))
    shown = 0
    for rule, _hits in rows:
        line = f"- {rule}"
        if used + 1 + len(line) > max_chars:
            remaining = max_chars - used - 1
            if remaining >= 12:
                lines.append(line[:remaining - 3].rstrip() + "...")
            break
        lines.append(line)
        used += 1 + len(line)
        shown += 1
    if len(lines) <= 1:
        return ""
    total = _rules_total()
    hidden = max(0, total - shown)
    if hidden:
        hint = f"- ... ({hidden} weitere dauerhafte Regel(n) gespeichert)"
        if used + 1 + len(hint) <= max_chars:
            lines.append(hint)
    return "\n".join(lines)


def list_rules() -> List[Dict[str, Any]]:
    """Alle dauerhaften Nutzer-Regeln (neueste zuerst) fuer Tests/Anzeige."""
    with _LOCK:
        conn = _connect()
        rows = conn.execute(
            "SELECT id, rule, tool, hits, created, updated FROM rules "
            "ORDER BY updated DESC, id DESC"
        ).fetchall()
    return [
        {"id": r[0], "rule": r[1], "tool": r[2], "hits": r[3],
         "created": r[4], "updated": r[5]}
        for r in rows
    ]


def clear_rules() -> None:
    """Loescht alle dauerhaften Regeln (z.B. fuer Tests/Reset)."""
    with _LOCK:
        conn = _connect()
        conn.execute("DELETE FROM rules")
        conn.commit()


def consolidate_learning() -> Dict[str, int]:
    """Fuehrt Lern-Dubletten zusammen und entfernt veraltete Lektionen."""
    with _LOCK:
        conn = _connect()
        removed = _consolidate_lessons_locked(conn)
        _prune(conn, cleanup=False)
        conn.commit()
        rules = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
    if removed:
        log.info("Lern-Schleife: %d Dublette(n)/Altlast(en) bereinigt", removed)
    return {"removed": int(removed), "rules": int(rules or 0)}


def record_skill(request: str, steps: Iterable[Any],
                 origin: str = "unknown") -> None:
    """Merkt sich eine erfolgreiche mehrstufige Tool-Kette zu einer Anfrage.

    ``steps`` ist eine Liste von (tool_name, arguments)-Paaren.
    Interne Hinweise (origin='internal') werden nie als Ablauf gespeichert.
    """
    if str(origin or "").strip().lower() == "internal":
        return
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
        low_steps = str(steps or "").lower()
        # Ablaeufe mit unter Linux nicht verfuegbaren Werkzeugen (Windows-UIA)
        # sind Altlasten und wuerden das Modell in die Irre schicken. Das gilt
        # fuer alte Einzelnamen und fuer Aufrufe der Gruppe "ui".
        if sys.platform.startswith("linux") and (
            any(bad in low_steps for bad in _LINUX_BLOCKED_TOOLS)
            or re.search(r"\bui\s*\(", low_steps)
        ):
            continue
        score = len(words & known)
        if score > best_score:
            best_score, best_words = score, len(known)
            best = (request, steps)
    if best is None:
        return ""
    # Nur bei EINEM Kernwort reicht ein Treffer; bei zwei oder mehr
    # Kernwoertern muessen mindestens zwei passen (sonst greift z.B. ein
    # alter YouTube-Ablauf schon bei "video"). Laengere mindestens drei
    # oder die Haelfte.
    if best_words <= 1:
        needed = 1
    elif best_words == 2:
        needed = 2
    else:
        needed = max(3, (best_words + 1) // 2)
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
        rule_norms = {
            _norm_rule(str(r[0] or ""))
            for r in conn.execute("SELECT rule FROM rules").fetchall()
        }
        rule_norms.discard("")
    out: List[str] = []
    seen: Set[str] = set()
    linux = sys.platform.startswith("linux")
    for kind, subject, lesson, hits in rows:
        canonical, group = _subject_info(str(subject or ""))
        # Unter Linux sind Windows-UIA-Lektionen (alt oder Gruppe "ui")
        # unbrauchbar und werden nicht angezeigt.
        if linux and (canonical in _LINUX_BLOCKED_TOOLS
                      or subject in _LINUX_BLOCKED_TOOLS
                      or group == "ui" or subject == "ui"):
            continue
        # Neue Korrekturen laufen als dauerhafte Regeln ueber
        # rules_prompt_block() und werden hier nicht doppelt gezeigt.
        # Alte Bestands-Korrekturen ohne Regel bleiben wie bisher sichtbar
        # (werden also nicht still entfernt).
        if kind == "user_correction":
            norm_lesson = _norm_text(lesson)
            if any(rule in norm_lesson for rule in rule_norms):
                continue
        # Werkzeug-Fehler nur fuer Werkzeuge, die in dieser Anfrage
        # ueberhaupt zur Verfuegung stehen; alte Bestands-Korrekturen
        # gelten weiterhin unabhaengig davon (Keyword-Filter im Prompt).
        if tools is not None and kind != "user_correction" and not (
            _lesson_visible_for_tools(canonical, group, str(subject or ""),
                                      tools)
        ):
            continue
        low_lesson = str(lesson or "").lower()
        # Veraltete Lektionen (alte Rechte-Grenzen, Windows-UIA, Testprogramm)
        # sind keine echten Fehler mehr und duerfen nicht im Prompt stehen.
        if any(re.search(pat, low_lesson) for pat in _STALE_LESSON_RES):
            continue
        if lesson in seen:
            continue
        seen.add(lesson)
        out.append(lesson if int(hits or 1) <= 1 else f"{lesson} (schon {hits}x)")
        if len(out) >= MAX_PROMPT_LESSONS:
            break
    return out


def prompt_block(query: str = "", tools: Optional[Set[str]] = None) -> str:
    """Kompakter Block fuer den System-Prompt ("" wenn nichts gelernt ist).

    Dauerhafte Nutzer-Regeln stehen zuerst und werden im System-Prompt auch
    dann behalten, wenn die Anfrage andere Stichworte enthaelt.
    """
    parts: List[str] = []
    rules = rules_prompt_block()
    if rules:
        parts.append(rules)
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
    """Anzahl offener Lektionen, Ablaeufe und dauerhafter Regeln."""
    with _LOCK:
        conn = _connect()
        open_lessons = conn.execute(
            "SELECT COUNT(*) FROM lessons WHERE resolved=0"
        ).fetchone()[0]
        skills = conn.execute("SELECT COUNT(*) FROM skills").fetchone()[0]
        rules = conn.execute("SELECT COUNT(*) FROM rules").fetchone()[0]
    return {"lessons": int(open_lessons), "skills": int(skills),
            "rules": int(rules or 0)}
