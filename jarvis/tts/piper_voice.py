"""Neurale lokale Stimme ueber Piper (de_DE Thorsten) mit Auto-Download."""
from __future__ import annotations

import os
import threading
import wave
from typing import Callable, Optional

import requests

from jarvis.utils.logger import log

HF_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/v1.0.0"

# Verfuegbare deutsche Piper-Stimmen (Label, Voice-Name).
PIPER_VOICES = [
    ("de_DE-eva_kittel-x_low", "Eva Kittel \u2013 weiblich, schnell"),
    ("de_DE-thorsten-medium", "Thorsten \u2013 m\u00e4nnlich, Standard"),
    ("de_DE-thorsten-high", "Thorsten HD \u2013 m\u00e4nnlich, beste Qualit\u00e4t"),
    ("de_DE-ramona-low", "Ramona \u2013 weiblich"),
    ("de_DE-karlsson-low", "Karlsson \u2013 m\u00e4nnlich, klassisch"),
    ("de_DE-pavoque-low", "Pavoque \u2013 m\u00e4nnlich, tief"),
    ("de_DE-thorsten_emotional-medium", "Thorsten Emotional \u2013 m\u00e4nnlich, ausdrucksstark"),
]


def _voice_url_path(voice_name: str) -> str:
    """'de_DE-thorsten-medium' -> 'de/de_DE/thorsten/medium'."""
    try:
        lang_code, speaker, quality = voice_name.rsplit("-", 2)
        return f"{lang_code.split('_')[0]}/{lang_code}/{speaker}/{quality}"
    except ValueError:
        return f"de/de_DE/thorsten/medium"


def _load_voice_class():
    """Importiert ``PiperVoice`` aus dem piper-Paket.

    Das Paket heisst seit 1.9 ``piper_tts``; ``piper`` ist nur ein Alias, der
    ``import piper_tts`` macht und danach ``piper_tts.__all__`` liest. Liegt
    unter diesem Namen bereits ein anderes Modul im Speicher - unser eigenes
    ``jarvis/tts/piper_tts.py`` heisst genauso -, fehlt ``__all__`` und der
    Import scheitert mit "module 'piper_tts' has no attribute '__all__'".
    Dann wird der belegte Name verworfen und das echte Paket geladen.
    """
    import sys as _sys

    try:
        from piper import PiperVoice
        return PiperVoice
    except Exception:
        stale = _sys.modules.get("piper_tts")
        path = str(getattr(stale, "__file__", "") or "").replace("\\", "/")
        if stale is not None and "site-packages" not in path:
            _sys.modules.pop("piper_tts", None)
            _sys.modules.pop("piper", None)
            for name in [
                key for key in list(_sys.modules)
                if key.startswith("piper.") or key.startswith("piper_tts.")
            ]:
                _sys.modules.pop(name, None)
        from piper_tts import PiperVoice
        return PiperVoice


class PiperTTS:
    def __init__(self, model_dir: str, voice_name: str = "de_DE-thorsten-medium",
                 allow_downloads: bool = False) -> None:
        self.model_dir = model_dir
        self.voice_name = voice_name or "de_DE-thorsten-medium"
        self.allow_downloads = bool(allow_downloads)
        os.makedirs(self.model_dir, exist_ok=True)
        self._voice = None
        self._lock = threading.Lock()

    @property
    def model_path(self) -> str:
        return os.path.join(self.model_dir, f"{self.voice_name}.onnx")

    @property
    def config_path(self) -> str:
        return self.model_path + ".json"

    def files_present(self) -> bool:
        return (
            os.path.isfile(self.model_path)
            and os.path.getsize(self.model_path) > 100_000
            and os.path.isfile(self.config_path)
        )

    def ensure_model(self, on_progress: Optional[Callable[[str], None]] = None) -> bool:
        def notify(message: str) -> None:
            log.info(message)
            if on_progress:
                on_progress(message)

        if self.files_present():
            return True
        if not self.allow_downloads:
            notify(
                f"Stimme '{self.voice_name}' ist nicht installiert und automatische "
                "Downloads sind deaktiviert - es wird die System-Stimme verwendet."
            )
            return False
        notify(f"Lade neuronale Stimme '{self.voice_name}' herunter (~einmalig) ...")
        try:
            url_path = _voice_url_path(self.voice_name)
            for suffix in [".onnx", ".onnx.json"]:
                url = f"{HF_BASE}/{url_path}/{self.voice_name}{suffix}"
                target = os.path.join(self.model_dir, f"{self.voice_name}{suffix}")
                tmp = f"{target}.{os.getpid()}.{threading.get_ident()}.part"
                try:
                    with requests.get(url, stream=True, timeout=120) as response:
                        response.raise_for_status()
                        with open(tmp, "wb") as fh:
                            for chunk in response.iter_content(chunk_size=1 << 20):
                                fh.write(chunk)
                    os.replace(tmp, target)
                finally:
                    try:
                        if os.path.isfile(tmp):
                            os.remove(tmp)
                    except OSError:
                        pass
        except Exception as exc:
            log.exception("Piper-Modell-Download fehlgeschlagen")
            notify(f"Stimmen-Download fehlgeschlagen: {exc}")
            return False
        notify("Neuronale Stimme ist bereit.")
        return True

    def is_loaded(self) -> bool:
        return self._voice is not None

    def ensure_loaded(self, on_progress: Optional[Callable[[str], None]] = None) -> bool:
        def notify(message: str) -> None:
            log.info(message)
            if on_progress:
                on_progress(message)

        with self._lock:
            if self._voice is not None:
                return True
            if not self.ensure_model(notify):
                return False
            try:
                PiperVoice = _load_voice_class()

                notify("Starte neuronale Stimme ...")
                self._voice = PiperVoice.load(
                    self.model_path, config_path=self.config_path
                )
                return True
            except Exception as exc:
                log.exception("Piper konnte nicht geladen werden")
                if on_progress:
                    on_progress(f"Piper nicht verfuegbar: {exc}")
                self._voice = None
                return False

    def synthesize_to_wav(self, text: str, out_path: str,
                          on_progress: Optional[Callable[[str], None]] = None) -> bool:
        """Erzeugt eine WAV-Datei mit natuerlicher Stimme."""
        if not self.ensure_loaded(on_progress):
            return False
        part_path = out_path + ".part"
        try:
            with self._lock:
                with wave.open(part_path, "wb") as wav_file:
                    self._voice.synthesize_wav(text, wav_file)
                os.replace(part_path, out_path)
            return os.path.isfile(out_path) and os.path.getsize(out_path) > 100
        except Exception as exc:
            log.exception("Piper-Synthese fehlgeschlagen")
            try:
                if os.path.isfile(part_path):
                    os.remove(part_path)
            except OSError:
                pass
            if on_progress:
                on_progress(f"Sprachsynthese fehlgeschlagen: {exc}")
            return False
