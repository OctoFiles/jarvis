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
from collections import deque
from typing import Callable, Optional

import numpy as np

from jarvis.config.settings import wakeword_dir
from jarvis.utils.logger import log
from jarvis.voice import mic_select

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
                 allow_downloads: bool = False,
                 device_name: str = "") -> None:
        ensure_wake_model(allow_downloads)
        self.device = device if device is not None and int(device) >= 0 else None
        self.device_name = (device_name or "").strip()
        self.threshold = max(0.05, min(0.95, float(threshold)))
        self._queue: "queue.Queue[np.ndarray]" = queue.Queue(maxsize=QUEUE_CAPACITY)
        self._stream = None
        self._model = None
        self._model_lock = threading.Lock()
        self._last_trigger = 0.0
        # Wahr, wenn der letzte Trigger von "Jetzt zuhoeren" kam (ohne
        # Wake-Word). Die Zweitpruefung auf "Jarvis" wird dann uebersprungen.
        self.last_trigger_manual = False
        self._capture_rate = SAMPLE_RATE
        self._channels = 1
        self._residual = np.zeros(0, dtype=np.int16)
        self._callback_frames = 0
        # Diagnose: hoechster Sample-Wert seit dem Oeffnen + Zeitpunkt des
        # letzten echten Signals. Damit erkennt das Gate ein stummes Mikrofon.
        self._peak = 0
        self._last_signal = 0.0
        self._last_rescan = 0.0
        self.active_device: Optional[int] = None
        self.device_label = ""
        self.signal_ok = False
        self._paused = False
        # Mitschnitt der letzten Sekunden im Standby: mit ihm kann nach einem
        # Treffer geprueft werden, ob dort wirklich "Jarvis" gesagt wurde
        # (Fehltreffer durch Musik/Gerauesche erkennen kein Wort).
        self._history: "deque[np.ndarray]" = deque(maxlen=40)   # ~3,2 s
        self._last_wake_audio: Optional["np.ndarray"] = None
        # Raum-Grundrauschen im Standby (RMS pro 80-ms-Frame, ~4 s).
        self._ambient: "deque[float]" = deque(maxlen=50)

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

    def _mono_16k(self, indata) -> "np.ndarray":
        """Wandelt den Treiber-Stream in 16-kHz-Mono fuer openWakeWord um."""
        samples = np.asarray(indata, dtype=np.float32)
        if samples.ndim == 2 and samples.shape[1] > 1:
            samples = samples.mean(axis=1)
        else:
            samples = samples.reshape(-1)
        rate = int(self._capture_rate)
        if rate != SAMPLE_RATE and samples.size:
            if rate == 48000:
                # 48 kHz -> 16 kHz: exakt jeder dritte Sample.
                samples = samples[::3]
            else:
                target = max(1, int(round(samples.size * SAMPLE_RATE / rate)))
                samples = np.interp(
                    np.linspace(0, samples.size - 1, target, dtype=np.float32),
                    np.arange(samples.size, dtype=np.float32),
                    samples,
                )
        return np.clip(samples, -32768, 32767).astype(np.int16)

    def _callback(self, indata, frames, time_info, status) -> None:  # noqa: ARG002
        # PortAudio beendet den Stream, wenn der Callback eine Ausnahme wirft.
        # Ein Rechenfehler darf das Wake-Gate nicht still abschalten.
        try:
            self._process_frames(indata, status)
        except Exception:
            log.debug("Wake-Gate Audio-Block fehlgeschlagen", exc_info=True)

    def _process_frames(self, indata, status) -> None:
        self._callback_frames += 1
        if status:
            log.debug("Wake-Gate Audio-Status: %s", status)
        mono = self._mono_16k(indata)
        if not mono.size:
            return
        peak = int(np.abs(indata).max()) if np.size(indata) else 0
        if peak > self._peak:
            self._peak = peak
        if peak >= mic_select.SILENCE_PEAK:
            self._last_signal = time.monotonic()
        self._residual = np.concatenate((self._residual, mono))
        while self._residual.size >= FRAME_SIZE:
            frame = self._residual[:FRAME_SIZE]
            self._residual = self._residual[FRAME_SIZE:]
            try:
                self._queue.put_nowait(frame)
            except queue.Full:
                try:
                    self._queue.get_nowait()   # aeltesten Frame verwerfen
                    self._queue.put_nowait(frame)
                except (queue.Empty, queue.Full):
                    pass

    def _open_device(self, device: Optional[int], verify: bool = True,
                     verify_seconds: float = 0.6) -> bool:
        """Oeffnet einen Audiostream und prueft, ob dort wirklich Ton ankommt."""
        try:
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            log.debug("Wake-Gate: sounddevice nicht nutzbar (%s)", exc)
            return False
        last_error = None
        for rate, channels in mic_select.ATTEMPTS:
            try:
                stream = sd.InputStream(
                    samplerate=rate,
                    channels=channels,
                    dtype="int16",
                    blocksize=0,
                    device=device,
                    callback=self._callback,
                )
                self._capture_rate = rate
                self._channels = channels
                self._residual = np.zeros(0, dtype=np.int16)
                self._peak = 0
                self._callback_frames = 0
                self._last_signal = time.monotonic()
                stream.start()
                self._stream = stream
                self.device = device
                self.active_device = device
                if not verify:
                    self.signal_ok = True
                    return True
                time.sleep(verify_seconds)
                if self._peak >= mic_select.SILENCE_PEAK:
                    self.signal_ok = True
                    return True
                # Stream offen, aber kein einziges Frame angekommen: dieses
                # Format (Rate/Kanaele) liefert bei dem Geraet nichts. Dann
                # naechsten Versuch (z.B. 16000/1) probieren statt aufgeben.
                if self._callback_frames == 0:
                    self._close_stream()
                    continue
                # Geraet liefert nur Quantisierungsrauschen -> naechstes.
                self._close_stream()
                return False
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                self._close_stream()
        if last_error is not None:
            log.debug("Wake-Gate: Geraet %s nicht oeffenbar (%s)",
                      device, last_error)
        return False

    def _candidates(self) -> list[dict]:
        """Moegliche Mikrofone in sinnvoller Reihenfolge (besste zuerst)."""
        devices = mic_select.input_devices()
        if not devices:
            return []
        ordered: list[dict] = []
        resolved = mic_select.resolve_index(
            self.device_name, self.device if self.device is not None else -1,
            devices)
        for dev in devices:
            if resolved is not None and dev["index"] == resolved:
                ordered.append(dev)
        # Echte Mikrofone vor Loopback-Geraeten; im Shared-Mode (WASAPI/MME)
        # lassen sich Geraete deutlich schneller pruefen als ueber WDM-KS.
        def api_rank(dev: dict) -> int:
            api = str(dev.get("hostapi", "")).lower()
            for rank, hint in enumerate(("wasapi", "mme", "directsound")):
                if hint in api:
                    return rank
            return 3

        # Auf Linux zuerst die PipeWire-/ALSA-Standardgeraete ("pipewire",
        # "default"): sie folgen der Systemstandardquelle (inkl. USB-/BT-Mikro)
        # und sind zuverlaessig mit dem Mikrofon verbunden. Rohe ALSA-HW-
        # Geraete koennen stumm sein und kommen danach.
        def auto_rank(dev: dict) -> tuple:
            name = str(dev.get("name", "")).strip().lower()
            preferred = 0 if name in ("pipewire", "default") else 1
            return (preferred, api_rank(dev))

        for dev in sorted((d for d in devices if not d["loopback"]),
                          key=auto_rank):
            if dev in ordered:
                continue
            ordered.append(dev)
        for dev in devices:
            if dev not in ordered:
                ordered.append(dev)
        return ordered

    def start(self) -> None:
        """Oeffnet den Standby-Audiostream (nur Hotword-Erkennung)."""
        if self._stream is not None:
            return
        self._ensure_model_loaded()
        candidates = self._candidates()
        if not candidates:
            try:
                import sounddevice  # noqa: F401
            except (ImportError, OSError) as exc:
                raise WakeGateUnavailableError(
                    "Mikrofon-Bibliothek nicht nutzbar (sounddevice/PortAudio): "
                    f"{exc}. Nobara/Fedora: sudo dnf install portaudio, "
                    "CachyOS/Arch: sudo pacman -S portaudio"
                ) from exc
            raise WakeGateUnavailableError("Kein Eingabegeraet gefunden")
        # 1. Durchgang: erstes ECHTES Mikrofon mit Signal. Loopback-Geraete
        # (Stereomix) liefern Systemton, aber nie das gesprochene Wake-Word.
        silent = []
        for dev in candidates:
            if dev["loopback"]:
                continue
            if self._open_device(dev["index"], verify=True):
                self.device_label = dev["name"]
                log.info("Wake-Gate hoert auf '%s' (Index %d, %d Hz, %d Kanal/Kanaele)",
                         dev["name"], dev["index"], self._capture_rate,
                         self._channels)
                return
            silent.append(dev["name"])
        if silent:
            log.debug("Wake-Gate: kein Signal auf %s", ", ".join(silent[:6]))
        # 2. Durchgang: irgendein oeffenbares Geraet, damit Jarvis nicht
        # komplett ausfaellt - dann bleibt die Ursache aber sichtbar.
        for dev in candidates:
            if self._open_device(dev["index"], verify=False):
                self.device_label = dev["name"]
                self.signal_ok = False
                self._last_signal = 0.0
                log.warning(
                    "Wake-Gate: kein Mikrofon mit Signal gefunden - "
                    "hoere auf '%s' (Index %d), Pegel bleibt stumm",
                    dev["name"], dev["index"])
                return
        raise WakeGateUnavailableError(
            "Mikrofon fuer Wake-Word-Gate nicht verfuegbar (kein Geraet oeffenbar)"
        )

    def _close_stream(self) -> None:
        if self._stream is None:
            return
        stream, self._stream = self._stream, None
        try:
            stream.stop()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass

    def _rescan(self) -> bool:
        """Sucht nach einem Mikrofon mit Signal (z.B. nach dem Anstecken)."""
        self._last_rescan = time.monotonic()
        previous = self.active_device
        previous_label = self.device_label
        current_peak = self._peak
        self._close_stream()
        self._residual = np.zeros(0, dtype=np.int16)
        self.clear_queue()
        for dev in self._candidates():
            if dev["index"] == previous or dev["loopback"]:
                continue
            if not self._open_device(dev["index"], verify=True):
                continue
            # Nur wechseln, wenn das andere Geraet DEUTLICH mehr Signal
            # liefert. Sonst landet Jarvis auf einem Grundrauschen-Geraet
            # und hoert das Wake-Word nie wieder.
            if self._peak >= max(60, 3 * current_peak):
                self.device_label = dev["name"]
                log.info("Wake-Gate wechselt auf '%s' (Index %d)",
                         dev["name"], dev["index"])
                return True
            self._close_stream()
        # Nichts Besseres gefunden -> altes Geraet erneut pruefen. Wichtig:
        # mit Pruefung, damit ein inzwischen sprechendes Mikrofon wieder als
        # "Signal vorhanden" erkannt wird (sonst bleibt die Anzeige fuer immer
        # rot, obwohl Ton ankommt).
        if previous is not None and self._open_device(previous, verify=True):
            self.device_label = previous_label
            log.info("Wake-Gate: '%s' liefert wieder Signal", previous_label)
            return True
        if previous is not None and self._open_device(previous, verify=False):
            self.signal_ok = False
            self.device_label = previous_label
            return False
        self.start()
        return False

    def has_stream(self) -> bool:
        return self._stream is not None

    def pause(self) -> None:
        """Stream schliessen, damit die Aufnahme das Mikrofon exklusiv hat.

        WDM-KS-Geraete vertragen keine zwei Streams: blieb das Gate offen,
        lieferte es waehrend/nach der Aufnahme keine Frames mehr und die
        Standby-Ueberwachung hielt das Mikrofon faelschlich fuer tot.
        """
        self._paused = True
        self._close_stream()
        self._residual = np.zeros(0, dtype=np.int16)
        self.clear_queue()

    def resume(self) -> None:
        """Nach der Aufnahme wieder aufs Wake-Word hoeren (gleiches Geraet)."""
        if not self._paused:
            return
        self._paused = False
        self._last_rescan = time.monotonic()
        device = self.active_device
        if device is not None and self._open_device(device, verify=False):
            self._peak = 0
            self._last_signal = time.monotonic()
            return
        try:
            self.start()
        except Exception:
            log.warning("Wake-Gate: Mikrofon nach der Aufnahme nicht wieder "
                        "verfuegbar", exc_info=True)

    def stop(self) -> None:
        self._paused = False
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
        self._residual = np.zeros(0, dtype=np.int16)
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

    def last_wake_audio(self) -> Optional["np.ndarray"]:
        """16-kHz-Int16-Audio der ~3 s bis zum letzten Treffer (oder None)."""
        return self._last_wake_audio

    def ambient_rms(self) -> float:
        """Geschaetztes Raum-Grundrauschen (RMS) aus dem Standby."""
        try:
            values = list(self._ambient)
            if len(values) < 8:
                return 0.0
            return float(np.percentile(values, 20))
        except Exception:
            return 0.0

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
    def wait_for_trigger(self, should_continue: Callable[[], bool] = lambda: True,
                         force_event: Optional[threading.Event] = None) -> bool:
        """Blockiert im Standby bis zur Detektion (True) oder Abbruch (False).

        Verarbeitet ausschliesslich 80-ms-Frames mit dem kleinen Hotword-
        Modell - kein Whisper, kein LLM, kein Netzwerk. ``force_event``
        startet eine Aufnahme ohne Wake-Word ("Jetzt zuhoeren").
        """
        buffer = np.zeros(0, dtype=np.int16)
        self._ensure_model_loaded()
        self.clear_queue()
        self._history.clear()
        self._last_wake_audio = None
        self._last_signal = time.monotonic()
        self.last_trigger_manual = False
        while should_continue():
            if force_event is not None and force_event.is_set():
                force_event.clear()
                self.last_trigger_manual = True
                # Alte Frames (Bestaetigungston, Gespraech) nicht mitnehmen.
                self.clear_queue()
                self._history.clear()
                self._last_wake_audio = None
                self._last_trigger = time.monotonic()
                try:
                    self._model.reset()
                except Exception:
                    pass
                log.info("Manuell zuhoeren ausgeloest (ohne Wake-Word)")
                return True
            now = time.monotonic()
            if not self.signal_ok:
                # Bekannt stumm: regelmaessig neu suchen, damit ein frisch
                # angestecktes Mikrofon automatisch uebernommen wird.
                if now - self._last_rescan > 45.0:
                    self._rescan()
                    continue
            elif now - self._last_signal > 120.0:
                # Sehr zurueckhaltend: in einem ruhigen Raum spricht niemand
                # zwei Minuten lang. Frueher fuehrte schon eine stille
                # Antwortphase zum Wechsel auf ein taubes Ersatzgeraet.
                self.signal_ok = False
                log.warning(
                    "Wake-Gate: 120 s kein Signal auf '%s' - pruefe Mikrofon",
                    self.device_label or str(self.active_device))
                self._rescan()
                continue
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
                self._history.append(frame)
                try:
                    f = frame.astype(np.float32) / 32768.0
                    self._ambient.append(float(np.sqrt(np.mean(f * f))))
                except Exception:
                    pass
                score = max(scores.values()) if scores else 0.0
                now = time.monotonic()
                if score >= self.threshold and now - self._last_trigger >= REFRACTORY_SECONDS:
                    self._last_trigger = now
                    self._model.reset()
                    # Audio fuer die Zweitpruefung sichern (vor dem Leeren).
                    self._last_wake_audio = np.concatenate(list(self._history))
                    log.info("Wake-Word erkannt (Score %.2f, Schwelle %.2f)",
                             score, self.threshold)
                    self.last_trigger_manual = False
                    return True
        return False
