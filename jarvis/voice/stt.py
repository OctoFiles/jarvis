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
from jarvis.voice.hallucination import (
    audio_energy_stats,
    clean_transcript,
    is_low_energy,
    wav_path_energy_stats,
)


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
    lib_dirs = []
    for package in ("cublas", "cudnn", "cuda_nvrtc"):
        # Windows: bin, Linux: lib (dort liegen libcublas.so.12 usw.).
        for sub in ("bin", "lib"):
            lib_dir = os.path.join(base, package, sub)
            if os.path.isdir(lib_dir):
                lib_dirs.append(lib_dir)
    if not lib_dirs:
        return False
    for lib_dir in lib_dirs:
        os.environ["PATH"] = lib_dir + os.pathsep + os.environ.get("PATH", "")
        add_dir = getattr(os, "add_dll_directory", None)
        if callable(add_dir):
            try:
                _cuda_dll_dirs.append(add_dir(lib_dir))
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
    elif os.name != "nt":
        # Linux: ctranslate2 dlopen()t "libcublas.so.12"/"libcudnn.so.9" ohne
        # Pfad. Die pip-Pakete liegen aber in site-packages/nvidia/*/lib und
        # sind damit nicht im Suchpfad des Loaders - deshalb scheiterte der
        # CUDA-Start bisher mit "Library libcublas.so.12 is not found" und
        # Whisper fiel still auf die CPU zurueck. Einmal mit RTLD_GLOBAL
        # vorladen registriert die SONAMEs im Prozess; danach findet dlopen
        # sie. Mehrere Durchgaenge, weil z.B. libcublas von libcublasLt
        # abhaengt.
        try:
            import ctypes
            libs = sorted(glob.glob(os.path.join(base, "*", "lib", "*.so*")))
            pending = list(libs)
            for _round in range(5):
                failed = []
                for path in pending:
                    try:
                        ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
                    except OSError as exc:
                        failed.append((path, exc))
                if len(failed) == len(pending):
                    for path, exc in failed:
                        log.warning("CUDA-Bibliothek %s nicht ladbar: %s",
                                    os.path.basename(path), exc)
                    break
                pending = [path for path, _exc in failed]
            _cuda_dll_dirs.extend(libs)   # Referenzen halten
        except Exception:
            log.exception("CUDA-Bibliotheken konnten nicht vorgeladen werden")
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
    # 'turbo' = large-v3-turbo: Qualitaet nahe large-v3, aber schneller als
    # medium. Beste Wahl fuer deutsche Sprache auf einer normalen GPU.
    "large-v3-turbo": 1_620_000_000,
    "turbo": 1_620_000_000,
    "large-v3": 3_100_000_000,
}

_WHISPER_REPO = "Systran/faster-whisper-{size}"


def _whisper_repo_id(model_size: str) -> str:
    """HuggingFace-Repo eines Modellnamens (gleiche Zuordnung wie faster-whisper).

    Nicht jedes Modell liegt bei 'Systran': 'large-v3-turbo' z.B. bei
    'mobiuslabsgmbh'. Ohne diese Zuordnung schlaegt der Download mit 401 fehl.
    """
    size = (model_size or "").strip()
    try:
        from faster_whisper.utils import _MODELS

        if size in _MODELS:
            return _MODELS[size]
    except Exception:
        pass
    if "/" in size:
        return size
    return _WHISPER_REPO.format(size=size)

# Fehlgeschlagene Downloads kurz merken: sonst versucht JEDE Sprachaufnahme
# erneut 1,5 GB zu laden und der Assistent wirkt bei Offline-Betrieb haengend.
_DOWNLOAD_RETRY_SECONDS = 300.0
_download_failures: dict = {}


def _hf_hub_cache() -> str:
    """Pfad des HuggingFace-Cache (respektiert HF_HOME/HF_HUB_CACHE)."""
    try:
        from huggingface_hub.constants import HF_HUB_CACHE

        return HF_HUB_CACHE
    except Exception:
        return os.path.join(os.path.expanduser("~"), ".cache",
                            "huggingface", "hub")


def whisper_cache_root(model_size: str) -> str:
    """Ordner des Modells im HuggingFace-Cache (unabhaengig von der Version)."""
    repo = _whisper_repo_id(model_size)
    owner, _sep, name = repo.partition("/")
    return os.path.join(_hf_hub_cache(), f"models--{owner}--{name or owner}")


def _cache_dirs(model_size: str) -> list:
    """Alle Cache-Ordner, in denen das Modell liegen kann.

    HF leitet manche Repos um ('large-v3-turbo' z.B. nach 'dropbox-dash').
    Dann liegt der Cache unter dem neuen Namen - deshalb zusaetzlich nach dem
    reinen Modellnamen suchen.
    """
    repo = _whisper_repo_id(model_size)
    name = repo.partition("/")[2]
    dirs = [whisper_cache_root(model_size)]
    if name:
        dirs += sorted(glob.glob(os.path.join(_hf_hub_cache(),
                                              f"models--*--{name}")))
    return list(dict.fromkeys(dirs))


def has_cached_whisper_model(model_size: str) -> bool:
    """Prueft, ob das Whisper-Modell bereits im lokalen HF-Cache liegt."""
    for folder in _cache_dirs(model_size):
        pattern = os.path.join(folder, "snapshots", "*", "model.bin")
        if any(os.path.isfile(p) and os.path.getsize(p) > 1_000_000
               for p in glob.glob(pattern)):
            return True
    return False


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

    def _target_bytes() -> int:
        return sum(_folder_bytes(folder) for folder in _cache_dirs(size))

    notify = on_progress or (lambda _msg: None)

    def _gb(value: int) -> str:
        return f"{value / 1_000_000_000:.2f}".replace(".", ",")

    def _worker(box: dict) -> None:
        try:
            snapshot_download(
                repo_id=_whisper_repo_id(size),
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
        done = _target_bytes()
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
             _gb(_target_bytes()))
    emit(f"Whisper '{size}' ist heruntergeladen.")

# Neutraler Prompt: KEINE Wortlisten mehr.
# Frueher standen hier Befehlswoerter ("Oeffne Chrome", "Lauter") und alle
# Preset-Namen. Whisper bekam damit einen Vorteil fuer genau diese Woerter und
# "hoerte" Presets auch dann, wenn sie nicht gesagt wurden. Jetzt bekommt kein
# Wort einen Vorteil; der Prompt haelt nur Sprache und Schrift fest.
NEUTRAL_PROMPT = (
    "Deutsch. Eine Aufnahme mit normaler Aussprache, "
    "Gross- und Kleinschreibung und Satzzeichen."
)


def _build_initial_prompt(lang: Optional[str]) -> str:
    """Neutraler Prompt ohne Bevorzugung einzelner Woerter."""
    if not lang or lang.lower() in ("auto", "en", "english"):
        return ""
    return NEUTRAL_PROMPT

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


_DEFAULT_CLOUD_TIMEOUT = 20.0
_QUICK_MODEL_CANDIDATES = ("small", "base", "tiny")


def _is_heavy_whisper_size(size: str) -> bool:
    """True fuer lokale Whisper-Modelle, die viel RAM/VRAM brauchen."""
    name = os.path.basename(str(size or "").strip().lower())
    if name.startswith("faster-whisper-"):
        name = name[len("faster-whisper-"):]
    return name.startswith(("medium", "large", "turbo"))


class Transcriber:
    # Ist die CUDA-Runtime einmal als kaputt erkannt worden, sparen wir uns
    # fuer den Rest des Prozesses jeden weiteren (teuren) GPU-Versuch.
    _cuda_broken = False

    def __init__(self, model_size: str = "small", device: str = "cpu", compute_type: str = "int8",
                 allow_downloads: bool = False, cpu_threads: int = 0,
                 cloud_api_key: str = "", stt_engine: str = "auto",
                 cloud_model: str = "", cloud_base_url: str = "",
                 cloud_timeout: float = _DEFAULT_CLOUD_TIMEOUT) -> None:
        self.model_size = model_size or "small"
        self.device = device or "cpu"
        self.compute_type = compute_type or "int8"
        self.allow_downloads = bool(allow_downloads)
        # Hoechstens 4 Threads: Whisper lief auf der CPU sonst mit bis zu 8
        # Threads und lastete den ganzen Rechner aus, obwohl es nur der
        # Fallback (ohne Cloud/GPU) ist und die Spracherkennung nicht schneller
        # fertig wird als der Sprecher redet.
        self.cpu_threads = max(1, cpu_threads) if cpu_threads else min(4, os.cpu_count() or 4)
        # Spracherkennung laeuft bevorzugt ueber Gemini: das lokale Whisper
        # 'small' versteht bei laengerer Rede/Gesang nur noch Bruchstuecke.
        # Ohne Key oder bei Fehlern (Netz, Kontingent) faellt sie auf Whisper
        # zurueck, damit Jarvis immer hoert.
        self.cloud_api_key = (cloud_api_key or "").strip()
        self.cloud_base_url = (cloud_base_url or "").strip()
        self.cloud_model = (cloud_model or "gemini-3.5-flash-lite").strip()
        self.stt_engine = (stt_engine or "auto").strip().lower()
        try:
            self.cloud_timeout = max(1.0, float(cloud_timeout))
        except (TypeError, ValueError):
            self.cloud_timeout = _DEFAULT_CLOUD_TIMEOUT
        self._model = None
        self._loaded_size = ""
        self._quick_model = None
        self._quick_key: Optional[tuple] = None
        # RLock: transcribe() haelt den Lock waehrend der Inferenz, damit
        # unload() nicht mitten in einer laufenden Erkennung das Modell
        # freigibt. ensure_loaded() kann so aus transcribe() reentrant
        # aufgerufen werden (z.B. beim CUDA->CPU-Fallback).
        self._lock = threading.RLock()

    def _cloud_enabled(self) -> bool:
        """True, wenn die Erkennung ueber Gemini laufen soll."""
        if not self.cloud_api_key:
            return False
        if self.stt_engine in ("local", "whisper", "off"):
            return False
        if self.stt_engine in ("gemini", "cloud", "api"):
            return True
        # 'auto' (und unbekannte Werte): nur wenn der Endpunkt wirklich Gemini ist.
        from jarvis.voice.cloud_stt import gemini_root
        return bool(gemini_root(self.cloud_base_url))

    def _cloud_text(self, wav_bytes: bytes, language: str) -> str:
        from jarvis.voice.cloud_stt import transcribe_wav

        return transcribe_wav(
            wav_bytes, self.cloud_api_key, model=self.cloud_model,
            language=language, timeout=self.cloud_timeout,
        )

    @property
    def is_loaded(self) -> bool:
        with self._lock:
            return self._model is not None or self._quick_model is not None

    def unload(self) -> bool:
        """Gibt geladene Whisper-Modelle frei (RAM/VRAM).

        Blockiert, falls gerade transkribiert wird (RLock). Liefert True,
        wenn ein Modell entladen wurde. Beim naechsten Aufruf von
        ensure_loaded()/transcribe() wird es automatisch neu geladen.
        """
        with self._lock:
            if self._model is None and self._quick_model is None:
                return False
            self._model = None
            self._loaded_size = ""
            self._quick_model = None
            self._quick_key = None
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

    def _load_whisper_model(
        self,
        model_size: str,
        device: str,
        compute_type: str,
        allow_downloads: bool,
        notify: Callable[[str], None],
    ):
        """Laedt ein lokales Whisper-Modell und liefert (Modell, Geraet, Compute)."""
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise TranscriberError(
                "'faster-whisper' ist nicht installiert: pip install faster-whisper"
            ) from exc
        if not allow_downloads and not has_cached_whisper_model(model_size):
            raise TranscriberError(
                f"Whisper-Modell '{model_size}' ist nicht installiert und "
                "automatische Downloads sind deaktiviert. Aktiviere sie unter "
                "\u2699 Einstellungen oder w\u00e4hle ein installiertes Modell (z.B. small)."
            )
        if allow_downloads and not has_cached_whisper_model(model_size):
            # Vorab laden (mit Fortschritt), statt WhisperModel still
            # minutenlang im Hintergrund laden zu lassen.
            download_whisper_model(model_size, on_progress=notify)
        if device in ("cuda", "auto"):
            _register_cuda_dlls()
        notify(f"Lade Whisper-Modell '{model_size}' ...")
        # Reihenfolge: gewuenschtes Geraet, dann CUDA mit float32 (Pascal-
        # Karten wie die GTX 1080 koennen kein effizientes float16), zuletzt
        # CPU. "auto" heisst hier wirklich: erst GPU probieren, dann CPU -
        # ctranslate2s eigenes "auto" wuerde ohne CUDA auf float32-CPU
        # landen und waere rund dreimal langsamer als int8.
        attempts: list = []
        if device in ("cuda", "auto"):
            attempts.append(("cuda", compute_type))
            if compute_type != "float32":
                attempts.append(("cuda", "float32"))
        cpu_compute = compute_type if device == "cpu" else "int8"
        attempts.append(("cpu", cpu_compute))
        if ("cpu", cpu_compute) != ("cpu", "int8"):
            attempts.append(("cpu", "int8"))
        model = None
        last_err: Optional[Exception] = None
        actual_device = device
        actual_compute = compute_type
        go_cpu = Transcriber._cuda_broken
        for dev, comp in attempts:
            if go_cpu and dev != "cpu":
                continue
            try:
                candidate = WhisperModel(
                    model_size, device=dev, compute_type=comp,
                    cpu_threads=self.cpu_threads,
                )
                if dev != "cpu":
                    # ctranslate2 laedt die CUDA-Bibliotheken (cublas64_12.dll
                    # usw.) erst beim ersten Rechen-Schritt. Ohne funktionierende
                    # CUDA-Runtime wuerde der Fehler erst bei der ersten echten
                    # Frage auftreten - deshalb kurze Probe-Inferenz jetzt.
                    probe = np.zeros(SAMPLE_RATE, dtype=np.float32)
                    list(candidate.transcribe(
                        probe, beam_size=1, temperature=0.0, vad_filter=False,
                    ))
                model = candidate
                actual_device, actual_compute = dev, comp
                break
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                if dev != "cpu" and self._is_cuda_load_error(exc):
                    go_cpu = True
                    Transcriber._cuda_broken = True
                log.warning("Whisper (%s/%s) fehlgeschlagen: %s", dev, comp, exc)
        if model is None:
            raise TranscriberError(
                f"Whisper-Modell '{model_size}' konnte nicht geladen werden: {last_err}"
            ) from last_err
        # Bewusst immer geloggt: nur so ist im Log nachvollziehbar, ob
        # wirklich die Grafikkarte rechnet oder ein stiller Fallback auf
        # die CPU gegriffen hat.
        log.info(
            "Spracherkennung laeuft auf %s (%s) mit Whisper '%s'.",
            actual_device, actual_compute, model_size,
        )
        return model, actual_device, actual_compute

    @staticmethod
    def _first_choice(device: str, compute_type: str) -> tuple:
        if device in ("cuda", "auto"):
            return ("cuda", compute_type)
        return ("cpu", compute_type if device == "cpu" else "int8")

    def _ensure_local_loaded(
        self,
        on_progress: Optional[Callable[[str], None]] = None,
        allow_downloads: Optional[bool] = None,
    ) -> None:
        """Laedt das konfigurierte Whisper-Modell (auch als Cloud-Fallback)."""
        def notify(message: str) -> None:
            if on_progress:
                on_progress(message)

        with self._lock:
            if self._model is not None and self._loaded_size == self.model_size:
                return
            download_ok = self.allow_downloads if allow_downloads is None else allow_downloads
            first_choice = self._first_choice(self.device, self.compute_type)
            model, actual_device, actual_compute = self._load_whisper_model(
                self.model_size, self.device, self.compute_type, download_ok, notify)
            self._model = model
            self._loaded_size = self.model_size
            self.device = actual_device
            self.compute_type = actual_compute
            self._quick_model = None
            self._quick_key = None
            if (actual_device, actual_compute) != first_choice:
                notify(
                    f"Spracherkennung l\u00e4uft auf {actual_device} ({actual_compute}) "
                    "statt gew\u00fcnschter Konfiguration."
                )
            notify("Spracherkennung ist bereit.")

    def _ensure_quick_loaded(
        self,
        on_progress: Optional[Callable[[str], None]] = None,
    ):
        """Liefert ein lokales Modell fuer den Barge-In-Schnellcheck.

        In API/Cloud-Modus wird dafuer kein grosses Modell geladen: Wenn das
        konfigurierte Modell schwer ist, wird ein bereits vorhandenes kleines
        Modell (small/base/tiny) auf der CPU genutzt. Es wird nie ein Download
        ausgeloest - der Schnellcheck darf mitten in einer Antwort nicht haengen.
        """
        if self._model is not None:
            return self._model
        if self._quick_model is not None:
            return self._quick_model
        size, device, compute = self.model_size, self.device, self.compute_type
        if self._cloud_enabled() and _is_heavy_whisper_size(size):
            for candidate in _QUICK_MODEL_CANDIDATES:
                if has_cached_whisper_model(candidate):
                    size, device, compute = candidate, "cpu", "int8"
                    break
            else:
                raise TranscriberError(
                    "Kein leichtes lokales Whisper-Modell im Cache - "
                    "Barge-In laeuft ohne lokale Spracherkennung."
                )
        notify = on_progress or (lambda _msg: None)
        model, actual_device, actual_compute = self._load_whisper_model(
            size, device, compute, False, notify)
        self._quick_model = model
        self._quick_key = (size, actual_device, actual_compute)
        log.info(
            "Barge-In-Pruefung nutzt lokales Whisper '%s' (%s/%s).",
            size, actual_device, actual_compute,
        )
        return model

    def ensure_loaded(self, on_progress: Optional[Callable[[str], None]] = None) -> None:
        """Laedt das lokale Whisper-Modell vor (z.B. fuer Wake-Word-Pruefung).

        Im Cloud-Modus ist Whisper nur Fallback und Barge-In-Hilfe; dann wird
        bewusst nichts vorgeladen (spart RAM/CPU/VRAM beim Start). Der
        tatsaechliche Fallback laedt das Modell bei Bedarf ueber die internen
        Pfade nach.
        """
        if self._cloud_enabled():
            log.info(
                "Lokales Whisper wird im Cloud-Modus nicht vorgeladen (nur Fallback)."
            )
            return
        self._ensure_local_loaded(on_progress)

    def transcribe(self, audio: np.ndarray, language: str = "de", on_progress: Optional[Callable[[str], None]] = None, quick: bool = False) -> str:
        """Transkribiert Mono-Float32-Audio (16 kHz) zu Text.

        ``quick=True`` nutzt eine sparsame Decodierung (greedy, ohne VAD) fuer
        kurze Zwischenpruefungen wie den Barge-In-Stop-Befehl.
        """
        if audio is None or audio.size < SAMPLE_RATE // 4:
            return ""
        audio = np.clip(audio.reshape(-1), -1.0, 1.0).astype(np.float32)
        stats = audio_energy_stats(audio, SAMPLE_RATE)
        if float(np.max(np.abs(audio))) < 1e-4 or is_low_energy(stats):
            # Stille/Rauschen: spart den Cloud-Aufruf und verhindert
            # Halluzinationen wie "Vielen Dank" aus Grundrauschen.
            log.info(
                "STT uebersprungen (Stille/Rauschen, rms=%.4f, sprache=%.2f)",
                stats.get("rms", 0.0), stats.get("speech_ratio", 0.0),
            )
            return ""
        # Barge-In (quick) bleibt lokal: nur Stoppwort-Erkennung, kein Cloud-Roundtrip.
        if quick:
            with self._lock:
                model = self._ensure_quick_loaded(on_progress)
                return self._transcribe_source(
                    audio, language=language, on_progress=on_progress,
                    quick=True, model=model)
        if self._cloud_enabled():
            try:
                from jarvis.voice.cloud_stt import wav_bytes_from_pcm

                raw_text = self._cloud_text(
                    wav_bytes_from_pcm(audio, SAMPLE_RATE), language
                )
                return clean_transcript(raw_text, stats=stats, logger=log)
            except Exception as exc:  # noqa: BLE001 - Fallback auf lokales Whisper
                log.warning(
                    "Gemini-Spracherkennung fehlgeschlagen (%s) - nutze lokales Whisper",
                    exc,
                )
                try:
                    with self._lock:
                        # Kein Modell-Download mitten in der Spracheingabe:
                        # Fallback nutzt nur ein bereits vorhandenes Modell.
                        self._ensure_local_loaded(on_progress, allow_downloads=False)
                        return self._transcribe_source(
                            audio, language=language, on_progress=on_progress)
                except Exception as local_exc:  # noqa: BLE001
                    raise TranscriberError(
                        "Spracherkennung fehlgeschlagen "
                        f"(Gemini: {exc}; lokales Whisper: {local_exc})"
                    ) from local_exc
        # Lock ueber Laden + Inferenz: unload() darf das Modell nicht mitten
        # in einer laufenden Erkennung freigeben.
        with self._lock:
            self._ensure_local_loaded(on_progress)
            return self._transcribe_source(audio, language=language, on_progress=on_progress)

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
        stats = wav_path_energy_stats(wav) if wav else None
        if stats is not None and is_low_energy(stats):
            log.info(
                "STT-Datei uebersprungen (Stille/Rauschen, rms=%.4f, sprache=%.2f)",
                stats.get("rms", 0.0), stats.get("speech_ratio", 0.0),
            )
            if wav and wav != path:
                try:
                    os.remove(wav)
                except OSError:
                    pass
            return ""
        try:
            if wav and self._cloud_enabled():
                try:
                    from jarvis.voice.cloud_stt import read_wav_bytes

                    raw_text = self._cloud_text(read_wav_bytes(wav), language)
                    return clean_transcript(
                        raw_text, stats=stats, wav_path=wav, logger=log)
                except Exception as exc:  # noqa: BLE001 - Fallback auf lokal
                    log.warning(
                        "Gemini-Spracherkennung fehlgeschlagen (%s) - nutze lokales Whisper",
                        exc,
                    )
                    try:
                        with self._lock:
                            self._ensure_local_loaded(on_progress, allow_downloads=False)
                            return self._transcribe_source(
                                wav or path, language=language,
                                on_progress=on_progress)
                    except Exception as local_exc:  # noqa: BLE001
                        raise TranscriberError(
                            "Spracherkennung fehlgeschlagen "
                            f"(Gemini: {exc}; lokales Whisper: {local_exc})"
                        ) from local_exc
            with self._lock:
                self._ensure_local_loaded(on_progress)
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
                           quick: bool = False, model=None) -> str:
        lang = None if language in ("auto", "", None) else language
        for attempt in range(2):
            try:
                return self._run_transcribe(source, lang, quick=quick, model=model)
            except Exception as exc:  # noqa: BLE001
                if (attempt == 0 and model is None
                        and self._is_cuda_load_error(exc) and self.device != "cpu"):
                    log.warning(
                        "CUDA-Laufzeitfehler beim Transkribieren -> Wechsel auf CPU: %s",
                        exc,
                    )
                    self._model = None
                    self._loaded_size = ""
                    self.device = "cpu"
                    self.compute_type = "int8"
                    self._ensure_local_loaded(on_progress)
                    continue
                log.exception("Transkription fehlgeschlagen")
                raise TranscriberError(f"Spracherkennung fehlgeschlagen: {exc}") from exc

    def _run_transcribe(self, source, lang: Optional[str], quick: bool = False,
                        model=None) -> str:
        active_model = model if model is not None else (self._model or self._quick_model)
        if active_model is None:
            raise TranscriberError("Kein lokales Whisper-Modell geladen.")
        if quick:
            # Barge-In-Schnellcheck: nur ein Stop-Befehl ("jarvis stop")
            # muss erkannt werden. Greedy statt Beam + kein Temperatur-Fallback
            # und kein VAD-Modell spart hier den Grossteil der Rechenzeit.
            segments, info = active_model.transcribe(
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
        segments, info = active_model.transcribe(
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
        # Segmente mit hoher no_speech_prob/lowem Logprob verwerfen, bevor
        # sie zu einer scheinbaren Nutzer-Nachricht zusammengesetzt werden.
        parts = []
        dropped_segments = 0
        for seg in segments:
            part = (getattr(seg, "text", "") or "").strip()
            if not part:
                continue
            try:
                nsp = float(getattr(seg, "no_speech_prob", 0.0) or 0.0)
            except (TypeError, ValueError):
                nsp = 0.0
            alp = getattr(seg, "avg_logprob", None)
            try:
                alp_f = float(alp) if alp is not None else None
            except (TypeError, ValueError):
                alp_f = None
            if nsp >= 0.6 and (alp_f is None or alp_f < -0.3):
                dropped_segments += 1
                continue
            parts.append(part)
        if dropped_segments:
            log.info("STT: %d Segment(e) mit no_speech_prob verworfen",
                     dropped_segments)
        text = " ".join(p for p in parts if p).strip()
        text = _dedupe_sentences(text)
        # Einzelne Halluzinations-Saetze und leise Floskeln verwerfen.
        if text and _HALLUCINATION_RE.match(text):
            log.info("Halluzination verworfen: %r", text[:60])
            text = ""
        source_stats = (
            audio_energy_stats(source, SAMPLE_RATE)
            if isinstance(source, np.ndarray)
            else wav_path_energy_stats(str(source))
        )
        text = clean_transcript(
            text, stats=source_stats, wav_path=(
                None if isinstance(source, np.ndarray) else str(source)
            ), logger=log,
        )
        desc = (
            f"{source.size / SAMPLE_RATE:.1f}s Audio" if isinstance(source, np.ndarray)
            else os.path.basename(str(source))
        )
        log.info("Transkribiert (%s, erkannt '%s'): %s",
                 desc, getattr(info, "language", "?"), text[:80])
        return text
