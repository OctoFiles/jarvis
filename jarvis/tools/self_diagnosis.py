"""Selbsttest: Jarvis prueft seine eigene Verbindung, sein Modell und seine Bausteine.

Aufruf ueber das Werkzeug ``self_check`` ("Hey Jarvis, pruef dich mal",
"laeuft bei dir alles?", "bist du lokal oder online?"). Das Ergebnis ist ein
fertiger, sprechbarer Bericht - kein zweiter Modell-Durchlauf noetig.
"""
from __future__ import annotations

import glob
import os
import re
import time
from typing import List, Tuple

from jarvis.config.settings import Settings, logs_dir


def _use_gemini_stt(settings: Settings) -> bool:
    """Ob die Spracherkennung ueber Gemini laeuft (wie voice/cloud_stt.py)."""
    engine = (settings.stt_engine or "auto").strip().lower()
    if engine == "gemini":
        return True
    return engine == "auto" and bool((settings.api_key or "").strip())


def _check_llm(settings: Settings) -> Tuple[bool, str]:
    """Erreicht Jarvis sein Sprachmodell? Kurzer, billiger Aufruf."""
    try:
        import requests
    except Exception:
        return False, "HTTP-Bibliothek fehlt"
    url = (settings.base_url or "").rstrip("/") + "/models"
    headers = {}
    if (settings.api_key or "").strip() and not settings.is_local_mode:
        headers["Authorization"] = f"Bearer {settings.api_key.strip()}"
    started = time.monotonic()
    try:
        response = requests.get(url, headers=headers, timeout=5)
        ms = int((time.monotonic() - started) * 1000)
        if response.status_code >= 500:
            return False, f"Server antwortet mit Fehler {response.status_code}"
        return True, f"Verbindung steht, {ms} Millisekunden"
    except Exception as exc:
        hint = ""
        if settings.is_local_mode:
            hint = " (der lokale Server startet erst bei der ersten Anfrage)"
        return False, f"keine Verbindung: {type(exc).__name__}{hint}"


# "2026-11-29 19:39:42,262 [ERROR] jarvis: ..." -> nur die Meldung.
_LOG_PREFIX_RE = re.compile(
    r"^\d{4}-\d\d-\d\d[\s\d:,]+\[[A-Z]+\]\s*[\w.]*:\s*"
)


def _recent_log_problems(lines: int = 400) -> Tuple[int, str]:
    """Zaehlt Fehler/Tracebacks in den letzten Logzeilen, liefert den letzten."""
    try:
        folder = logs_dir()
        files = sorted(
            glob.glob(os.path.join(folder, "*.log")), key=os.path.getmtime
        )
        if not files:
            return 0, ""
        with open(files[-1], "r", encoding="utf-8", errors="replace") as handle:
            tail = handle.readlines()[-lines:]
    except Exception:
        return 0, ""
    error_lines = [line.strip() for line in tail if "[ERROR]" in line]
    tracebacks = sum(
        1 for line in tail if "Traceback (most recent call last)" in line
    )
    total = len(error_lines) + tracebacks
    if not total:
        return 0, ""
    if tracebacks and not error_lines:
        return total, "ein Absturz (Traceback)"
    last = _LOG_PREFIX_RE.sub("", error_lines[-1]) if error_lines else ""
    return total, last


def _trim(text: str, limit: int = 140) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[:limit].rstrip() + " ..."


def self_check() -> Tuple[bool, str]:
    """Prueft Modell, Verbindung, Sprache, Gedaechtnis und Log - als Bericht."""
    settings = Settings.load()
    mode = "lokal auf diesem PC" if settings.is_local_mode else "Cloud ueber die API"
    model = (settings.model_name or "").strip()
    if settings.is_local_mode:
        model = os.path.basename(settings.local_model_file or "") or model
    model = model or "unbekannt"

    reachable, connection = _check_llm(settings)
    problems: List[str] = []
    if not reachable:
        problems.append(f"Die Verbindung zum Sprachmodell fehlt: {connection}")
    if settings.is_local_mode and not (settings.local_model_file or "").strip():
        problems.append("Es ist kein lokales Modell ausgewaehlt")

    stt = "Gemini" if _use_gemini_stt(settings) else "Whisper lokal"
    if stt == "Gemini" and not (settings.api_key or "").strip():
        problems.append("Fuer die Gemini-Erkennung fehlt der API-Schluessel")

    voice = f"{settings.tts_engine}"
    if settings.tts_engine == "piper":
        voice += f" ({settings.piper_voice})"
    elif settings.tts_engine == "edge":
        voice += f" ({settings.tts_edge_voice})"
    elif settings.tts_engine == "kokoro":
        voice += f" ({settings.kokoro_voice})"
    if not settings.tts_enabled:
        problems.append("Die Sprachausgabe ist ausgeschaltet")

    mic = (settings.mic_device_name or "").strip() or "Standardgeraet"
    wake = "an" if settings.wake_word_enabled else "aus"

    memory_text = "nicht lesbar"
    try:
        from jarvis.memory.learning import counts as learning_counts
        from jarvis.memory.store import count as memory_count

        learned = learning_counts()
        memory_text = (
            f"{memory_count()} Eintraege, {learned['lessons']} offene Lektionen, "
            f"{learned['skills']} gemerkte Ablaeufe"
        )
    except Exception:
        problems.append("Das Gedaechtnis antwortete nicht")

    error_count, last_error = _recent_log_problems()
    if error_count:
        problems.append(f"Im Log stehen {error_count} Fehlerzeilen, zuletzt: {_trim(last_error)}")

    parts = [
        f"Ich bin Jarvis, eine KI auf diesem PC, und kein Mensch - ich kann irren.",
        f"Betrieb: {mode}, Modell {model}, {connection}.",
        f"Spracherkennung: {stt}. Stimme: {voice}.",
        f"Mikrofon: {mic}, Wake-Word {wake}.",
        f"Gedaechtnis: {memory_text}.",
    ]
    if settings.web_enabled:
        parts.append(
            f"Web-Bridge: Port {settings.web_port}"
            f"{' mit HTTPS' if settings.web_https else ''}."
        )
    if problems:
        parts.append("Auffaellig ist: " + " Ausserdem: ".join(problems) + ".")
    else:
        parts.append("Sonst ist alles in Ordnung.")
    return True, " ".join(parts)
