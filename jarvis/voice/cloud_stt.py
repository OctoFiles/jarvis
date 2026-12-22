"""Spracherkennung ueber Google Gemini (Audio geht direkt an das Modell).

Warum: Das lokale Whisper-Modell ``small`` ist auf kurze Befehle optimiert.
Bei laengerer, freier Rede - und erst recht bei Gesang ueber Musik - hoert es
nur noch Bruchstuecke ("Ja", "Nein"). Gemini versteht Audio samt Musik und
Liedtexten, deshalb laeuft die Erkennung dort, solange ein API-Key gesetzt ist.
Schlaegt der Aufruf fehl (kein Netz, Kontingent), faellt der Aufrufer auf
Whisper zurueck - Sprache bleibt also immer bedienbar.
"""
from __future__ import annotations

import base64
import json
import time
from typing import Optional

from jarvis.utils.logger import log
from jarvis.voice.hallucination import (
    clean_transcript,
    is_low_energy,
    wav_energy_stats,
)

GEMINI_HOST = "generativelanguage.googleapis.com"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# Google benennt Audio-Modelle regelmaessig um und schaltet alte fuer neue
# Keys ab ("no longer available to new users"). Deshalb wird bei einem
# Modell-Fehler der naechste Name probiert, statt die Erkennung aufzugeben.
FALLBACK_MODELS = ("gemini-flash-lite-latest", "gemini-3.1-flash-lite",
                   "gemini-2.5-flash-lite", "gemini-2.5-flash")
# Inline-Audio ist auf 20 MB Anfrage begrenzt; Base64 blaeht um 4/3 auf.
MAX_AUDIO_BYTES = 12_000_000

_PROMPT = (
    "Transkribiere diese Audiodatei vollstaendig und woertlich. "
    "Gib allen gesprochenen Text wieder - auch Gesang, Liedtexte, "
    "Fremdwoerter und Namen - in der Originalsprache. "
    "Antworte ausschliesslich mit dem erkannten Text, ohne Anfuehrungszeichen, "
    "ohne Zeitstempel und ohne Kommentare. Ist nichts zu hoeren, antworte mit "
    "einem leeren Text."
)


class CloudSTTError(Exception):
    pass


def gemini_root(base_url: str) -> str:
    """Basis-URL der Gemini-API aus einer (OpenAI-kompatiblen) Konfiguration.

    ``https://generativelanguage.googleapis.com/v1beta/openai`` -> Host-Wurzel.
    Leer, wenn der konfigurierte Dienst kein Gemini ist.
    """
    url = (base_url or "").strip().rstrip("/")
    if GEMINI_HOST not in url:
        return ""
    scheme = "https://" if url.startswith("https://") else "http://"
    return scheme + GEMINI_HOST


def transcribe_wav(
    wav_bytes: bytes,
    api_key: str,
    model: str = DEFAULT_MODEL,
    language: str = "de",
    timeout: float = 120.0,
) -> str:
    """Transkribiert 16-kHz-Mono-WAV-Bytes ueber Gemini. Gibt Text zurueck."""
    key = (api_key or "").strip()
    if not key:
        raise CloudSTTError("kein API-Key gesetzt")
    if not wav_bytes:
        return ""
    if len(wav_bytes) > MAX_AUDIO_BYTES:
        raise CloudSTTError(
            f"Aufnahme zu gross fuer Gemini ({len(wav_bytes) / 1_000_000:.1f} MB)"
        )
    stats = wav_energy_stats(wav_bytes)
    if stats is not None and is_low_energy(stats):
        log.info(
            "Gemini-STT uebersprungen (Stille/Rauschen, rms=%.4f, sprache=%.2f)",
            stats.get("rms", 0.0), stats.get("speech_ratio", 0.0),
        )
        return ""
    candidates: list = []
    for name in ((model or DEFAULT_MODEL),) + FALLBACK_MODELS:
        clean = (name or "").strip()
        if clean and clean not in candidates:
            candidates.append(clean)
    try:
        budget = float(timeout)
    except (TypeError, ValueError):
        budget = 120.0
    if budget <= 0:
        budget = 120.0
    # Gesamtzeit gilt fuer ALLE Modellversuche zusammen; sonst kann eine
    # Kette aus Fallback-Modellen die Sprachsteuerung minutenlang blockieren.
    deadline = time.monotonic() + budget
    last_error: Optional[CloudSTTError] = None
    for name in candidates:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if last_error is None:
                last_error = CloudSTTError("Zeitlimit fuer Gemini-Spracherkennung erreicht")
            break
        try:
            text = _transcribe_once(wav_bytes, key, name, language, remaining)
            return clean_transcript(text, stats=stats, logger=log)
        except CloudSTTError as exc:
            message = str(exc).lower()
            # Nur Modell-Probleme rechtfertigen einen zweiten Versuch;
            # Kontingent-/Netzfehler wuerden alle Modelle gleich treffen.
            if not any(k in message for k in (
                "no longer available", "not found", "not supported",
                "does not support", "invalid model", "unsupported model",
                # 503 = Modell ueberlastet; ein anderes Modell antwortet oft.
                "http 503", "high demand", "overloaded", "unavailable",
            )):
                raise
            log.warning("Gemini-Modell '%s' nicht nutzbar (%s)", name, exc)
            last_error = exc
    raise last_error or CloudSTTError("kein Gemini-Modell verfuegbar")


def _transcribe_once(
    wav_bytes: bytes,
    key: str,
    name: str,
    language: str,
    timeout: float,
) -> str:
    url = (
        f"https://{GEMINI_HOST}/v1beta/models/{name}:generateContent"
        f"?key={key}"
    )
    lang = (language or "").strip()
    prompt = _PROMPT + (f" Sprache: {lang}." if lang and lang != "auto" else "")
    payload = {
        "contents": [{
            "parts": [
                {"text": prompt},
                {
                    "inline_data": {
                        "mime_type": "audio/wav",
                        "data": base64.b64encode(wav_bytes).decode("ascii"),
                    }
                },
            ]
        }],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 8192},
    }
    try:
        import httpx
    except ImportError as exc:  # httpx ist Pflichtabhaengigkeit des Clients
        raise CloudSTTError("httpx fehlt") from exc
    try:
        total = max(1.0, float(timeout or 0))
        request_timeout = httpx.Timeout(total, connect=min(5.0, total))
        response = httpx.post(url, json=payload, timeout=request_timeout)
    except Exception as exc:  # noqa: BLE001 - Netzfehler -> lokaler Fallback
        raise CloudSTTError(f"Verbindung fehlgeschlagen: {exc}") from exc
    if response.status_code != 200:
        detail = ""
        try:
            data = response.json()
            detail = (data.get("error") or {}).get("message") or ""
        except Exception:
            detail = (response.text or "")[:200]
        raise CloudSTTError(f"HTTP {response.status_code}: {detail}".strip())
    try:
        data = response.json()
    except json.JSONDecodeError as exc:
        raise CloudSTTError("Antwort war kein JSON") from exc
    candidates = data.get("candidates") or []
    if not candidates:
        blocked = (data.get("promptFeedback") or {}).get("blockReason")
        raise CloudSTTError(f"keine Antwort ({blocked or 'unbekannt'})")
    parts = ((candidates[0].get("content") or {}).get("parts")) or []
    text = "".join(
        str(part.get("text") or "") for part in parts if isinstance(part, dict)
    ).strip()
    log.info("Gemini-Spracherkennung (%s, %.1f MB): %r",
             name, len(wav_bytes) / 1_000_000, text[:80])
    return text


def wav_bytes_from_pcm(audio, sample_rate: int) -> bytes:
    """Packt Float32-Mono-PCM in ein 16-Bit-WAV (fuer den Gemini-Upload)."""
    import io
    import wave

    import numpy as np

    samples = np.clip(np.asarray(audio, dtype=np.float32).reshape(-1), -1.0, 1.0)
    pcm = (samples * 32767.0).astype("<i2").tobytes()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(int(sample_rate))
        handle.writeframes(pcm)
    return buffer.getvalue()


def read_wav_bytes(path: str) -> Optional[bytes]:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise CloudSTTError(f"Audiodatei nicht lesbar: {exc}") from exc
