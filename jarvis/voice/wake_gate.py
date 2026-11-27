"""Leichtgewichtiges Wake-Word-Gate (openWakeWord) fuer den Standby-Modus.

Im Standby lauscht ausschliesslich ein kleines ONNX-Hotword-Modell (~1 MB,
80-ms-Frames) auf das Triggerwort 'Hey Jarvis'. In dieser Phase laufen weder
Whisper/STT noch das LLM. Erst nach einer Detektion mit ausreichender
Konfidenz gibt das Gate das Mikrofon fuer die eigentliche Befehlsaufnahme
frei; danach kehrt Jarvis automatisch in den Standby zurueck.
"""
from __future__ import annotations

import os
import queue
import shutil
import threading
import time
from typing import Callable, Optional

import numpy as np

from jarvis.config.settings import wakeword_dir
from jarvis.utils.logger import log

SAMPLE_RATE = 16000
FRAME_SIZE = 1280           # 80 ms - von openWakeWord vorgegeben
QUEUE_CAPACITY = 64         # ~5 s Puffer, aelteste Frames werden verworfen
WAKE_MODEL = "hey_jarvis"
WAKE_ONNX = os.path.join(wakeword_dir(), f"{WAKE_MODEL}_v0.1.onnx")
DEFAULT_THRESHOLD = 0.5
REFRACTORY_SECONDS = 2.0    # Schutz vor Doppel-Triggern (z.B. Echo)


class WakeGateUnavailableError(Exception):
    pass


def ensure_wake_model(allow_downloads: bool = False) -> None:
    """Stellt sicher, dass das Hotword-Modell lokal unter models/wakeword liegt."""
    if os.path.isfile(WAKE_ONNX):
        return
    try:
        import openwakeword
    except ImportError as exc:
        raise WakeGateUnavailableError(
            "Paket 'openwakeword' fehlt (pip install openwakeword)"
        ) from exc

    pkg_models_dir = os.path.join(
        os.path.dirname(openwakeword.__file__), "resources", "models"
    )
    pkg_onnx = os.path.join(pkg_models_dir, f"{WAKE_MODEL}_v0.1.onnx")
    if os.path.isfile(pkg_onnx):
        # Bereits im Paket vorhanden -> in unseren Datenordner kopieren.
        shutil.copy(pkg_onnx, WAKE_ONNX)
        return
    if not allow_downloads:
        raise WakeGateUnavailableError(
            f"Wake-Word-Modell '{WAKE_MODEL}' nicht gefunden und automatische "
            "Downloads deaktiviert (unter Einstellungen aktivierbar)"
        )
    log.info("Lade Wake-Word-Modell '%s' ...", WAKE_MODEL)
    openwakeword.utils.download_models([WAKE_MODEL])
    if not os.path.isfile(pkg_onnx):
        raise WakeGateUnavailableError(
            f"Wake-Word-Modell '{WAKE_MODEL}' konnte nicht geladen werden"
        )
    shutil.copy(pkg_onnx, WAKE_ONNX)


class WakeWordGate:
    """Streamt Mikrofon-Audio nur durch das Hotword-Modell (Standby-Phase)."""

    def __init__(self, device: Optional[int] = None,
                 threshold: float = DEFAULT_THRESHOLD,
                 allow_downloads: bool = False) -> None:
        ensure_wake_model(allow_downloads)
        self.device = device if device is not None and int(device) >= 0 else None
        self.threshold = max(0.05, min(0.95, float(threshold)))
        self._queue: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=QUEUE_CAPACITY)
        self._stream = None
        self._model = None
        self._model_lock = threading.Lock()
        self._last_trigger = 0.0

    # ------------------------------------------------------------------
    def _ensure_model_loaded(self) -> None:
        if self._model is not None:
            return
        with self._model_lock:
            if self._model is not None:
                return
            from openwakeword.model import Model
            if os.path.isfile(WAKE_ONNX):
                self._model = Model(
                    wakeword_models=[WAKE_ONNX], inference_framework="onnx"
                )
            else:
                # Fallback: ueber den Paketnamen laden.
                self._model = Model(
                    wakeword_models=[WAKE_MODEL], inference_framework="onnx"
                )

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ARG002
        if status:
            log.debug("Wake-Gate Audio-Status: %s", status)
        frame = indata.copy().reshape(-1).astype(np.int16)
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            try:
                self._queue.get_nowait()   # aeltesten Frame verwerfen
                self._queue.put_nowait(frame)
            except (queue.Empty, queue.Full):
                pass

    def start(self) -> None:
        """Oeffnet den Standby-Audiostream (nur Hotword-Erkennung)."""
        if self._stream is not None:
            return
        import sounddevice as sd
        self._ensure_model_loaded()
        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=FRAME_SIZE,
                device=self.device,
                callback=self._callback,
            )
            self._stream.start()
        except Exception as exc:
            if self._stream is not None:
                try:
                    self._stream.close()
                except Exception:
                    log.warning("Wake-Word-Stream konnte nicht geschlossen werden",
                                exc_info=True)
                self._stream = None
            raise WakeGateUnavailableError(
                f"Mikrofon fuer Wake-Word-Gate nicht verfuegbar ({exc})"
            ) from exc

    def stop(self) -> None:
        if self._stream is not None:
            stream, self._stream = self._stream, None
            try:
                stream.stop()
            except Exception:
                log.warning("Wake-Word-Stream konnte nicht gestoppt werden",
                            exc_info=True)
            try:
                stream.close()
            except Exception:
                log.warning("Wake-Word-Stream konnte nicht geschlossen werden",
                            exc_info=True)
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def clear_queue(self) -> None:
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break

    def read_frame(self, timeout: float = 0.05) -> Optional["np.ndarray"]:
        """Liest das naechste 80-ms-Frame aus dem Puffer (fuer Barge-In)."""
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty:
            return None

    def score_frame(self, frame: "np.ndarray") -> float:
        """Inferenz des Hotword-Modells auf einem 80-ms-Frame -> Score 0..1."""
        self._ensure_model_loaded()
        if frame is None or frame.size < FRAME_SIZE:
            return 0.0
        with self._model_lock:
            try:
                scores = self._model.predict(frame[:FRAME_SIZE])
            except Exception:
                log.exception("Wake-Word-Inferenz fehlgeschlagen")
                return 0.0
        return max(scores.values()) if scores else 0.0

    # ------------------------------------------------------------------
    def wait_for_trigger(self, should_continue: Callable[[], bool] = lambda: True) -> bool:
        """Blockiert im Standby bis zur Detektion (True) oder Abbruch (False).

        Verarbeitet ausschliesslich 80-ms-Frames mit dem kleinen Hotword-
        Modell - kein Whisper, kein LLM, kein Netzwerk.
        """
        buffer = np.zeros(0, dtype=np.int16)
        self._ensure_model_loaded()
        self.clear_queue()
        while should_continue():
            try:
                chunk = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            buffer = np.concatenate((buffer, chunk))
            while buffer.size >= FRAME_SIZE:
                frame, buffer = buffer[:FRAME_SIZE], buffer[FRAME_SIZE:]
                try:
                    scores = self._model.predict(frame)
                except Exception:
                    log.exception("Wake-Word-Inferenz fehlgeschlagen")
                    continue
                score = max(scores.values()) if scores else 0.0
                now = time.monotonic()
                if score >= self.threshold and now - self._last_trigger >= REFRACTORY_SECONDS:
                    self._last_trigger = now
                    self._model.reset()
                    log.info("Wake-Word erkannt (Score %.2f, Schwelle %.2f)",
                             score, self.threshold)
                    return True
        return False
