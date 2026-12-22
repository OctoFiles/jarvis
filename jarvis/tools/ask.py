"""Rueckfragen mitten in einer Aufgabe.

Bisher galt: Jarvis stellt eine Frage, beendet den Durchlauf, der Nutzer
antwortet, und der naechste Durchlauf startet ohne den alten Kontext. Hier
dreht sich das um: das Werkzeug ``ask_user`` legt eine Frage vor, blockiert
den laufenden Durchlauf und gibt die naechste Nutzer-Aeusserung als
Tool-Ergebnis zurueck - die Aufgabe laeuft danach in derselben Runde weiter.

Kanaele (nur Anzeige - die Antwort kommt immer ueber ``answer()``):

* GUI: ``Agent.question_needed`` -> Chatblase + Sprachausgabe.
* Web: ``web_bridge`` zeigt das Ereignis ``question`` auf dem Handy.
* Antworten laufen ueber ``Agent.submit`` (Text, Sprache, Web, Telegram),
  das bei offener Frage direkt ``answer()`` aufruft instead zu queuen.
"""

from __future__ import annotations

import threading
from typing import Callable, List

from jarvis.utils.logger import log

# Anzeige-Kanaele: fn(frage, optionen) -> None
_PROVIDERS: List[Callable[[str, str], None]] = []

_STATE = {"open": False, "frage": "", "antwort": ""}
_EVENT = threading.Event()
_LOCK = threading.Lock()

DEFAULT_TIMEOUT = 180.0


def add_provider(fn: Callable[[str, str], None]) -> None:
    """Traegt einen Kanal ein, der die Frage sichtbar macht."""
    if fn not in _PROVIDERS:
        _PROVIDERS.append(fn)


def is_open() -> bool:
    """Wartet Jarvis gerade auf eine Antwort?"""
    with _LOCK:
        return bool(_STATE["open"])


def pending_question() -> str:
    with _LOCK:
        return str(_STATE["frage"] or "") if _STATE["open"] else ""


def answer(text: str) -> bool:
    """Nimmt die Antwort eines wartenden Durchlaufs entgegen."""
    with _LOCK:
        if not _STATE["open"]:
            return False
        _STATE["antwort"] = str(text or "").strip()
        _STATE["open"] = False
        _EVENT.set()
    log.info("Rueckfrage beantwortet: %.80s", _STATE["antwort"])
    return True


def cancel() -> bool:
    """Bricht eine offene Rueckfrage ab (z. B. bei "stopp").

    Der wartende Durchlauf bekommt eine leere Antwort und laeuft weiter,
    statt bis zum Timeout (180 s) zu blockieren.
    """
    with _LOCK:
        if not _STATE["open"]:
            return False
        _STATE["antwort"] = ""
        _STATE["open"] = False
        _EVENT.set()
    log.info("Rueckfrage abgebrochen")
    return True


def ask(frage: str, optionen: str = "", timeout: float = DEFAULT_TIMEOUT) -> str:
    """Zeigt die Frage und wartet auf die Antwort (String, ggf. leer)."""
    text = str(frage or "").strip()[:600]
    if not text:
        return ""
    with _LOCK:
        if _STATE["open"]:
            return ""
        _STATE.update({"open": True, "frage": text, "antwort": ""})
        _EVENT.clear()
    for provider in list(_PROVIDERS):
        try:
            provider(text, str(optionen or "")[:300])
        except Exception:
            log.exception("Rueckfrage-Kanal fehlgeschlagen")
    got = _EVENT.wait(timeout=timeout)
    with _LOCK:
        _STATE["open"] = False
        antwort = str(_STATE["antwort"] or "")
        _STATE["antwort"] = ""
    if not got:
        log.info("Rueckfrage ohne Antwort (Timeout %.0f s)", timeout)
        return ""
    log.info("Rueckfrage beantwortet, mache weiter")
    return antwort
