"""Kurze, nicht-blockierende Audio-Rueckmeldungen fuer J.A.R.V.I.S.

Erzeugt kleine WAV-Toene (Sinus mit Ein/Ausblende) und spielt sie
asynchron ab (Windows: winsound, Linux: paplay/pw-play/ffplay ueber
``jarvis.utils.platform_compat``) - ohne GUI oder Agent-Thread zu blockieren.

  - success(): angenehmer Zwei-Ton-Chime bei erledigter Aktion
  - error():   tiefer Buzz bei Fehlern
  - ack():     kurzer Ton, wenn Jarvis die Aufmerksamkeit bestaetigt (Wake)
"""
from __future__ import annotations

import io
import math
import struct
import threading

from jarvis.utils import platform_compat

_SAMPLE_RATE = 44100


def _sine_pcm(freq: float, duration: float, volume: float) -> bytes:
    n = max(1, int(duration * _SAMPLE_RATE))
    out = bytearray()
    attack = min(0.01, duration / 3.0)
    release = min(0.05, duration / 2.0)
    for i in range(n):
        t = i / _SAMPLE_RATE
        env = min(1.0, t / attack) * min(1.0, (duration - t) / release)
        env = max(0.0, env)
        sample = int(32767 * volume * env * math.sin(2.0 * math.pi * freq * t))
        out += struct.pack("<h", sample)
    return bytes(out)


def _make_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with __import__("wave").open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def _cue_success() -> bytes:
    return _make_wav(
        _sine_pcm(880.0, 0.13, 0.20) + _sine_pcm(1318.5, 0.20, 0.18)
    )


def _cue_error() -> bytes:
    return _make_wav(
        _sine_pcm(120.0, 0.26, 0.28) + _sine_pcm(90.0, 0.30, 0.26)
    )


def _cue_ack() -> bytes:
    return _make_wav(_sine_pcm(660.0, 0.09, 0.15))


# Rezepte werden erst gebraucht, nicht beim Import -> der Start zahlt die
# Sinus-Berechnung nicht mehr.
_CUE_RECIPES = {
    "success": _cue_success,
    "error": _cue_error,
    "ack": _cue_ack,
}


class CuePlayer:
    def __init__(self) -> None:
        self._last_wav: bytes = b""
        self._retired_wav: list = []
        self._lock = threading.Lock()
        # Die Töne sind konstant -> genau einmal berechnen. Vorher wurden pro
        # Tool-Aktion ~15.000-25.000 Python-Iterationen (Sinus + struct.pack)
        # im GUI-Thread ausgeführt, weil _on_tool_cue über den Agent queued
        # dort landete. Das war der spürbare Hänger bei jedem Tool-Call.
        self._wavs: dict = {}

    def _play(self, data: bytes) -> None:
        if not data:
            return
        with self._lock:
            if self._last_wav:
                self._retired_wav.append(self._last_wav)
                while len(self._retired_wav) > 4:
                    del self._retired_wav[0]
            # Referenz halten, damit der Puffer waehrend der Async-Wiedergabe
            # nicht vom Garbage Collector freigegeben wird (Windows:
            # SND_MEMORY, Linux: temporaere Datei im Player).
            self._last_wav = data
            try:
                platform_compat.play_wav_bytes(self._last_wav)
            except Exception:
                pass

    def _wav(self, name: str):
        """Liefert den fertigen WAV-Byte-Puffer, Erzeugung nur beim ersten Mal."""
        wav = self._wavs.get(name)
        if wav is None:
            wav = _CUE_RECIPES[name]()
            self._wavs[name] = wav
        return wav

    def success(self) -> None:
        self._play(self._wav("success"))

    def error(self) -> None:
        self._play(self._wav("error"))

    def ack(self) -> None:
        self._play(self._wav("ack"))
