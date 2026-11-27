"""Deutsche Kokoro-Stimme ueber kokoro-onnx (offline) mit Auto-Download.

Kokoro-82M selbst hat (Stand 2026) keine offizielle deutsche Stimme. Genutzt
wird deshalb das Community-Modell kikiri-german-martin als ONNX-Export
(Apache-2.0): natuerliche deutsche Sprache, laeuft auf der CPU, kein Internet
noetig. Die Phonemisierung uebernimmt espeak-ng (deutsch), das kokoro-onnx
bereits mitbringt.

Ist das Modell nicht vorhanden und sind Downloads gesperrt, gibt
synthesize_to_wav() False zurueck - die TTS-Engine faellt dann auf Piper bzw.
Windows SAPI zurueck.
"""
from __future__ import annotations

import os
import threading
import wave
from typing import Callable, List, Optional, Tuple

import numpy as np
import requests

from jarvis.utils.logger import log

HF_BASE = (
    "https://huggingface.co/Godelaune/Kokoro-82M-ONNX-German-Martin/resolve/main"
)
MODEL_FILE = "kokoro-martin.onnx"
VOICES_FILE = "voices-martin.npz"
MODEL_MIN_BYTES = 100_000_000  # Abbruch/HTML-Fehlerseite erkennen
SAMPLE_RATE = 24000

# Verfuegbare Stimmen (Voice-Name, Beschreibung). Aktuell gibt es genau eine
# deutsche Kokoro-Stimme; die Liste ist bewusst erweiterbar gehalten.
KOKORO_VOICES = [
    ("martin", "Martin \u2013 m\u00e4nnlich, nat\u00fcrlich (Deutsch)"),
]

DEFAULT_VOICE = "martin"
# Kokoro erwartet einen Geschwindigkeitsfaktor (0.5-2.0). Der TTS-Regler
# arbeitet in Woertern/Minute; 165 W/min entsprechen hier Faktor 1.0 - so
# liegt der Standard (185) bei ~1.12, dem empfohlenen Wert des Modells.
_RATE_AT_SPEED_ONE = 165.0


def available() -> bool:
    """Prueft, ob das kokoro-onnx-Paket installiert ist."""
    try:
        import kokoro_onnx  # noqa: F401

        return True
    except ImportError:
        return False


class KokoroTTS:
    def __init__(self, model_dir: str, voice_name: str = DEFAULT_VOICE,
                 allow_downloads: bool = False) -> None:
        self.model_dir = model_dir
        self.voice_name = voice_name or DEFAULT_VOICE
        self.allow_downloads = bool(allow_downloads)
        os.makedirs(self.model_dir, exist_ok=True)
        self._tts = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    @property
    def model_path(self) -> str:
        return os.path.join(self.model_dir, MODEL_FILE)

    @property
    def voices_path(self) -> str:
        return os.path.join(self.model_dir, VOICES_FILE)

    def files_present(self) -> bool:
        return (
            os.path.isfile(self.model_path)
            and os.path.getsize(self.model_path) > MODEL_MIN_BYTES
            and os.path.isfile(self.voices_path)
            and os.path.getsize(self.voices_path) > 1000
        )

    def is_loaded(self) -> bool:
        return self._tts is not None

    def ensure_model(self, on_progress: Optional[Callable[[str], None]] = None) -> bool:
        def notify(message: str) -> None:
            log.info(message)
            if on_progress:
                on_progress(message)

        if self.files_present():
            return True
        if not self.allow_downloads:
            notify(
                "Kokoro-Stimme ist nicht installiert und automatische Downloads "
                "sind deaktiviert - es wird die Piper-Stimme verwendet."
            )
            return False
        notify("Lade Kokoro-Stimme 'Martin' herunter (~326 MB, einmalig) ...")
        try:
            for name in (MODEL_FILE, VOICES_FILE):
                target = os.path.join(self.model_dir, name)
                tmp = f"{target}.{os.getpid()}.{threading.get_ident()}.part"
                try:
                    with requests.get(
                        f"{HF_BASE}/{name}", stream=True, timeout=(15, 120)
                    ) as response:
                        response.raise_for_status()
                        total = int(response.headers.get("Content-Length") or 0)
                        done = 0
                        next_report = 0.0
                        with open(tmp, "wb") as fh:
                            for chunk in response.iter_content(chunk_size=1 << 20):
                                if not chunk:
                                    continue
                                fh.write(chunk)
                                done += len(chunk)
                                if total:
                                    pct = done * 100.0 / total
                                    if pct >= next_report:
                                        notify(f"Kokoro-Modell: {pct:.0f} %")
                                        next_report = pct + 10.0
                    os.replace(tmp, target)
                finally:
                    try:
                        if os.path.isfile(tmp):
                            os.remove(tmp)
                    except OSError:
                        pass
        except Exception as exc:
            log.exception("Kokoro-Modell-Download fehlgeschlagen")
            notify(f"Kokoro-Download fehlgeschlagen: {exc}")
            return False
        if not self.files_present():
            notify("Kokoro-Download unvollstaendig - Datei ist zu klein.")
            return False
        notify("Kokoro-Stimme ist bereit.")
        return True

    def ensure_loaded(self, on_progress: Optional[Callable[[str], None]] = None) -> bool:
        def notify(message: str) -> None:
            log.info(message)
            if on_progress:
                on_progress(message)

        with self._lock:
            if self._tts is not None:
                return True
            if not available():
                notify("Paket 'kokoro-onnx' fehlt - Kokoro bleibt deaktiviert.")
                return False
            if not self.ensure_model(notify):
                return False
            try:
                from kokoro_onnx import Kokoro

                notify("Starte Kokoro-Stimme ...")
                tts = Kokoro(self.model_path, self.voices_path)
                voices = list(getattr(tts, "voices", {}) or {})
                if voices and self.voice_name not in voices:
                    log.warning(
                        "Kokoro-Stimme '%s' unbekannt, nutze '%s'",
                        self.voice_name, voices[0],
                    )
                    self.voice_name = voices[0]
                self._tts = tts
                return True
            except Exception as exc:
                log.exception("Kokoro konnte nicht geladen werden")
                notify(f"Kokoro nicht verfuegbar: {exc}")
                self._tts = None
                return False

    def list_voices(self) -> List[Tuple[str, str]]:
        return list(KOKORO_VOICES)

    def set_voice(self, voice_name: str) -> None:
        """Wechselt die Stimme (das Modell muss dafuer nicht neu geladen werden)."""
        voice = (voice_name or "").strip()
        if voice and voice != self.voice_name:
            self.voice_name = voice

    def synthesize_to_wav(
        self,
        text: str,
        out_path: str,
        rate: int = 185,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> bool:
        """Erzeugt eine WAV-Datei (24 kHz, mono, 16 Bit). True bei Erfolg."""
        if not text:
            return False
        if not self.ensure_loaded(on_progress):
            return False

        speed = max(0.5, min(2.0, float(rate) / _RATE_AT_SPEED_ONE))
        part_path = out_path + ".part"
        try:
            # espeak-ng haelt globalen Zustand; eine Synthese zur Zeit.
            with self._lock:
                samples, sample_rate = self._tts.create(
                    text=text,
                    voice=self.voice_name,
                    speed=speed,
                    lang="de",
                )
            pcm = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
            pcm = (pcm * 32767.0).astype(np.int16)
            with wave.open(part_path, "wb") as wav_file:
                wav_file.setnchannels(1)
                wav_file.setsampwidth(2)
                wav_file.setframerate(int(sample_rate or SAMPLE_RATE))
                wav_file.writeframes(pcm.tobytes())
            os.replace(part_path, out_path)
            return os.path.isfile(out_path) and os.path.getsize(out_path) > 100
        except Exception as exc:
            log.exception("Kokoro-Synthese fehlgeschlagen")
            try:
                if os.path.isfile(part_path):
                    os.remove(part_path)
            except OSError:
                pass
            if on_progress:
                on_progress(f"Kokoro-Synthese fehlgeschlagen: {exc}")
            return False


def synth_test(voice: str = DEFAULT_VOICE) -> str:
    """Kurzer Funktionstest fuer Debug/Setup-Meldungen."""
    import tempfile

    out = os.path.join(tempfile.gettempdir(), "jarvis_kokoro_test.wav")
    try:
        from jarvis.config.settings import kokoro_dir

        ok = KokoroTTS(kokoro_dir(), voice).synthesize_to_wav(
            "Hallo, ich bin Jarvis.", out
        )
        if ok:
            size = os.path.getsize(out)
            return f"Kokoro ok ({voice}, {size} Bytes)"
        return f"Kokoro nicht verfuegbar ({voice})"
    finally:
        try:
            os.remove(out)
        except OSError:
            pass
