"""Mikrofon-Aufnahme mit sounddevice (nicht blockierend fuer die GUI)."""
from __future__ import annotations

import collections
import threading
from typing import Deque, Optional

import numpy as np

from jarvis.utils.logger import log

SAMPLE_RATE = 16000
BLOCK_SIZE = 1024
# Viele USB-/Realtek-Geraete koennen 16 kHz mono nicht oeffnen
# (PaErrorCode -9997 "Invalid sample rate"). Deshalb in natives Formaten
# aufnehmen und erst danach auf 16 kHz Mono heruntermischen.
CAPTURE_ATTEMPTS = ((16000, 1), (48000, 1), (48000, 2), (44100, 1),
                    (44100, 2), (32000, 1))
LEVEL_HISTORY = 64
CALIBRATION_BLOCKS = 15
PRE_ROLL_BLOCKS = 32
SPEECH_SCALE = 2.5
# 0,003 statt 0,012: viele USB-Mikrofone liefern nur RMS 0,001-0,003, eine
# hoehere Schwelle verschluckt die komplette Sprache.
SPEECH_THRESHOLD_FLOOR = 0.003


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
        self._rate = SAMPLE_RATE
        self._channels = 1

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
        except OSError as exc:
            # sounddevice laeuft, findet aber die Systembibliothek PortAudio
            # nicht (Linux: libportaudio.so.2). Ohne diesen Zweig kam ein rohes
            # OSError aus dem Aufnahmestart, das die Sprachsteuerung nicht als
            # Mikrofonfehler erkannt hat.
            raise MicUnavailableError(
                "PortAudio fehlt - Mikrofon nicht nutzbar "
                f"({exc}). Nobara/Fedora: sudo dnf install portaudio, "
                "CachyOS/Arch: sudo pacman -S portaudio"
            ) from exc
        last_error = None
        for rate, channels in CAPTURE_ATTEMPTS:
            try:
                stream = sd.InputStream(
                    samplerate=rate,
                    channels=channels,
                    dtype="float32",
                    blocksize=BLOCK_SIZE,
                    device=self.device,
                    callback=self._callback,
                )
                stream.start()
                self._stream = stream
                self._rate = rate
                self._channels = channels
                if (rate, channels) != (SAMPLE_RATE, 1):
                    log.info("Aufnahme laeuft auf %d Hz / %d Kanal (Umrechnung "
                             "auf 16 kHz Mono)", rate, channels)
                return
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                self._stream = None
                continue
        log.warning("Mikrofon konnte nicht gestartet werden (%s)", last_error)
        raise MicUnavailableError(
            "Mikrofon nicht verfuegbar. Ist ein Mikrofon angeschlossen und im "
            f"System aktiviert? ({last_error})"
        )

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ARG002
        # PortAudio beendet den Stream, wenn der Callback eine Ausnahme wirft.
        # Ein einzelner Rechenfehler darf die Aufnahme nicht abwuergen.
        try:
            self._process_block(indata, status)
        except Exception:
            log.debug("Audio-Block konnte nicht verarbeitet werden", exc_info=True)

    def _process_block(self, indata, status) -> None:
        if status:
            log.debug("Audio-Status: %s", status)
        samples = np.asarray(indata, dtype=np.float32)
        if samples.ndim == 2 and samples.shape[1] > 1:
            samples = samples.mean(axis=1)
        else:
            samples = samples.reshape(-1)
        rms = float(np.sqrt(np.mean(samples ** 2)) + 1e-9)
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
            self._frames.append(samples.copy())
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
            rate = self._rate
        return _condition_audio(_to_16k(audio, rate))


    def abort(self) -> None:
        with self._lock:
            self._frames = []
        self.stop()


def _to_16k(audio: np.ndarray, rate: int) -> np.ndarray:
    """Rechnet eine Mono-Aufnahme auf 16 kHz herunter (Whisper-Format)."""
    if audio.size == 0 or rate == SAMPLE_RATE:
        return audio
    if rate % SAMPLE_RATE == 0:
        return audio[:: rate // SAMPLE_RATE].copy()
    target = max(1, int(round(audio.size * SAMPLE_RATE / rate)))
    return np.interp(
        np.linspace(0, audio.size - 1, target, dtype=np.float32),
        np.arange(audio.size, dtype=np.float32),
        audio,
    ).astype(np.float32)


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
