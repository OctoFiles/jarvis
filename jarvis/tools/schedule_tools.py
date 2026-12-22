"""Schritt 10: Erinnerungen und zeitgesteuerte Aufgaben (Tool ``schedule``).

Persistiert Erinnerungen in ``data/schedules.json`` und plant sie mit
``threading.Timer``. Fuer relative Zeitangaben wird der vorhandene Timer-Parser
``command_fallback.detect_timer_command`` wiederverwendet (keine zweite
Parser-Logik). Bei Ablauf wird der in ``Agent`` registrierte Notifier gerufen,
der die bestehende Timer-Zustellung (Quelle merken, ``reply_ready``, Audit)
nutzt. Getippte relative Timer laufen weiterhin ueber den bestehenden
Fast-Path in ``Agent``; ``schedule`` deckt absolute Zeiten, Listen, Abbrechen,
Wiederholungen und Web-/Telegram-Eingaben ab.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

SCHEDULE_FILE = "schedules.json"
MAX_TEXT_CHARS = 300
MAX_REMINDERS = 100
_LOCK = threading.RLock()
_ENTRIES: Dict[str, dict] = {}
_TIMERS: Dict[str, threading.Timer] = {}
_LOADED = False
_NOTIFIER: Optional[Callable[[str, str], None]] = None
_TIMER_NOTIFIER: Optional[Callable[[int, str, str], None]] = None

_WEEKDAYS = {
    "montag": 0, "dienstag": 1, "mittwoch": 2, "donnerstag": 3,
    "freitag": 4, "samstag": 5, "sonntag": 6,
}


def _schedule_path() -> str:
    return os.path.join(data_dir(), SCHEDULE_FILE)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


def _display(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M")


def _save_locked() -> None:
    path = _schedule_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    # Fluechtige Fast-Path-Timer (persist=False) werden nicht gespeichert.
    items = [entry for entry in _ENTRIES.values()
             if entry.get("persist", True)]
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"reminders": items}, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _load_locked() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    path = _schedule_path()
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        log.warning("Erinnerungen konnten nicht gelesen werden: %s", path)
        return
    items = raw.get("reminders", raw) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        entry_id = str(item.get("id") or "").strip()
        text = str(item.get("text") or "").strip()
        if not entry_id or not text or entry_id in _ENTRIES:
            continue
        try:
            due_ts = float(item.get("due_ts"))
        except (TypeError, ValueError):
            due = str(item.get("due") or "").strip()
            try:
                due_ts = datetime.fromisoformat(due).timestamp()
            except ValueError:
                continue
        repeat = str(item.get("repeat") or "none").strip().lower()
        if repeat not in ("none", "daily", "weekly"):
            repeat = "none"
        _ENTRIES[entry_id] = {
            "id": entry_id,
            "text": text[:MAX_TEXT_CHARS],
            "due": str(item.get("due") or _iso(due_ts)),
            "due_ts": due_ts,
            "created": str(item.get("created") or _iso(time.time())),
            "source": str(item.get("source") or "gui"),
            "repeat": repeat,
            "persist": True,
            "kind": str(item.get("kind") or "reminder"),
        }


def reload_for_tests() -> None:
    """Setzt den Modulzustand zurueck (nur fuer Tests)."""
    global _LOADED, _NOTIFIER, _TIMER_NOTIFIER
    with _LOCK:
        for timer in _TIMERS.values():
            try:
                timer.cancel()
            except Exception:
                pass
        _TIMERS.clear()
        _ENTRIES.clear()
        _LOADED = False
        _NOTIFIER = None
        _TIMER_NOTIFIER = None


def set_notifier(fn: Optional[Callable[[str, str], None]]) -> None:
    """Registriert die Zustellfunktion ``fn(text, source)`` (Agent)."""
    global _NOTIFIER
    with _LOCK:
        _NOTIFIER = fn
    restore_timers()


def set_timer_notifier(fn: Optional[Callable[[int, str, str], None]]) -> None:
    """Registriert die Zustellung fuer Fast-Path-Timer (Agent._fire_timer)."""
    global _TIMER_NOTIFIER
    with _LOCK:
        _TIMER_NOTIFIER = fn


def add_ephemeral_timer(seconds: int, note: str, source: str) -> Tuple[bool, str]:
    """Fluechtiger Fast-Path-Timer im gemeinsamen Zustand (nicht persistiert).

    So sind auch getippte/Web-/Telegram-Timer ueber ``schedule`` (Liste,
    Abbrechen) sichtbar, ohne das Verhalten des bestehenden Timer-Fast-Paths
    (Meldung, Audit ``tool='timer'``) zu aendern. Nach einem Neustart sind
    nur mit ``schedule`` angelegte Erinnerungen wieder da.
    """
    try:
        total = float(seconds)
    except (TypeError, ValueError):
        return False, "Ungueltige Dauer."
    if total <= 0:
        return False, "Dauer muss groesser als 0 sein."
    clean_note = " ".join(str(note or "").split())[:100]
    entry_id = "t" + str(int(time.time())) + secrets.token_hex(2)
    now_ts = time.time()
    due_ts = now_ts + total
    with _LOCK:
        _load_locked()
        while entry_id in _ENTRIES:
            entry_id = "t" + str(int(time.time())) + secrets.token_hex(2)
        _ENTRIES[entry_id] = {
            "id": entry_id,
            "text": clean_note or "Timer",
            "due": _iso(due_ts),
            "due_ts": due_ts,
            "created": _iso(now_ts),
            "source": str(source or "gui"),
            "repeat": "none",
            "persist": False,
            "kind": "timer",
            "seconds": int(round(total)),
            "note": clean_note,
        }
        _schedule_timer_locked(entry_id, total)
    return True, entry_id


def _schedule_timer_locked(entry_id: str, delay: float) -> None:
    entry = _ENTRIES.get(entry_id)
    if not entry:
        return
    old = _TIMERS.pop(entry_id, None)
    if old is not None:
        try:
            old.cancel()
        except Exception:
            pass
    try:
        timer = threading.Timer(max(0.05, float(delay)), _on_due, args=(entry_id,))
        timer.daemon = True
        timer.start()
        _TIMERS[entry_id] = timer
    except Exception:
        log.exception("Erinnerung %s konnte nicht geplant werden", entry_id)


def restore_timers() -> None:
    """Plant gespeicherte Erinnerungen nach einem Neustart wieder ein."""
    with _LOCK:
        _load_locked()
        now = time.time()
        for entry_id, entry in _ENTRIES.items():
            if entry_id in _TIMERS:
                continue
            delay = float(entry.get("due_ts", now)) - now
            if delay <= 0:
                delay = 0.05
            _schedule_timer_locked(entry_id, delay)


def _trim_past_repeat(due_ts: float, repeat: str, now: float) -> Optional[float]:
    step = {"daily": 86400, "weekly": 604800}.get(repeat)
    if not step:
        return None
    next_ts = due_ts + step
    while next_ts <= now:
        next_ts += step
    return next_ts


def _on_due(entry_id: str) -> None:
    """Timer-Callback: Eintrag austragen/wiederholen und Notifier rufen."""
    text = ""
    source = "gui"
    repeat = "none"
    kind = "reminder"
    seconds = 0
    note = ""
    persist = True
    with _LOCK:
        entry = _ENTRIES.get(entry_id)
        if not entry:
            _TIMERS.pop(entry_id, None)
            return
        _TIMERS.pop(entry_id, None)
        now = time.time()
        text = str(entry.get("text") or "")
        source = str(entry.get("source") or "gui")
        repeat = str(entry.get("repeat") or "none")
        kind = str(entry.get("kind") or "reminder")
        seconds = int(entry.get("seconds") or 0)
        note = str(entry.get("note") if entry.get("note") is not None else text)
        persist = bool(entry.get("persist", True))
        next_ts = _trim_past_repeat(float(entry.get("due_ts") or now), repeat, now)
        if next_ts is not None:
            entry["due_ts"] = next_ts
            entry["due"] = _iso(next_ts)
            if persist:
                try:
                    _save_locked()
                except OSError:
                    log.exception("Erinnerung konnte nicht gespeichert werden")
            _schedule_timer_locked(entry_id, next_ts - now)
        else:
            _ENTRIES.pop(entry_id, None)
            if persist:
                try:
                    _save_locked()
                except OSError:
                    log.exception("Erinnerung konnte nicht gespeichert werden")
        notifier = _NOTIFIER
        timer_notifier = _TIMER_NOTIFIER
    log.info("Erinnerung abgelaufen: %s (Quelle: %s, Wiederholung: %s)",
             entry_id, source, repeat)
    if kind == "timer" and timer_notifier is not None:
        try:
            timer_notifier(seconds, note, source)
            return
        except Exception:
            log.exception("Timer-Benachrichtigung fehlgeschlagen")
    if notifier is not None:
        try:
            notifier(text, source)
        except Exception:
            log.exception("Erinnerungs-Benachrichtigung fehlgeschlagen")


def _parse_hhmm(text: str) -> Optional[Tuple[int, int]]:
    match = re.search(r"(?<!\d)(\d{1,2})(?::(\d{2}))?\s*(?:uhr)?(?!\d)", text, re.I)
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def _parse_absolute(when: str, now: datetime) -> Optional[datetime]:
    text = re.sub(r"\s+", " ", str(when or "").strip())
    if not text:
        return None
    low = text.lower()
    # ISO: 2026-12-24 18:00 / 2026-12-24T18:00 / 2026-12-24
    iso = re.match(
        r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[t ]+(\d{1,2}):(\d{2}))?$", low)
    if iso:
        try:
            hour = int(iso.group(4)) if iso.group(4) is not None else 9
            minute = int(iso.group(5)) if iso.group(5) is not None else 0
            return now.replace(year=int(iso.group(1)), month=int(iso.group(2)),
                               day=int(iso.group(3)), hour=hour, minute=minute,
                               second=0, microsecond=0)
        except ValueError:
            return None
    # Deutsch: 24.12.2026 18:00 / 24.12. 18:00
    de = re.match(
        r"^(\d{1,2})\.(\d{1,2})\.(\d{2,4})?(?:\s+(\d{1,2})(?::(\d{2}))?\s*(?:uhr)?)?$",
        low)
    if de:
        day, month = int(de.group(1)), int(de.group(2))
        year_raw = de.group(3)
        if year_raw:
            year = int(year_raw)
            if year < 100:
                year += 2000
        else:
            year = now.year
        try:
            hour = int(de.group(4)) if de.group(4) is not None else 9
            minute = int(de.group(5) or 0)
            result = now.replace(year=year, month=month, day=day, hour=hour,
                                 minute=minute, second=0, microsecond=0)
        except ValueError:
            return None
        if de.group(3) is None and result <= now:
            try:
                result = result.replace(year=result.year + 1)
            except ValueError:
                return None
        return result
    day_shift = None
    rest = low
    if re.search(r"\b(?:heute|today)\b", rest):
        day_shift = 0
        rest = re.sub(r"\b(?:heute|today)\b", " ", rest)
    elif re.search(r"\b(?:uebermorgen|übermorgen)\b", rest):
        day_shift = 2
        rest = re.sub(r"\b(?:uebermorgen|übermorgen)\b", " ", rest)
    elif re.search(r"\b(?:morgen|tomorrow)\b", rest):
        day_shift = 1
        rest = re.sub(r"\b(?:morgen|tomorrow)\b", " ", rest)
    weekday_target = None
    for name, number in _WEEKDAYS.items():
        if re.search(r"\b(?:am\s+)?" + name + r"\b", rest):
            weekday_target = number
            rest = re.sub(r"\b(?:am\s+)?" + name + r"\b", " ", rest)
            break
    rest = rest.strip(" ,.")
    time_part = _parse_hhmm(rest) if rest else None
    if day_shift is None and weekday_target is None:
        if re.fullmatch(r"\s*(?:um\s+|gegen\s+)?\d{1,2}(?::\d{2})?\s*(?:uhr)?\s*", low):
            time_part = time_part or _parse_hhmm(low)
            if time_part is None:
                return None
            result = now.replace(hour=time_part[0], minute=time_part[1],
                                 second=0, microsecond=0)
            if result <= now:
                result += timedelta(days=1)
            return result
        return None
    hour, minute = time_part or (8, 0)
    base = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if day_shift is not None:
        result = base + timedelta(days=day_shift)
    else:
        delta = (weekday_target - now.weekday()) % 7
        result = base + timedelta(days=delta)
        if delta == 0 and result <= now:
            result += timedelta(days=7)
    return result


def _parse_when(when: str, in_seconds: Any, now_ts: Optional[float] = None) -> Tuple[Optional[float], str, str]:
    """Liefert (due_ts, fehler, notiz). Relative Angaben ueber Timer-Parser."""
    now = datetime.fromtimestamp(now_ts if now_ts is not None else time.time())
    if in_seconds not in (None, ""):
        try:
            seconds = float(in_seconds)
        except (TypeError, ValueError):
            return None, "Argument 'in_seconds' muss eine Zahl in Sekunden sein.", ""
        if seconds <= 0:
            return None, "Argument 'in_seconds' muss groesser als 0 sein.", ""
        if seconds > 366 * 86400:
            return None, "Zeitraum ist zu lang (maximal 366 Tage).", ""
        return now.timestamp() + seconds, "", ""
    when_text = str(when or "").strip()
    if not when_text:
        return None, "Bitte 'when' (z.B. 'morgen 08:00') oder 'in_seconds' angeben.", ""
    absolute = _parse_absolute(when_text, now)
    if absolute is not None:
        due_ts = absolute.timestamp()
        if due_ts <= now.timestamp():
            return None, "Die angegebene Zeit liegt in der Vergangenheit.", ""
        return due_ts, "", ""
    # Vorhandenen Timer-Parser wiederverwenden (relative Dauer).
    try:
        from jarvis.ai.command_fallback import detect_timer_command
        parsed = detect_timer_command("Erinnere mich " + when_text)
    except Exception:
        parsed = None
    if parsed is None:
        # Vielleicht wurde eine Imperativ-Form direkt uebergeben.
        try:
            from jarvis.ai.command_fallback import detect_timer_command
            parsed = detect_timer_command(when_text)
        except Exception:
            parsed = None
    if parsed is not None:
        seconds, note = parsed
        return now.timestamp() + float(seconds), "", note or ""
    return None, (f"Zeitangabe '{when_text}' nicht verstanden. Beispiele: "
                  "'morgen 08:00', 'heute 18:30', 'in 10 Minuten', "
                  "'24.12.2026 09:00'."), ""


def _normalize_repeat(value: Any) -> str:
    text = str(value or "none").strip().lower()
    mapping = {
        "": "none", "none": "none", "once": "none", "einmal": "none",
        "nein": "none", "keine": "none",
        "daily": "daily", "day": "daily", "taeglich": "daily",
        "täglich": "daily", "jeden tag": "daily",
        "weekly": "weekly", "week": "weekly", "woechentlich": "weekly",
        "wöchentlich": "weekly", "jede woche": "weekly",
    }
    return mapping.get(text, "")


def _entry_line(entry: dict) -> str:
    due = _display(float(entry.get("due_ts") or 0))
    repeat = {"daily": "taeglich", "weekly": "woechentlich"}.get(
        str(entry.get("repeat") or "none"), "")
    parts = [f"[{entry['id']}] {due}"]
    if repeat:
        parts.append(f"({repeat})")
    if entry.get("source"):
        parts.append(f"[{entry['source']}]")
    return " ".join(parts) + f": {entry['text']}"


def add_reminder(text: str, when: str = "", in_seconds: Any = None,
                 repeat: str = "none", source: str = "gui",
                 now_ts: Optional[float] = None) -> Tuple[bool, str]:
    """Legt eine Erinnerung an und plant sie ein."""
    repeat_norm = _normalize_repeat(repeat)
    if not repeat_norm:
        return False, ("Unbekannte Wiederholung. Erlaubt: none, daily, weekly.")
    due_ts, error, note = _parse_when(when, in_seconds, now_ts=now_ts)
    if due_ts is None:
        return False, error
    clean_text = re.sub(r"\s+", " ", str(text or note or "")).strip()
    if not clean_text:
        clean_text = "Erinnerung"
    clean_text = clean_text[:MAX_TEXT_CHARS]
    entry_id = "s" + str(int(time.time())) + secrets.token_hex(2)
    with _LOCK:
        _load_locked()
        if len(_ENTRIES) >= MAX_REMINDERS:
            return False, (f"Zu viele Erinnerungen ({MAX_REMINDERS}). "
                           "Bitte zuerst welche loeschen.")
        while entry_id in _ENTRIES:
            entry_id = "s" + str(int(time.time())) + secrets.token_hex(2)
        now_ts_val = time.time()
        entry = {
            "id": entry_id,
            "text": clean_text,
            "due": _iso(due_ts),
            "due_ts": float(due_ts),
            "created": _iso(now_ts_val),
            "source": str(source or "gui"),
            "repeat": repeat_norm,
        }
        _ENTRIES[entry_id] = entry
        try:
            _save_locked()
        except OSError as exc:
            _ENTRIES.pop(entry_id, None)
            return False, f"Erinnerung konnte nicht gespeichert werden: {exc}"
        _schedule_timer_locked(entry_id, float(due_ts) - now_ts_val)
    log.info("Erinnerung gespeichert: %s fuer %s (%s)", entry_id,
             _display(due_ts), entry["source"])
    repeat_label = {"daily": ", taeglich", "weekly": ", woechentlich"}.get(repeat_norm, "")
    return True, (f"Erinnerung gespeichert (ID {entry_id}): {clean_text} "
                  f"am {_display(due_ts)}{repeat_label}.")


def list_reminders() -> Tuple[bool, str]:
    with _LOCK:
        _load_locked()
        entries = sorted(_ENTRIES.values(), key=lambda e: float(e.get("due_ts") or 0))
    if not entries:
        return True, "Keine Erinnerungen gespeichert."
    lines = [f"Erinnerungen ({len(entries)}):"]
    lines.extend(_entry_line(entry) for entry in entries)
    return True, "\n".join(lines)


def cancel_reminder(entry_id: str) -> Tuple[bool, str]:
    key = str(entry_id or "").strip()
    if not key:
        return False, "Bitte die ID der Erinnerung angeben (siehe action='list')."
    with _LOCK:
        _load_locked()
        entry = _ENTRIES.pop(key, None)
        if entry is None:
            match = next((k for k, v in _ENTRIES.items()
                          if key.lower() in str(v.get("text") or "").lower()), None)
            if match:
                entry = _ENTRIES.pop(match, None)
                key = match
        if entry is None:
            return False, f"Keine Erinnerung mit ID '{entry_id}' gefunden."
        timer = _TIMERS.pop(key, None)
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass
        if entry.get("persist", True):
            try:
                _save_locked()
            except OSError as exc:
                return False, f"Erinnerung konnte nicht gespeichert werden: {exc}"
    return True, f"Erinnerung {key} geloescht: {entry.get('text')}"


def clear_reminders() -> Tuple[bool, str]:
    with _LOCK:
        _load_locked()
        count = len(_ENTRIES)
        had_persisted = any(entry.get("persist", True) for entry in _ENTRIES.values())
        for timer in _TIMERS.values():
            try:
                timer.cancel()
            except Exception:
                pass
        _TIMERS.clear()
        _ENTRIES.clear()
        if had_persisted or os.path.isfile(_schedule_path()):
            try:
                _save_locked()
            except OSError as exc:
                return False, f"Erinnerungen konnten nicht gespeichert werden: {exc}"
    return True, f"{count} Erinnerung(en) geloescht." if count else "Keine Erinnerungen vorhanden."


def schedule_call(action: str = "", text: str = "", when: str = "",
                  in_seconds: Any = None, repeat: str = "none",
                  id: str = "", source: str = "gui", **kwargs) -> Tuple[bool, str]:
    """Tool-Vertrag fuer ``schedule`` (add/list/cancel/clear)."""
    if when in (None, ""):
        when = kwargs.get("time") or kwargs.get("date") or ""
    if not text:
        text = kwargs.get("message") or kwargs.get("note") or ""
    if in_seconds in (None, ""):
        in_seconds = kwargs.get("seconds", kwargs.get("delay"))
    if not id:
        id = kwargs.get("reminder_id") or ""
    if not source:
        source = "gui"
    act = re.sub(r"[\s-]+", "_", str(action or "").strip().lower())
    if not act:
        act = "add" if (text or when or in_seconds not in (None, "")) else "list"
    if act in ("add", "create", "set", "remind", "erinnern", "neu", "new"):
        return add_reminder(text, when=when, in_seconds=in_seconds,
                            repeat=repeat, source=source)
    if act in ("list", "status", "show", "anzeigen", "auflisten"):
        return list_reminders()
    if act in ("cancel", "delete", "remove", "stop", "loeschen", "löschen"):
        return cancel_reminder(id or text)
    if act in ("clear", "reset", "clear_all", "leeren"):
        return clear_reminders()
    return False, (f"Unbekannte Aktion '{action}' fuer schedule. Erlaubt: "
                   "add, list, cancel, clear.")
