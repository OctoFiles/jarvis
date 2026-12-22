"""Schutz vor Whisper-Halluzinationen, Rauschen und TTS-Echo.

Wird von lokaler/Cloud-STT, PC-Sprachsteuerung, Web-Spracherkennung und
Anruf-Pfad gemeinsam genutzt. Die Filter sind absichtlich konservativ:
klare, laute Sprache bleibt erhalten; leise Stille/Rauschen und typische
Whisper-Floskeln bei geringer Energie werden verworfen.
"""
from __future__ import annotations

import io
import re
import wave
from typing import Any, Dict, Optional

import numpy as np

SAMPLE_RATE = 16000
MIN_SPEECH_RMS = 0.012       # darunter gilt ein Mitschnitt als Stille/Rauschen
LOW_ENERGY_RMS = 0.035       # typische Floskeln nur bei geringer Energie filtern
SPEECH_FRAME_RMS = 0.012
FRAME_SAMPLES = 320          # 20 ms bei 16 kHz

# Typische Whisper-Halluzinationen bei Stille/Rauschen. Die Muster matchen
# nur, wenn der GESAMTE Text eine solche Floskel ist (kein echter Befehl).
_TYPICAL_HALLUCINATION_RE = re.compile(
    r"^(?:"
    r"(?:vielen\s+)?dank(?:e)?(?:\s+(?:sch(?:ö|oe)n|f(?:ü|ue)r(?:s)?\s+"
    r"(?:zuschauen|zusch(?:ö|oe)ren|das\s+zuschauen|die\s+aufmerksamkeit)))?|"
    r"danke\s+f(?:ü|ue)r\s+(?:ihre\s+)?aufmerksamkeit|"
    r"untertitel\w*(?:\s+.*)?|"
    r"abonnier\w*(?:\s+.*)?|"
    r"tsch(?:ü|ue)ss(?:\s+.*)?|"
    r"bis\s+zum\s+n(?:ä|ae)chsten\s+mal|"
    r"mehr(?:e)?\s+videos?|"
    r"hallo\s+welt|"
    r"amara\.org.*|"
    r"copyright\s*.*"
    r")[!.,;:\s]*$",
    re.IGNORECASE,
)

_OLD_HALLUCINATION_RE = re.compile(
    r"^(danke f(?:ü|ue)rs? zuschauen|untertitel\w*(?:\s+.*)?|"
    r"abonnier\w*(?:\s+den\s+kanal)?|tsch(?:ü|ue)ss|bis zum n(?:ä|ae)chsten mal|"
    r"\.?\s*mehr(?:e)?\s+videos?|hallo\b\.?\s*welt)\b[!.]?$",
    re.IGNORECASE,
)

_STOPWORDS = {
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem",
    "einer", "und", "oder", "aber", "ist", "sind", "war", "bin", "bist",
    "ich", "du", "er", "sie", "es", "wir", "ihr", "mein", "dein", "sein",
    "nicht", "kein", "keine", "mit", "auf", "von", "zu", "im", "in", "am",
    "an", "als", "wie", "so", "dass", "da", "sich", "auch", "noch", "nur",
    "bitte", "mal", "ja", "nein", "ok", "okay",
}


def _to_float_audio(audio) -> np.ndarray:
    arr = np.asarray(audio)
    if arr.size == 0:
        return np.zeros(0, dtype=np.float32)
    if arr.dtype == np.int16:
        arr = arr.astype(np.float32) / 32768.0
    elif arr.dtype == np.int32:
        arr = arr.astype(np.float32) / 2147483648.0
    elif arr.dtype == np.uint8:
        arr = (arr.astype(np.float32) - 128.0) / 128.0
    else:
        arr = arr.astype(np.float32)
    return np.clip(arr.reshape(-1), -1.0, 1.0)


def audio_energy_stats(audio, sample_rate: int = SAMPLE_RATE) -> Dict[str, float]:
    """Liefert Dauer, RMS, Spitzenwert und Sprachanteil eines Signals."""
    data = _to_float_audio(audio)
    n = int(data.size)
    if n == 0 or sample_rate <= 0:
        return {"duration": 0.0, "rms": 0.0, "peak": 0.0,
                "speech_ratio": 0.0, "frames": 0}
    rms = float(np.sqrt(np.mean(data * data)) + 1e-12)
    peak = float(np.max(np.abs(data)))
    frame = max(1, int(round(sample_rate * 0.02)))
    count = max(1, n // frame)
    blocks = data[:count * frame].reshape(count, frame)
    levels = np.sqrt(np.mean(blocks * blocks, axis=1))
    speech_ratio = float(np.mean(levels >= SPEECH_FRAME_RMS))
    return {
        "duration": n / float(sample_rate),
        "rms": rms,
        "peak": peak,
        "speech_ratio": speech_ratio,
        "frames": int(count),
    }


def wav_energy_stats(wav_bytes: bytes) -> Optional[Dict[str, float]]:
    """Energie-Kennwerte aus WAV-Bytes (16-Bit/Mono oder Stereo)."""
    if not wav_bytes:
        return None
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav:
            rate = int(wav.getframerate() or SAMPLE_RATE)
            channels = max(1, int(wav.getnchannels() or 1))
            width = int(wav.getsampwidth() or 2)
            raw = wav.readframes(wav.getnframes())
        if width == 1:
            data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        elif width == 2:
            data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
        elif width == 4:
            data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
        else:
            return None
        if channels > 1:
            data = data.reshape(-1, channels).mean(axis=1)
        return audio_energy_stats(data, rate)
    except Exception:
        return None


def wav_path_energy_stats(path: str) -> Optional[Dict[str, float]]:
    try:
        with open(path, "rb") as fh:
            return wav_energy_stats(fh.read())
    except Exception:
        return None


def normalize_text(text: str) -> str:
    lowered = (text or "").lower()
    for src, dst in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        lowered = lowered.replace(src, dst)
    cleaned = re.sub(r"[^a-z0-9]+", " ", lowered)
    return re.sub(r"\s+", " ", cleaned).strip()


def is_typical_hallucination(text: str) -> bool:
    clean = (text or "").strip()
    if not clean:
        return True
    return bool(_TYPICAL_HALLUCINATION_RE.match(clean))


def is_low_energy(stats: Optional[Dict[str, float]]) -> bool:
    if not stats:
        return False
    return (
        float(stats.get("rms", 1.0)) < MIN_SPEECH_RMS
        or float(stats.get("speech_ratio", 1.0)) < 0.05
        or float(stats.get("duration", 1.0)) < 0.25
    )


def drop_reason(
    text: str,
    *,
    stats: Optional[Dict[str, float]] = None,
    no_speech_prob: Optional[float] = None,
    avg_logprob: Optional[float] = None,
) -> str:
    """Gibt einen Grund zurueck, wenn der Transkript-Text verworfen werden soll."""
    clean = (text or "").strip()
    if not clean:
        return "leer"
    try:
        nsp = float(no_speech_prob) if no_speech_prob is not None else None
    except (TypeError, ValueError):
        nsp = None
    try:
        alp = float(avg_logprob) if avg_logprob is not None else None
    except (TypeError, ValueError):
        alp = None
    if nsp is not None and nsp >= 0.6 and (alp is None or alp < -0.3):
        return f"no_speech_prob={nsp:.2f}"
    if stats is not None:
        if is_low_energy(stats):
            return (
                "geringe Energie "
                f"(rms={float(stats.get('rms', 0.0)):.4f}, "
                f"sprache={float(stats.get('speech_ratio', 0.0)):.2f})"
            )
        if (is_typical_hallucination(clean)
                and float(stats.get("rms", 0.0)) < LOW_ENERGY_RMS):
            return "typische Whisper-Floskel bei geringer Energie"
        return ""
    # Ohne Audio-Kennwerte (z.B. unbekanntes Dateiformat): bekannte harte
    # Floskeln und die erweiterte Sperrliste verwerfen.
    if _OLD_HALLUCINATION_RE.match(clean) or is_typical_hallucination(clean):
        return "typische Whisper-Floskel"
    return ""


def clean_transcript(
    text: str,
    *,
    audio=None,
    stats: Optional[Dict[str, float]] = None,
    wav_path: Optional[str] = None,
    wav_bytes: Optional[bytes] = None,
    no_speech_prob: Optional[float] = None,
    avg_logprob: Optional[float] = None,
    logger: Any = None,
) -> str:
    """Filtert Halluzinationen/Rauschen und liefert den bereinigten Text."""
    clean = (text or "").strip()
    if stats is None and audio is not None:
        stats = audio_energy_stats(audio)
    if stats is None and wav_bytes:
        stats = wav_energy_stats(wav_bytes)
    if stats is None and wav_path:
        stats = wav_path_energy_stats(wav_path)
    reason = drop_reason(
        clean, stats=stats, no_speech_prob=no_speech_prob,
        avg_logprob=avg_logprob,
    )
    if reason:
        if logger is not None and clean:
            try:
                logger.info("STT verworfen (%s): %r", reason, clean[:80])
            except Exception:
                pass
        return ""
    return clean


def content_words(text: str) -> set:
    words = set(normalize_text(text).split())
    content = words - _STOPWORDS
    return content or words


def speech_overlap(heard: str, spoken: str) -> float:
    """Anteil der gehoerten Inhaltswoerter, die in der TTS-Ausgabe stecken."""
    heard_words = content_words(heard)
    spoken_words = content_words(spoken)
    if not heard_words or not spoken_words:
        return 0.0
    return len(heard_words & spoken_words) / len(heard_words)


def is_echo_text(heard: str, spoken: str, threshold: float = 0.75) -> bool:
    """True, wenn eine Transkription nur die eigene TTS-Ausgabe wiederholt."""
    h = normalize_text(heard)
    s = normalize_text(spoken)
    if not h or not s:
        return False
    if h == s:
        return True
    if len(h) >= 4 and (h in s or s in h):
        return True
    return speech_overlap(heard, spoken) >= threshold


def should_drop_hallucination(text: str, **kwargs) -> bool:
    """Kurzform fuer Tests/Aufrufer: True, wenn der Text verworfen wird."""
    stats = kwargs.get("stats")
    if stats is None and kwargs.get("audio") is not None:
        stats = audio_energy_stats(kwargs["audio"])
    return bool(clean_transcript(text, **kwargs)) is False and bool((text or "").strip())
