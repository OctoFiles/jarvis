"""Mikrofon-Aufnahme mit sounddevice (nicht blockierend fuer die GUI)."""
from __future__ import annotations

import collections
import threading
from typing import Deque, Optional

import numpy as np

from jarvis.utils.logger import log

SAMPLE_RATE = 16000
BLOCK_SIZE = 1024
LEVEL_HISTORY = 64
CALIBRATION_BLOCKS = 15
PRE_ROLL_BLOCKS = 32
SPEECH_SCALE = 2.5
SPEECH_THRESHOLD_FLOOR = 0.012


class MicUnavailableError(Exception):
    pass


class AudioRecorder:
    def __init__(self, device: Optional[int] = None) -> None:
        self.device = device if device is not None and int(device) >= 0 else None
        self._frames = []
        self._levels: Deque[float] = collections.deque(maxlen=LEVEL_HISTORY)
        self._lock = threading.Lock()
        self._stream = None
        self._threshold: Optional[float] = None
        self._capturing = False

    @property
    def level_count(self) -> int:
        return len(self._levels)

    def read_level(self) -> float:
        with self._lock:
            return self._levels[-1] if self._levels else 0.0

    def noise_floor(self) -> float:
        with self._lock:
            if not self._levels:
                return 0.01
            return float(np.median(np.asarray(self._levels)))

    def start(self) -> None:
        try:
            import sounddevice as sd
        except ImportError as exc:
            raise MicUnavailableError(
                "Das Paket 'sounddevice' fehlt: pip install sounddevice"
            ) from exc
        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=BLOCK_SIZE,
                device=self.device,
                callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            if self._stream is not None:
                try:
                    self._stream.close()
                except Exception:
                    log.warning("Audio-Stream konnte nicht geschlossen werden",
                                exc_info=True)
                self._stream = None
            log.exception("Mikrofon konnte nicht gestartet werden")
            raise MicUnavailableError(
                f"Mikrofon nicht verfuegbar. Ist ein Mikrofon angeschlossen und in Windows aktiviert? ({exc})"
            ) from exc

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ARG002
        if status:
            log.debug("Audio-Status: %s", status)
        rms = float(np.sqrt(np.mean(indata ** 2)) + 1e-9)
        with self._lock:
            self._levels.append(rms)
            if self._threshold is None and len(self._levels) >= CALIBRATION_BLOCKS:
                base = float(np.median(np.asarray(self._levels)))
                self._threshold = max(SPEECH_THRESHOLD_FLOOR, base * SPEECH_SCALE)
            if not self._capturing:
                if self._threshold is not None and rms > self._threshold:
                    self._capturing = True
            elif len(self._levels) >= LEVEL_HISTORY and max(self._levels) <= self._threshold:
                self._capturing = False
                self._frames = []
            self._frames.append(indata.copy())
            if not self._capturing and len(self._frames) > PRE_ROLL_BLOCKS:
                del self._frames[: len(self._frames) - PRE_ROLL_BLOCKS]

    def stop(self) -> np.ndarray:
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        with self._lock:
            self._capturing = False
            self._threshold = None
            if not self._frames:
                return np.zeros(0, dtype=np.float32)
            audio = np.concatenate(self._frames).reshape(-1).astype(np.float32)
            self._frames = []
        return _condition_audio(audio)


    def abort(self) -> None:
        with self._lock:
            self._frames = []
        self.stop()


def _condition_audio(audio: np.ndarray) -> np.ndarray:
    """DC-Offset entfernen und sehr leise Aufnahmen sanft anheben."""
    if audio.size == 0:
        return audio
    audio = audio - float(np.mean(audio))
    peak = float(np.max(np.abs(audio)))
    if 0.001 < peak < 0.45:
        # Leises Mikrofon: auf ~70 % Spitzenpegel anheben (max. x4).
        gain = min(4.0, 0.7 / peak)
        audio = audio * gain
    return np.clip(audio, -1.0, 1.0).astype(np.float32)
