"""Speech-to-Text mit faster-whisper (lokal, kostenlos)."""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable, Optional

import numpy as np

from jarvis.utils.logger import log
from jarvis.voice.recorder import SAMPLE_RATE


def _relax_av_open() -> None:
    """Gleicht den PyAV-19-Bruch in faster-whisper aus.

    PyAV 19 hat ``metadata_errors``/``metadata_encoding`` aus ``av.open()``
    entfernt; faster-whisper 1.2.1 sendet ``metadata_errors="ignore"`` aber
    weiterhin, wodurch jede Transkription mit ``TypeError: open() got an
    unexpected keyword argument 'metadata_errors'`` abbricht. faster-whisper
    holt ``av.open`` bei jedem Aufruf frisch aus dem Modul, deshalb reicht ein
    Wrapper hier. Bei aelteren PyAV-Versionen bleibt alles unveraendert (dort
    bedeutet der Parameter noch etwas).
    """
    try:
        import av
    except Exception:  # noqa: BLE001 - ohne PyAV gibt es nichts auszugleichen
        return
    original = getattr(av, "open", None)
    if original is None or getattr(original, "_jarvis_compat", False):
        return
    try:
        major = int(str(getattr(av, "__version__", "0")).split(".")[0])
    except (TypeError, ValueError):
        major = 0
    if major < 19:
        return

    def open_compat(*args, **kwargs):
        # PyAV 19 liest Metadaten immer verlustfrei (surrogateescape) - die
        # alten Schalter existieren nicht mehr und muessen weg.
        kwargs.pop("metadata_errors", None)
        kwargs.pop("metadata_encoding", None)
        return original(*args, **kwargs)

    open_compat._jarvis_compat = True  # type: ignore[attr-defined]
    av.open = open_compat


_relax_av_open()


# DLL-Verzeichnisse der per pip installierten CUDA-Pakete. Die Handles muessen
# am Leben bleiben, sonst entfernt Windows das Verzeichnis sofort wieder.
_cuda_dll_dirs: list = []


def _register_cuda_dlls() -> bool:
    """Macht cuBLAS/cuDNN aus ``nvidia-*-cu12`` fuer ctranslate2 auffindbar.

    Ohne das findet ctranslate2 die DLLs nur, wenn der Nutzer sie manuell in den
    PATH gelegt hat - sonst faellt Whisper auf die CPU zurueck (auf einem
    Ryzen 5 2600 rund 5-7 s pro Befehl statt wenigen Millisekunden auf der GPU).
    Rueckgabe: True, wenn mindestens ein DLL-Ordner registriert wurde.
    """
    global _cuda_dll_dirs
    if _cuda_dll_dirs:
        return True
    candidates: list = []
    try:
        import nvidia  # von nvidia-cublas-cu12 / nvidia-cudnn-cu12
        # Das nvidia-Paket ist ein Namespace-Paket: __file__ ist None, der Pfad
        # steht nur in __path__.
        candidates = list(getattr(nvidia, "__path__", []) or [])
        file_attr = getattr(nvidia, "__file__", None)
        if file_attr:
            candidates.append(os.path.dirname(file_attr))
    except Exception:
        pass
    # In der EXE liegen die DLLs unter _internal/nvidia (siehe Jarvis.spec).
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        if meipass:
            candidates.insert(0, os.path.join(meipass, "nvidia"))
    base = next((p for p in candidates if p and os.path.isdir(p)), "")
    if not base:
        return False
    bin_dirs = []
    for package in ("cublas", "cudnn", "cuda_nvrtc"):
        bin_dir = os.path.join(base, package, "bin")
        if os.path.isdir(bin_dir):
            bin_dirs.append(bin_dir)
    if not bin_dirs:
        return False
    for bin_dir in bin_dirs:
        os.environ["PATH"] = bin_dir + os.pathsep + os.environ.get("PATH", "")
        add_dir = getattr(os, "add_dll_directory", None)
        if callable(add_dir):
            try:
                _cuda_dll_dirs.append(add_dir(bin_dir))
            except OSError:
                pass
    # ctranslate2 laedt die DLLs per LoadLibrary und braucht sie in der
    # richtigen Reihenfolge (cublas -> cublasLt -> cuDNN). Vorladen ist
    # zuverlaessiger als sich auf den Suchpfad zu verlassen.
    if os.name == "nt":
        try:
            import ctypes
            order = [
                ("cublas", "cublas64_12.dll"),
                ("cublas", "cublasLt64_12.dll"),
                ("cudnn", "cudnn_ops64_9.dll"),
                ("cudnn", "cudnn_graph64_9.dll"),
                ("cudnn", "cudnn_heuristic64_9.dll"),
                ("cudnn", "cudnn_engines_precompiled64_9.dll"),
                ("cudnn", "cudnn_engines_runtime_compiled64_9.dll"),
                ("cudnn", "cudnn_adv64_9.dll"),
                ("cudnn", "cudnn_cnn64_9.dll"),
                ("cudnn", "cudnn_ext64_9.dll"),
                ("cudnn", "cudnn64_9.dll"),
            ]
            for package, dll in order:
                path = os.path.join(base, package, "bin", dll)
                if os.path.isfile(path):
                    try:
                        ctypes.WinDLL(path)
                    except OSError as exc:
                        log.warning("CUDA-DLL %s nicht ladbar: %s", dll, exc)
        except Exception:
            log.exception("CUDA-DLLs konnten nicht vorgeladen werden")
    log.info("CUDA-Bibliotheken registriert: %s", base)
    return True


# Ungefaehre Downloadgroessen (Byte) fuer die Fortschrittsanzeige. Nur eine
# Schaetzung - die echte Groesse steht im HF-Repo; sie dient allein dazu, dem
# Nutzer beim ersten Start zu zeigen, dass der Download laeuft.
WHISPER_MODEL_BYTES = {
    "tiny": 75_000_000,
    "base": 145_000_000,
    "small": 484_000_000,
    "medium": 1_530_000_000,
    "large-v3": 3_100_000_000,
}

_WHISPER_REPO = "Systran/faster-whisper-{size}"

# Fehlgeschlagene Downloads kurz merken: sonst versucht JEDE Sprachaufnahme
# erneut 1,5 GB zu laden und der Assistent wirkt bei Offline-Betrieb haengend.
_DOWNLOAD_RETRY_SECONDS = 300.0
_download_failures: dict = {}


def whisper_cache_root(model_size: str) -> str:
    """Ordner des Modells im HuggingFace-Cache (unabhaengig von der Version)."""
    try:
        # Respektiert HF_HOME/HF_HUB_CACHE, genau wie faster-whisper selbst.
        from huggingface_hub.constants import HF_HUB_CACHE

        base = HF_HUB_CACHE
    except Exception:
        base = os.path.join(os.path.expanduser("~"), ".cache",
                            "huggingface", "hub")
    return os.path.join(base, f"models--Systran--faster-whisper-{model_size}")


def has_cached_whisper_model(model_size: str) -> bool:
    """Prueft, ob das Whisper-Modell bereits im lokalen HF-Cache liegt."""
    pattern = os.path.join(
        whisper_cache_root(model_size), "snapshots", "*", "model.bin",
    )
    return any(os.path.isfile(p) and os.path.getsize(p) > 1_000_000 for p in glob.glob(pattern))


def _folder_bytes(path: str) -> int:
    """Summiert die Dateigroessen unter ``path`` (fehlende Dateien ignorieren)."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def download_whisper_model(
    model_size: str,
    on_progress: Optional[Callable[[str], None]] = None,
) -> None:
    """Laedt ein faster-whisper-Modell vollstaendig in den HF-Cache.

    ``faster_whisper.WhisperModel('medium')`` wuerde den Download zwar auch
    selbst anstossen, aber ohne jede Rueckmeldung: Der erste Start wirkt dann
    minutenlang haengend. Diese Funktion laedt vorab ueber ``huggingface_hub``,
    meldet Groesse/Fortschritt und laesst sich gefahrlos wiederholen - bereits
    vorhandene Dateien werden nicht erneut geladen.

    ``on_progress`` bekommt kurze, menschenlesbare Statuszeilen (deutsch).
    """
    size = (model_size or "").strip()
    if not size:
        raise TranscriberError("Kein Whisper-Modell angegeben.")
    if has_cached_whisper_model(size):
        return
    failed = _download_failures.get(size)
    if failed and time.monotonic() - failed[0] < _DOWNLOAD_RETRY_SECONDS:
        raise TranscriberError(failed[1])
    try:
        from huggingface_hub import snapshot_download
    except ImportError as exc:
        raise TranscriberError(
            "huggingface_hub fehlt - automatischer Modell-Download nicht "
            "moeglich (pip install huggingface_hub)."
        ) from exc

    expected = WHISPER_MODEL_BYTES.get(size, 0)
    target = whisper_cache_root(size)
    notify = on_progress or (lambda _msg: None)

    def _gb(value: int) -> str:
        return f"{value / 1_000_000_000:.2f}".replace(".", ",")

    def _worker(box: dict) -> None:
        try:
            snapshot_download(
                repo_id=_WHISPER_REPO.format(size=size),
                allow_patterns=["*.bin", "*.json", "*.txt"],
                max_workers=2,
            )
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    box: dict = {}
    worker = threading.Thread(
        target=_worker, args=(box,), daemon=True,
        name=f"jarvis-whisper-download-{size}",
    )

    def emit(message: str) -> None:
        log.info("%s", message)
        notify(message)

    worker.start()
    emit(
        f"Whisper '{size}' wird einmalig heruntergeladen"
        + (f" (~{_gb(expected)} GB)" if expected else "")
        + " ..."
    )
    last_report = 0.0
    last_percent = -10
    while worker.is_alive():
        worker.join(0.5)
        now = time.monotonic()
        if now - last_report < 2.0:
            continue
        last_report = now
        done = _folder_bytes(target)
        if expected and done:
            percent = min(99, int(done * 100 / expected))
            if percent - last_percent >= 5:
                last_percent = percent
                emit(
                    f"Whisper '{size}': {_gb(done)} von ~{_gb(expected)} GB "
                    f"({percent} %)"
                )
        elif done:
            emit(f"Whisper '{size}': {_gb(done)} GB geladen ...")
    worker.join()
    if "error" in box:
        message = (
            f"Whisper-Modell '{size}' konnte nicht heruntergeladen werden: "
            f"{box['error']}"
        )
        _download_failures[size] = (time.monotonic(), message)
        raise TranscriberError(message) from box["error"]
    if not has_cached_whisper_model(size):
        message = (
            f"Whisper-Modell '{size}' ist nach dem Download unvollstaendig. "
            "Bitte Internetverbindung pruefen und erneut starten."
        )
        _download_failures[size] = (time.monotonic(), message)
        raise TranscriberError(message)
    _download_failures.pop(size, None)
    log.info("Whisper-Modell '%s' heruntergeladen (%s GB).", size,
             _gb(_folder_bytes(target)))
    emit(f"Whisper '{size}' ist heruntergeladen.")

# Bias fuer typische Jarvis-Befehle: deutlich weniger Wortfehler bei kurzen Saetzen.
COMMAND_PROMPT = (
    "Öffne Chrome. Öffne die Einstellungen. Schließe das Programm. "
    "Spiele Musik auf Spotify ab. Spiele das neueste Video ab. "
    "Mach einen Screenshot. Was steht auf dem Bildschirm? Lauter. Leiser. "
    "Vollbild. Hey Jarvis. Führe das Preset schlafen aus."
)


def _build_initial_prompt(lang: Optional[str]) -> str:
    """Hilft Whisper, Jarvis-Befehle und Preset-Namen korrekt zu erkennen.

    Whisper transkribiert kurze Sprachbefehle deutlich besser, wenn der
    erwartete Wortschatz als 'initial_prompt' mitgegeben wird. Besonders
    Fremdwoerter wie 'Preset' verhunzt Whisper sonst zu 'qset' o.ae.
    """
    prompt = COMMAND_PROMPT
    if not lang or lang.lower() in ("auto", "en", "english"):
        return ""
    try:
        from jarvis.tools import presets as preset_store
        namen = preset_store.preset_names()
    except Exception:
        namen = []
    if namen:
        prompt += "\nÜberschrift. " + ". ".join(
            f"Preset {name} ausführen" for name in namen
        ) + "."
    return prompt

# Bekannte Whisper-Halluzinationen bei Stille/Rauschen.
_HALLUCINATION_RE = re.compile(
    r"^(danke f(?:ü|ue)rs? zuschauen|untertitel\w*(?:\s+.*)?|"
    r"abonnier\w*(?:\s+den\s+kanal)?|tsch(?:ü|ue)ss|bis zum n(?:ä|ae)chsten mal|"
    r"\.?\s*mehr(?:e)?\s+videos?|hallo\b\.?\s*welt)\b[!.]?$",
    re.IGNORECASE,
)


class TranscriberError(Exception):
    pass


def _dedupe_sentences(text: str) -> str:
    """Entfernt unmittelbar wiederholte Saetze ('X. X.' -> 'X.')."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text) if p.strip()]
    out = []
    for part in parts:
        if out and out[-1].lower().rstrip(".!? ") == part.lower().rstrip(".!? "):
            continue
        out.append(part)
    return " ".join(out)


class Transcriber:
    # Ist die CUDA-Runtime einmal als kaputt erkannt worden, sparen wir uns
    # fuer den Rest des Prozesses jeden weiteren (teuren) GPU-Versuch.
    _cuda_broken = False

    def __init__(self, model_size: str = "small", device: str = "cpu", compute_type: str = "int8",
                 allow_downloads: bool = False, cpu_threads: int = 0,
                 cloud_api_key: str = "", stt_engine: str = "auto",
                 cloud_model: str = "", cloud_base_url: str = "") -> None:
        self.model_size = model_size or "small"
        self.device = device or "cpu"
        self.compute_type = compute_type or "int8"
        self.allow_downloads = bool(allow_downloads)
        self.cpu_threads = max(1, cpu_threads) if cpu_threads else min(8, os.cpu_count() or 4)
        # Spracherkennung laeuft bevorzugt ueber Gemini: das lokale Whisper
        # 'small' versteht bei laengerer Rede/Gesang nur noch Bruchstuecke.
        # Ohne Key oder bei Fehlern (Netz, Kontingent) faellt sie auf Whisper
        # zurueck, damit Jarvis immer hoert.
        self.cloud_api_key = (cloud_api_key or "").strip()
        self.cloud_base_url = (cloud_base_url or "").strip()
        self.cloud_model = (cloud_model or "gemini-3.5-flash-lite").strip()
        self.stt_engine = (stt_engine or "auto").strip().lower()
        self._model = None
        self._loaded_size = ""
        # RLock: transcribe() haelt den Lock waehrend der Inferenz, damit
        # unload() nicht mitten in einer laufenden Erkennung das Modell
        # freigibt. ensure_loaded() kann so aus transcribe() reentrant
        # aufgerufen werden (z.B. beim CUDA->CPU-Fallback).
        self._lock = threading.RLock()

    def _cloud_enabled(self) -> bool:
        """True, wenn die Erkennung ueber Gemini laufen soll."""
        if self.stt_engine in ("local", "whisper", "off") or not self.cloud_api_key:
            return False
        if self.stt_engine == "gemini":
            return True
        # 'auto': nur wenn der konfigurierte Endpunkt wirklich Gemini ist.
        from jarvis.voice.cloud_stt import gemini_root
        return bool(gemini_root(self.cloud_base_url))

    def _cloud_text(self, wav_bytes: bytes, language: str) -> str:
        from jarvis.voice.cloud_stt import transcribe_wav

        return transcribe_wav(
            wav_bytes, self.cloud_api_key, model=self.cloud_model,
            language=language,
        )

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._model is not None

    def unload(self) -> bool:
        """Gibt das geladene Whisper-Modell frei (RAM/VRAM).

        Blockiert, falls gerade transkribiert wird (RLock). Liefert True,
        wenn ein Modell entladen wurde. Beim naechsten Aufruf von
        ensure_loaded()/transcribe() wird es automatisch neu geladen.
        """
        with self._lock:
            if self._model is None:
                return False
            self._model = None
            self._loaded_size = ""
        # Aufraeumen ausserhalb des Locks: GC und CUDA-Cache koennen dauern.
        import gc
        gc.collect()
        try:
            import ctranslate2
            # ctranslate2 haelt ggf. CUDA-Kontexte; ein expliziter Cache-Flush
            # ist nicht Teil der oeffentlichen API, aber das Entfernen der
            # Python-Referenzen (oben) ist der entscheidende Schritt.
        except Exception:
            pass
        try:
            import torch
            cuda = getattr(torch, "cuda", None)
            if cuda is not None and cuda.is_available():
                cuda.empty_cache()
        except Exception:
            pass
        log.info("Whisper-Modell entladen (Speicher freigegeben)")
        return True

    def ensure_loaded(self, on_progress: Optional[Callable[[str], None]] = None) -> None:
        def notify(message: str) -> None:
            if on_progress:
                on_progress(message)

        if self._model is not None and self._loaded_size == self.model_size:
            return
        with self._lock:
            if self._model is not None and self._loaded_size == self.model_size:
                return
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise TranscriberError(
                    "'faster-whisper' ist nicht installiert: pip install faster-whisper"
                ) from exc
            if not self.allow_downloads and not has_cached_whisper_model(self.model_size):
                raise TranscriberError(
                    f"Whisper-Modell '{self.model_size}' ist nicht installiert und "
                    "automatische Downloads sind deaktiviert. Aktiviere sie unter "
                    "\u2699 Einstellungen oder w\u00e4hle ein installiertes Modell (z.B. small)."
                )
            if self.allow_downloads and not has_cached_whisper_model(self.model_size):
                # Vorab laden (mit Fortschritt), statt WhisperModel still
                # minutenlang im Hintergrund laden zu lassen.
                download_whisper_model(self.model_size, on_progress=on_progress)
            if self.device in ("cuda", "auto"):
                _register_cuda_dlls()
            notify(f"Lade Whisper-Modell '{self.model_size}' ...")
            # Reihenfolge: gewuenschtes Geraet, dann CUDA mit float32 (Pascal-
            # Karten wie die GTX 1080 koennen kein effizientes float16), zuletzt
            # CPU. "auto" heisst hier wirklich: erst GPU probieren, dann CPU -
            # ctranslate2s eigenes "auto" wuerde ohne CUDA auf float32-CPU
            # landen und waere rund dreimal langsamer als int8.
            attempts: list = []
            if self.device in ("cuda", "auto"):
                attempts.append(("cuda", self.compute_type))
                if self.compute_type != "float32":
                    attempts.append(("cuda", "float32"))
            cpu_compute = self.compute_type if self.device == "cpu" else "int8"
            attempts.append(("cpu", cpu_compute))
            if ("cpu", cpu_compute) != ("cpu", "int8"):
                attempts.append(("cpu", "int8"))
            model = None
            last_err: Optional[Exception] = None
            go_cpu = Transcriber._cuda_broken
            for dev, comp in attempts:
                if go_cpu and dev != "cpu":
                    continue
                try:
                    model = WhisperModel(
                        self.model_size, device=dev, compute_type=comp,
                        cpu_threads=self.cpu_threads,
                    )
                    if dev != "cpu":
                        # ctranslate2 laedt die CUDA-Bibliotheken (cublas64_12.dll
                        # usw.) erst beim ersten Rechen-Schritt. Ohne funktionierende
                        # CUDA-Runtime wuerde der Fehler erst bei der ersten echten
                        # Frage auftreten - deshalb kurze Probe-Inferenz jetzt.
                        probe = np.zeros(SAMPLE_RATE, dtype=np.float32)
                        list(model.transcribe(
                            probe, beam_size=1, temperature=0.0, vad_filter=False,
                        ))
                    self.device = dev
                    self.compute_type = comp
                    break
                except Exception as exc:  # noqa: BLE001
                    model = None
                    last_err = exc
                    if dev != "cpu" and self._is_cuda_load_error(exc):
                        go_cpu = True
                        Transcriber._cuda_broken = True
                    log.warning("Whisper (%s/%s) fehlgeschlagen: %s", dev, comp, exc)
            if model is None:
                raise TranscriberError(
                    f"Whisper-Modell '{self.model_size}' konnte nicht geladen werden: {last_err}"
                ) from last_err
            self._model = model
            self._loaded_size = self.model_size
            if (self.device, self.compute_type) != (attempts[0] if attempts else ("cpu", "int8")):
                notify(
                    f"Spracherkennung läuft auf {self.device} ({self.compute_type}) "
                    "statt gewünschter Konfiguration."
                )
            notify("Spracherkennung ist bereit.")

    def transcribe(self, audio: np.ndarray, language: str = "de", on_progress: Optional[Callable[[str], None]] = None, quick: bool = False) -> str:
        """Transkribiert Mono-Float32-Audio (16 kHz) zu Text.

        ``quick=True`` nutzt eine sparsame Decodierung (greedy, ohne VAD) fuer
        kurze Zwischenpruefungen wie den Barge-In-Stop-Befehl.
        """
        if audio is None or audio.size < SAMPLE_RATE // 4:
            return ""
        audio = np.clip(audio.reshape(-1), -1.0, 1.0).astype(np.float32)
        # Barge-In (quick) bleibt lokal: dort geht es nur um ein Stoppwort,
        # ein Cloud-Roundtrip waere dafuer zu langsam.
        if not quick and self._cloud_enabled():
            try:
                from jarvis.voice.cloud_stt import wav_bytes_from_pcm

                return self._cloud_text(
                    wav_bytes_from_pcm(audio, SAMPLE_RATE), language
                )
            except Exception as exc:  # noqa: BLE001 - Fallback auf lokales Whisper
                log.warning(
                    "Gemini-Spracherkennung fehlgeschlagen (%s) - nutze lokales Whisper",
                    exc,
                )
        # Lock ueber Laden + Inferenz: unload() darf das Modell nicht mitten
        # in einer laufenden Erkennung freigeben.
        with self._lock:
            self.ensure_loaded(on_progress=on_progress)
            return self._transcribe_source(audio, language=language, on_progress=on_progress, quick=quick)

    def transcribe_file(self, path: str, language: str = "de",
                        on_progress: Optional[Callable[[str], None]] = None) -> str:
        """Transkribiert eine Audiodatei (webm/ogg/mp4/wav, iOS liefert MP4/AAC).

        Die Datei wird serverseitig mit ffmpeg nach 16-kHz-Mono-WAV konvertiert,
        da Browser-Aufnahmen (v.a. iOS Safari) oft MP4/AAC liefern, das Whisper
        sonst fehlerhaft dekodiert.
        """
        if not path or not os.path.isfile(path):
            return ""
        wav = self._to_wav(path)
        try:
            if wav and self._cloud_enabled():
                try:
                    from jarvis.voice.cloud_stt import read_wav_bytes

                    return self._cloud_text(read_wav_bytes(wav), language)
                except Exception as exc:  # noqa: BLE001 - Fallback auf lokal
                    log.warning(
                        "Gemini-Spracherkennung fehlgeschlagen (%s) - nutze lokales Whisper",
                        exc,
                    )
            with self._lock:
                self.ensure_loaded(on_progress=on_progress)
                return self._transcribe_source(wav or path, language=language, on_progress=on_progress)
        finally:
            if wav and wav != path:
                try:
                    os.remove(wav)
                except OSError:
                    pass

    @staticmethod
    def _to_wav(path: str) -> Optional[str]:
        """Konvertiert beliebiges Audio nach 16-kHz-Mono-WAV via ffmpeg.

        Nutzt bewusst denselben Helfer wie die Sprachausgabe: im PyInstaller-Build
        liegt ffmpeg nicht im PATH, sondern kommt aus ``imageio-ffmpeg``. Vorher
        fand der Build hier kein ffmpeg und reichte Browser-Audio (webm/AAC)
        unkonvertiert an faster-whisper weiter.
        """
        from jarvis.tts.ffmpeg_util import find_ffmpeg

        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            return None
        fd, out = tempfile.mkstemp(suffix=".wav", prefix="jarvis_stt_")
        os.close(fd)
        try:
            subprocess.run(
                [ffmpeg, "-y", "-i", path, "-ar", "16000", "-ac", "1",
                 "-f", "wav", out],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60,
                check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if os.path.getsize(out) > 1000:
                return out
        except Exception as exc:
            log.warning("Audio-Konvertierung fehlgeschlagen: %s", exc)
        try:
            os.remove(out)
        except OSError:
            pass
        return None

    @staticmethod
    def _is_cuda_load_error(exc: Exception) -> bool:
        """Erkennt CUDA-Laufzeitfehler (fehlende DLLs), die erst bei der Inferenz auffallen."""
        msg = str(exc).lower()
        return any(k in msg for k in (
            "cublas", "cudnn", "libcuda", "cuda",
            "dll", " not found", "cannot be loaded",
        ))

    def _transcribe_source(self, source, language: str,
                           on_progress: Optional[Callable[[str], None]],
                           quick: bool = False) -> str:
        lang = None if language in ("auto", "", None) else language
        for attempt in range(2):
            try:
                return self._run_transcribe(source, lang, quick=quick)
            except Exception as exc:  # noqa: BLE001
                if attempt == 0 and self._is_cuda_load_error(exc) and self.device != "cpu":
                    log.warning(
                        "CUDA-Laufzeitfehler beim Transkribieren -> Wechsel auf CPU: %s",
                        exc,
                    )
                    self._model = None
                    self._loaded_size = ""
                    self.device = "cpu"
                    self.compute_type = "int8"
                    self.ensure_loaded(on_progress=on_progress)
                    continue
                log.exception("Transkription fehlgeschlagen")
                raise TranscriberError(f"Spracherkennung fehlgeschlagen: {exc}") from exc

    def _run_transcribe(self, source, lang: Optional[str], quick: bool = False) -> str:
        if quick:
            # Barge-In-Schnellcheck: nur ein Stop-Befehl ("jarvis stop")
            # muss erkannt werden. Greedy statt Beam + kein Temperatur-Fallback
            # und kein VAD-Modell spart hier den Grossteil der Rechenzeit.
            segments, info = self._model.transcribe(
                source,
                language=lang,
                beam_size=1,
                best_of=1,
                temperature=0.0,
                condition_on_previous_text=False,
                vad_filter=False,
                # Zeitstempel braucht nur die Untertitel-Erzeugung, nicht Jarvis.
                without_timestamps=True,
                compression_ratio_threshold=2.4,
                log_prob_threshold=-1.0,
                no_speech_threshold=0.6,
                initial_prompt=_build_initial_prompt(lang),
            )
            return " ".join(seg.text.strip() for seg in segments).strip()
        segments, info = self._model.transcribe(
            source,
            language=lang,
            beam_size=5,
            best_of=5,
            # Temperatur-Fallback (Whisper-Standard): schlaegt eine Stufe
            # durch Kompressions-/Logprob-Schwelle durch (Repetitions-Loop,
            # Halluzination), wird mit hoeherer Temperatur neu versucht.
            # Ein festes 0.0 schaltet genau diese Rettung ab.
            temperature=(0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
            condition_on_previous_text=False,
            vad_filter=True,
            vad_parameters=dict(min_silence_duration_ms=500, speech_pad_ms=80),
            # Spart pro Befehl einige hundert Millisekunden Decoder-Arbeit;
            # Jarvis nutzt die Segment-Zeitstempel nirgends.
            without_timestamps=True,
            compression_ratio_threshold=2.4,
            log_prob_threshold=-1.0,
            no_speech_threshold=0.6,
            initial_prompt=_build_initial_prompt(lang),
        )
        parts = [seg.text.strip() for seg in segments]
        text = " ".join(p for p in parts if p).strip()
        text = _dedupe_sentences(text)
        # Einzelne Halluzinations-Saetze verwerfen.
        if text and _HALLUCINATION_RE.match(text):
            log.info("Halluzination verworfen: %r", text[:60])
            text = ""
        desc = (
            f"{source.size / SAMPLE_RATE:.1f}s Audio" if isinstance(source, np.ndarray)
            else os.path.basename(str(source))
        )
        log.info("Transkribiert (%s, erkannt '%s'): %s",
                 desc, getattr(info, "language", "?"), text[:80])
        return text
