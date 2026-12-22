"""Lokale Sprachausgabe (TTS): Piper/Kokoro/Edge mit pyttsx3 als Rueckfall.

Unter Windows ist pyttsx3 SAPI5, unter Linux ESpeak/spd-say ueber pyttsx3.
Synthese + Wiedergabe laufen in einem eigenen Worker-Thread, damit die GUI
nie blockiert. Stoppen ist jederzeit moeglich (Windows: winsound.SND_PURGE,
Linux: Player-Prozess beenden - beides ueber ``jarvis.utils.platform_compat``).
"""
from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import List, Optional, Tuple

from PySide6.QtCore import QObject, Signal

from jarvis.utils.logger import log

# Sicherheitsnetz: Eine einzelne Synthese darf nie laenger als das hier dauern,
# sonst wuerde der Sprech-Status dauerhaft auf 'spricht' stehen bleiben.
TTS_TIMEOUT = 90.0

# Aufloesung der Lautstaerke-Huellkurve fuer die Bildschirm-Anzeige.
LEVEL_STEP_S = 0.06


class TTSEngine(QObject):
    speaking_changed = Signal(bool)
    error_occurred = Signal(str)
    info_message = Signal(str)
    # Lautstaerke der laufenden Ausgabe (0..1) fuer die Bildschirm-Anzeige.
    level_updated = Signal(float)

    def __init__(self, volume: float = 0.9, rate: int = 185, voice_id: str = "",
                 piper=None, engine: str = "piper", edge_voice: str = "",
                 kokoro=None, kokoro_voice: str = "martin", pitch: int = 0,
                 warmth: int = 0, parent=None) -> None:
        super().__init__(parent)
        self._volume = max(0.0, min(float(volume), 1.0))
        self._rate = max(60, min(int(rate), 400))
        self._voice_id = voice_id or ""
        self._pitch = max(-6, min(int(pitch), 6))
        self._warmth = max(0, min(int(warmth), 100))
        self._piper = piper
        self._engine_name = engine or "piper"
        self._edge_voice = edge_voice or "de-DE-FlorianMultilingualNeural"
        self._kokoro = kokoro
        self._kokoro_voice = kokoro_voice or "martin"
        self._queue: "queue.Queue[Optional[str]]" = queue.Queue()
        self._stop_requested = threading.Event()
        self._speaking = threading.Event()
        self._pyttsx3_available: Optional[bool] = None
        self._sapi_engine = None
        self._sapi_lock = threading.Lock()
        self._worker = threading.Thread(target=self._run, name="JarvisTTS", daemon=True)
        self._worker.start()

    def set_piper(self, piper) -> None:
        self._piper = piper

    def set_engine(self, name: str) -> None:
        self._engine_name = name or "piper"

    def set_edge_voice(self, edge_voice: str) -> None:
        self._edge_voice = edge_voice or "de-DE-FlorianMultilingualNeural"

    def set_kokoro(self, kokoro) -> None:
        self._kokoro = kokoro
        setter = getattr(kokoro, "set_voice", None)
        if callable(setter):
            try:
                setter(self._kokoro_voice)
            except Exception:
                pass

    def set_kokoro_voice(self, kokoro_voice: str) -> None:
        """Wechselt die Kokoro-Stimme (Modell bleibt geladen)."""
        voice = (kokoro_voice or "").strip()
        if not voice:
            return
        self._kokoro_voice = voice
        kokoro = getattr(self, "_kokoro", None)
        setter = getattr(kokoro, "set_voice", None)
        if callable(setter):
            try:
                setter(voice)
            except Exception:
                pass

    def set_piper_voice(self, piper_voice: str) -> None:
        """Wechselt die Piper-Stimme live (naechste Synthese laedt die Stimme neu)."""
        piper = getattr(self, "_piper", None)
        voice = (piper_voice or "").strip()
        if not voice or piper is None:
            return
        if getattr(piper, "voice_name", "") == voice:
            return
        try:
            piper.voice_name = voice
            piper._voice = None
        except Exception:
            pass

    @property
    def engine_name(self) -> str:
        return self._engine_name

    @property
    def available(self) -> bool:
        if self._pyttsx3_available is None:
            try:
                import pyttsx3  # noqa: F401
                self._pyttsx3_available = True
            except ImportError:
                self._pyttsx3_available = False
        if self._pyttsx3_available:
            return True
        # Linux: espeak-ng/espeak laeuft als eigener Prozess und braucht
        # kein pyttsx3 - die System-Stimme bleibt so auch ohne Paket nutzbar.
        if not sys.platform.startswith("win"):
            return bool(shutil.which("espeak-ng") or shutil.which("espeak"))
        return False

    def set_config(self, volume: float, rate: int, voice_id: str = "") -> None:
        self._volume = max(0.0, min(float(volume), 1.0))
        self._rate = max(60, min(int(rate), 400))
        self._voice_id = voice_id or ""

    def set_pitch(self, pitch: int) -> None:
        """Tonhoehe in Halbtoenen (-6 .. +6)."""
        self._pitch = max(-6, min(int(pitch), 6))

    def set_warmth(self, warmth: int) -> None:
        """Klangwaerme 0..100 (mehr = weicher, voller)."""
        self._warmth = max(0, min(int(warmth), 100))

    def set_rate(self, rate: int) -> None:
        """Sprechtempo in Woertern pro Minute (60 .. 400)."""
        self._rate = max(60, min(int(rate), 400))

    def set_volume(self, volume: float) -> None:
        """Lautstaerke der Ausgabe (0.0 .. 1.0)."""
        self._volume = max(0.0, min(float(volume), 1.0))

    def is_speaking(self) -> bool:
        return self._speaking.is_set()

    def speak(self, text: str) -> bool:
        """Reiht Text ein. False, wenn GAR NICHTS eingereiht wurde (z.B. nur
        Emojis/Sonderzeichen uebrig) - der Aufrufer muss dann selbst
        signalisieren, dass die Antwort fertig ist."""
        text = _clean_for_speech(text)
        if not text:
            return False
        if self._engine_name == "piper" and self._piper is not None:
            self._queue.put(text)
            return True
        if self._engine_name == "kokoro" and self._kokoro is not None:
            self._queue.put(text)
            return True
        if self._engine_name == "edge":
            # Edge braucht kein lokales Paket; schlaegt es fehl, greifen
            # Piper bzw. die System-Stimme aus _synthesize_and_play().
            self._queue.put(text)
            return True
        if not self.available:
            self.error_occurred.emit(
                "Sprachausgabe nicht verfuegbar: bitte 'pip install pyttsx3' ausfuehren."
            )
            return False
        self._queue.put(text)
        return True

    def stop(self) -> None:
        """Bricht aktuelle + geplante Ausgaben ab."""
        drained = True
        while drained:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                drained = False
        self._stop_requested.set()
        try:
            from jarvis.utils import platform_compat

            platform_compat.stop_audio()
        except Exception:
            pass

    def shutdown(self) -> None:
        self.stop()
        self._queue.put(None)

    # ------------------------------------------------------------------
    def _run(self) -> None:
        while True:
            text = self._queue.get()
            if text is None:
                if self._speaking.is_set():
                    self._speaking.clear()
                    self.speaking_changed.emit(False)
                break
            self._stop_requested.clear()
            was_speaking = self._speaking.is_set()
            self._speaking.set()
            if not was_speaking:
                self.speaking_changed.emit(True)
            result: dict = {}

            def _job() -> None:
                try:
                    self._synthesize_and_play(text)
                    result["ok"] = True
                except Exception as exc:  # noqa: BLE001
                    result["err"] = exc

            job = threading.Thread(target=_job, daemon=True, name="JarvisTTSSynth")
            job.start()
            job.join(timeout=TTS_TIMEOUT)
            # Schon weitere Saetze eingereiht (Streaming)? Dann bleibt
            # "spricht" aktiv, statt zwischen Saetzen kurz auf "Bereit"
            # zu fallen und den Antwort-Abschluss zu verwirren.
            more_queued = False
            if not job.is_alive():
                try:
                    more_queued = not self._queue.empty()
                except Exception:
                    more_queued = False
            if job.is_alive() or not more_queued:
                if self._speaking.is_set():
                    self._speaking.clear()
                    self.speaking_changed.emit(False)
            if job.is_alive():
                log.warning(
                    "TTS-Synthese hat das Zeitlimit (%ss) ueberschritten - abgebrochen",
                    TTS_TIMEOUT,
                )
                # Der Job laeuft weiter (Python-Thread kann nicht erzwungen
                # werden) und wuerde beim naechsten speak() eine zweite
                # Synthese parallel anstossen. Stop-Flag setzen: _synthesize_
                # and_play prueft es und bricht vor der Wiedergabe ab, damit
                # der verwaiste Thread wenigstens keine Audio-Ausgabe mehr
                # erzeugt und seine WAV bereinigt.
                self._stop_requested.set()
                # Der Job darf sich selbst beenden (er prueft das Flag vor der
                # Wiedergabe). Wir warten kurz - haelt den Thread nicht am
                # Leben, begrenzt aber die Ueberlappung mit dem naechsten
                # speak() auf wenige Sekunden.
                job.join(timeout=5.0)
                if job.is_alive():
                    # Flag bewusst NICHT zuruecksetzen: der verwaiste Thread
                    # laeuft noch und darf auf keinen Fall eine Audio-Ausgabe
                    # erzeugen. Naechstes speak() setzt es ohnehin neu.
                    log.warning("Verwaister TTS-Thread laeuft weiter")
                else:
                    self._stop_requested.clear()
            elif result.get("err"):
                log.error("TTS-Fehler: %s", result["err"])
                self.error_occurred.emit(
                    f"Sprachausgabe fehlgeschlagen: {result['err']}"
                )

    def _synthesize_and_play(self, text: str) -> None:
        from jarvis.utils import platform_compat

        tmp_path = os.path.join(tempfile.gettempdir(), f"jarvis_tts_{time.time_ns()}.wav")

        synthesized = False
        if self._engine_name == "kokoro" and self._kokoro is not None:
            try:
                synthesized = self._kokoro.synthesize_to_wav(
                    text, tmp_path, rate=self._rate,
                    on_progress=lambda msg: self.info_message.emit(msg),
                )
            except Exception as exc:
                log.warning("Kokoro-TTS fehlgeschlagen, Piper-Fallback: %s", exc)
                synthesized = False
        if self._engine_name == "edge":
            try:
                synthesized = self._synthesize_edge(text, tmp_path)
            except Exception as exc:
                log.warning("Edge-TTS fehlgeschlagen, Piper-Fallback: %s", exc)
                synthesized = False
        if not synthesized and self._engine_name in ("edge", "piper", "kokoro") and self._piper is not None:
            try:
                synthesized = self._piper.synthesize_to_wav(
                    text, tmp_path,
                    on_progress=lambda msg: self.info_message.emit(msg),
                )
            except Exception as exc:
                log.warning("Piper-Fallback auf SAPI: %s", exc)
                synthesized = False

        if not synthesized:
            self._synthesize_sapi(text, tmp_path)

        # Tonhoehe/Waerme erst nach der Synthese anpassen (gilt fuer alle Engines).
        self._adjust_audio(tmp_path)

        if self._stop_requested.is_set():
            _safe_remove(tmp_path)
            return
        if os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 100:
            # Huellkurve VOR der Wiedergabe berechnen - so kann der Rand
            # synchron zur tatsaechlichen Ausgabe leuchten.
            levels = _wav_levels(tmp_path)
            # Async starten, damit ein Abbruch (stop()) die Wiedergabe
            # jederzeit unterbrechen kann (Windows: SND_PURGE, Linux: kill).
            platform_compat.play_audio_file_async(tmp_path)
            duration = _wav_duration(tmp_path)
            wait_for = (duration if duration is not None else 30.0) + 0.5
            # 180 s statt 60 s: lange Antworten (bis 2000 Zeichen) wurden
            # sonst mitten im Satz abgeschnitten, weil stop_audio() nach
            # 60 s lief.
            wait_for = min(max(wait_for, 0.5), 180.0)
            started = time.monotonic()
            while not self._stop_requested.is_set():
                played = time.monotonic() - started
                if levels:
                    index = min(len(levels) - 1, int(played / LEVEL_STEP_S))
                    self.level_updated.emit(levels[index])
                if played >= wait_for:
                    break
                time.sleep(0.05)
            # Sicherstellen, dass nichts mehr spielt.
            try:
                platform_compat.stop_audio()
            except Exception:
                pass
            self.level_updated.emit(0.0)
        _safe_remove(tmp_path)

    def synthesize_to_file(self, text: str, path: str) -> bool:
        """Erzeugt eine WAV-Datei aus Text, ohne sie abzuspielen.

        Gibt True zurueck, wenn eine gueltige Audiodatei geschrieben wurde.
        Wird z.B. von der Web-Bridge genutzt, um Antworten ans Handy zu sprechen.
        """
        text = _clean_for_speech(text)
        if not text:
            return False
        if self._engine_name == "kokoro" and self._kokoro is not None:
            try:
                if self._kokoro.synthesize_to_wav(
                        text, path, rate=self._rate,
                        on_progress=lambda m: self.info_message.emit(m)):
                    return self._finish_file(path)
            except Exception as exc:
                log.warning("Kokoro-TTS (Datei) fehlgeschlagen, Piper-Fallback: %s", exc)
        if self._engine_name == "edge":
            try:
                if self._synthesize_edge(text, path):
                    return self._finish_file(path)
            except Exception as exc:
                log.warning("Edge-TTS (Datei) fehlgeschlagen, Piper-Fallback: %s", exc)
        if self._engine_name in ("edge", "piper", "kokoro") and self._piper is not None:
            try:
                ok = self._piper.synthesize_to_wav(
                    text, path, on_progress=lambda m: self.info_message.emit(m))
                if ok and os.path.isfile(path) and os.path.getsize(path) > 100:
                    return self._finish_file(path)
            except Exception as exc:
                log.warning("Piper-Synthese fehlgeschlagen: %s", exc)
        self._synthesize_sapi(text, path)
        return self._finish_file(path)

    def _adjust_audio(self, path: str) -> None:
        """Tonhoehe und Waerme der fertigen WAV anpassen (falls eingestellt)."""
        if not self._pitch and not self._warmth:
            return
        if not (os.path.isfile(path) and os.path.getsize(path) > 100):
            return
        from jarvis.tts.ffmpeg_util import process_audio

        process_audio(path, path, semitones=self._pitch, warmth=self._warmth)

    def _finish_file(self, path: str) -> bool:
        self._adjust_audio(path)
        return os.path.isfile(path) and os.path.getsize(path) > 100

    def _synthesize_edge(self, text: str, tmp_path: str) -> bool:
        from jarvis.tts.edge_tts import EdgeTTS

        edge = EdgeTTS(self._edge_voice)
        return edge.synthesize_to_wav(
            text, tmp_path, rate=self._rate,
            on_progress=lambda msg: self.info_message.emit(msg),
        )

    def _synthesize_espeak(self, text: str, tmp_path: str) -> bool:
        """System-Stimme unter Linux ueber das espeak-ng-Kommando.

        Bewusst ein eigener Prozess statt pyttsx3/ctypes: pyttsx3 laedt
        ``libespeak-ng`` IN den Jarvis-Prozess. Im PyInstaller-Build endet
        das in einem ``abort()`` aus ``_IO_file_close_it`` (Core-Dump) und
        reisst die komplette App mit - Status "offline", Web-Bridge und
        Wake-Word sterben mit. Als Unterprozess kann das nicht passieren.
        """
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        if not exe:
            return False
        rate = max(80, min(int(self._rate), 320))
        volume = max(0, min(int(round(self._volume * 100)), 200))
        try:
            subprocess.run(
                [exe, "-v", "de", "-s", str(rate), "-a", str(volume),
                 "-w", tmp_path, text],
                check=True, timeout=60, capture_output=True,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("System-Stimme (espeak-ng) fehlgeschlagen: %s", exc)
            return False
        return os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 100

    def _synthesize_sapi(self, text: str, tmp_path: str) -> None:
        if not sys.platform.startswith("win") and self._synthesize_espeak(
                text, tmp_path):
            return
        try:
            import pyttsx3
        except ImportError as exc:
            raise RuntimeError(
                "Keine Sprachausgabe verfuegbar - weder Piper/Edge noch "
                "espeak-ng oder pyttsx3."
            ) from exc

        with self._sapi_lock:
            if self._sapi_engine is None:
                self._sapi_engine = pyttsx3.init()
                self._sapi_engine.setProperty("volume", self._volume)
                self._sapi_engine.setProperty("rate", self._rate)
                if self._voice_id:
                    for voice in self._sapi_engine.getProperty("voices"):
                        if getattr(voice, "id", "") == self._voice_id:
                            self._sapi_engine.setProperty("voice", voice.id)
                            break
            engine = self._sapi_engine
            try:
                engine.save_to_file(text, tmp_path)
                engine.runAndWait()
            finally:
                try:
                    engine.stop()
                except Exception:
                    pass

    def list_voices(self) -> List[Tuple[str, str]]:
        if not self.available:
            return []
        try:
            import pyttsx3
            engine = pyttsx3.init()
            voices = [(str(v.id), str(v.name)) for v in engine.getProperty("voices")]
            try:
                engine.stop()
            except Exception:
                pass
            del engine
            return voices
        except Exception as exc:
            log.warning("Stimmen konnten nicht geladen werden: %s", exc)
            return []


def _clean_for_speech(text: str) -> str:
    # Denkprozesse (Reasoning/CoT) duerfen NIE vorgelesen werden - auch
    # dann nicht, wenn ein Modell sie unerwartet im normalen Text ausgibt.
    text = _strip_reasoning(text)
    text = re.sub(r"```.*?```", " Codeblock ", text or "", flags=re.DOTALL)
    text = re.sub(r"[#*_`>\[\]()~|]", " ", text)
    text = re.sub(r"https?://\S+", " Link ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:2000]


def _strip_reasoning(text: str) -> str:
    """Entfernt Thinking-Tags (CoT) aus Text, der vorgelesen werden soll."""
    from jarvis.ai.thought_parser import clean_final

    return clean_final(text)


def _safe_remove(path: str) -> None:
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass


def _wav_duration(path: str) -> Optional[float]:
    """Schätzt die Wiedergabedauer (s) aus dem WAV-Header (RIFF-Chunks korrekt)."""
    try:
        import struct
        with open(path, "rb") as fh:
            root = fh.read(12)
        if root[0:4] != b"RIFF" or root[8:12] != b"WAVE":
            return None
        channels, sample_rate, bits, data_size = 1, 22050, 16, 0
        with open(path, "rb") as fh:
            fh.seek(12)
            while True:
                chunk = fh.read(8)
                if len(chunk) < 8:
                    break
                cid = chunk[0:4]
                csz = struct.unpack("<I", chunk[4:8])[0]
                if cid == b"fmt ":
                    fmt = fh.read(min(csz, 24))
                    if len(fmt) >= 16:
                        channels = struct.unpack("<H", fmt[2:4])[0] or 1
                        sample_rate = struct.unpack("<I", fmt[4:8])[0] or 1
                        bits = struct.unpack("<H", fmt[14:16])[0] or 16
                    fh.seek(csz - len(fmt), 1)
                elif cid == b"data":
                    data_size = csz
                    break
                else:
                    fh.seek(csz + (csz & 1), 1)
        if not data_size:
            return None
        return data_size / (sample_rate * channels * (bits / 8))
    except Exception:
        return None


def _wav_levels(path: str, step_s: float = LEVEL_STEP_S) -> List[float]:
    """Lautstaerke-Huellkurve einer WAV-Datei (0..1 pro Schritt).

    Wird fuer den Lichtrand am Bildschirmrand genutzt, damit dieser synchron
    zur Sprachausgabe pulsiert. 16-Bit-PCM wird vorausgesetzt (Piper/Edge/SAPI
    liefern das); bei anderen Formaten bleibt die Anzeige einfach aus.
    """
    try:
        import wave

        import numpy as np

        with wave.open(path, "rb") as fh:
            channels = fh.getnchannels()
            width = fh.getsampwidth()
            rate = fh.getframerate()
            frames = fh.getnframes()
            raw = fh.readframes(frames)
        if width != 2 or rate <= 0 or not raw:
            return []
        data = np.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0
        if channels > 1:
            data = data.reshape(-1, channels).mean(axis=1)
        step = max(1, int(rate * step_s))
        count = data.size // step
        if count <= 0:
            return []
        blocks = data[: count * step].reshape(count, step)
        levels = np.sqrt(np.mean(blocks * blocks, axis=1))
        # Sprache liegt typisch bei 0,05-0,20 RMS -> auf 0..1 spreizen.
        return [float(min(1.0, float(level) * 5.0)) for level in levels]
    except Exception:
        return []
