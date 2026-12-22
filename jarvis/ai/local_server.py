"""Lokaler Modell-Server (llama.cpp) fuer den Betriebsart-Wechsel.

Jarvis kann entweder ein Cloud-Modell (Gemini, OpenRouter ...) oder ein
Modell auf diesem Rechner nutzen. Fuer den lokalen Betrieb startet Jarvis
hier einen ``llama-server`` mit einer GGUF-Datei - nur dann, wenn wirklich
etwas gefragt wird, und beendet ihn nach einer einstellbaren Ruhezeit
wieder. So laeuft kein Modell dauerhaft im Hintergrund und die GPU bleibt
im Leerlauf stromsparend.

Merkmale:
- Modelle werden direkt aus dem Ordner geladen (keine Kopie, kein Import).
- Vision-Modelle (Qwen2.5-VL) bringen ihren ``mmproj``-Projektor mit und
  werden automatisch als Vision-Server gestartet.
- Ein Watchdog beendet den Prozess nach ``local_idle_minutes`` Minuten
  ohne Anfrage (0 = nie).
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional

from jarvis.config.settings import jarvis_root, logs_dir
from jarvis.utils.logger import log

# Windows: kein schwarzes Konsolenfenster fuer den Serverprozess;
# Linux: 0 (creationflags gibt es nur unter Windows).
from jarvis.utils import platform_compat  # noqa: E402

_NO_WINDOW = platform_compat.NO_WINDOW
_LLAMA_EXE = "llama-server.exe" if platform_compat.IS_WINDOWS else "llama-server"

STARTUP_TIMEOUT = 240.0
_WATCHDOG_TICK = 20.0
# Gaming-Schutz: erst wenn das Modell so lange unbenutzt ist, darf ein
# anderes GPU-Programm es verdraengen (kein Abbruch mitten in der Antwort).
_GAMING_IDLE_SECONDS = 10.0
# Schon ab 512 MiB zusaetzlichem fremden VRAM darf das Modell weichen -
# sonst bleibt die Karte voll, obwohl ein anderes Programm Platz braucht.
_GAMING_EXTRA_MB = 512
# Reserve fuer KV-Cache + CUDA-Kontext/Compute-Puffer beim VRAM-Check.
_KV_MB_PER_TOKEN = 0.125   # q8_0-KV-Cache, grosszuegig geschaetzt
_CUDA_OVERHEAD_MB = 768


def effective_threads(settings) -> int:
    """CPU-Threads fuer llama-server begrenzen (Desktop/Spiele bleiben frei).

    ``local_threads`` wird nie ueber die Haelfte der Kerne (max. 4) hinaus
    zugelassen: Prompt-Verarbeitung lastet sonst alle Kerne aus und der PC
    wirkt waehrend jeder Antwort blockiert.
    """
    raw = max(1, int(getattr(settings, "local_threads", 3) or 3))
    try:
        cores = os.cpu_count() or raw
    except Exception:
        cores = raw
    cap = max(1, min(4, cores // 2))
    return min(raw, cap)


def _to_mb(value: str) -> Optional[int]:
    """Zahl aus nvidia-smi-Ausgabe lesen ('123', '123 MiB')."""
    match = re.search(r"-?\d+(?:[.,]\d+)?", str(value or ""))
    if not match:
        return None
    try:
        return int(float(match.group(0).replace(",", ".")))
    except ValueError:
        return None


def _nvidia_smi_lines(args: List[str], timeout: float = 3.0) -> Optional[List[str]]:
    """nvidia-smi aufrufen; None bei Fehler (keine NVIDIA-Karte/Treiber)."""
    try:
        result = subprocess.run(
            ["nvidia-smi", *args], capture_output=True, text=True,
            timeout=timeout, creationflags=_NO_WINDOW,
        )
    except Exception:
        return None
    if result.returncode != 0:
        return None
    return [line.strip() for line in (result.stdout or "").splitlines()
            if line.strip()]


def gpu_memory_free_mb() -> Optional[int]:
    """Freier Grafikkartenspeicher in MiB (None, wenn nicht messbar)."""
    lines = _nvidia_smi_lines(
        ["--query-gpu=memory.free", "--format=csv,noheader,nounits"])
    if not lines:
        return None
    return _to_mb(lines[0])


def gpu_other_used_mb(exclude_pid: Optional[int] = None,
                      exclude_pids: Optional[List[int]] = None) -> Optional[int]:
    """Speicher aller GPU-Programme ausser den ausgeschlossenen PIDs (MiB).

    ``exclude_pids`` nimmt mehrere PIDs auf - Jarvis schliesst damit seinen
    eigenen Prozess (Whisper auf der GPU) und den llama-server aus. Sonst
    wuerde der Gaming-Schutz das Laden von Whisper als fremdes Spiel deuten
    und das LLM sofort wieder entladen.
    """
    lines = _nvidia_smi_lines(
        ["--query-compute-apps=pid,used_memory",
         "--format=csv,noheader,nounits"])
    if lines is None:
        return None
    excluded = set()
    if exclude_pid is not None:
        excluded.add(int(exclude_pid))
    for pid in (exclude_pids or []):
        try:
            excluded.add(int(pid))
        except (TypeError, ValueError):
            pass
    total = 0
    for line in lines:
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        used = _to_mb(parts[1])
        if used is None:
            continue
        if pid in excluded:
            continue
        total += used
    return total


def _venv_nvidia_lib_dirs() -> List[str]:
    """CUDA-Bibliotheken aus dem Python-venv (fuer libggml-cuda unter Linux).

    Der venv bringt libcublas/libcublasLt/libcudart fuer Whisper schon mit.
    llama-server braucht dieselben Bibliotheken; dann muss kein zweiter
    grosser CUDA-Paketordner daneben liegen.
    """
    dirs: List[str] = []
    try:
        base = os.path.dirname(os.path.dirname(os.path.abspath(sys.executable)))
        pattern = os.path.join(base, "lib", "python*", "site-packages",
                               "nvidia", "*", "lib")
        for path in glob.glob(pattern):
            if os.path.isdir(path) and path not in dirs:
                dirs.append(path)
    except Exception:
        pass
    return dirs


@dataclass
class LocalModel:
    path: str
    name: str
    size: int
    mmproj: str = ""

    @property
    def size_gb(self) -> float:
        return round(self.size / (1024 ** 3), 1)

    def label(self) -> str:
        suffix = "  [Vision]" if self.mmproj else ""
        return f"{self.name}  ({self.size_gb} GB){suffix}"


def _models_dir(settings) -> str:
    """Ordner mit den GGUF-Dateien ermitteln."""
    candidates = [
        str(getattr(settings, "local_models_dir", "") or "").strip(),
        os.environ.get("JARVIS_MODELS_DIR", "").strip(),
        os.path.join(jarvis_root(), "models", "llm"),
        os.path.join(os.path.dirname(jarvis_root()), "Models"),
    ]
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            return candidate
    return candidates[-1]


def find_models(settings) -> List[LocalModel]:
    """Alle nutzbaren GGUF-Modelle im Modellordner (rekursiv) auflisten."""
    root = _models_dir(settings)
    if not os.path.isdir(root):
        return []
    found: List[LocalModel] = []
    for folder, _dirs, files in os.walk(root):
        ggufs = [f for f in files if f.lower().endswith(".gguf")]
        projector = ""
        for name in ggufs:
            low = name.lower()
            if low.startswith("mmproj") or "mmproj" in low:
                if not projector:
                    projector = os.path.join(folder, name)
        for name in ggufs:
            low = name.lower()
            if low.startswith("mmproj") or "mmproj" in low:
                continue  # Projektor ist kein eigenstaendiges Modell
            path = os.path.join(folder, name)
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            found.append(
                LocalModel(
                    path=path,
                    name=os.path.splitext(name)[0],
                    size=size,
                    mmproj=projector,
                )
            )
    found.sort(key=lambda m: m.name.lower())
    return found


def resolve_model(settings, wanted: str = "", vision_only: bool = False
                  ) -> Optional[LocalModel]:
    """Das in den Einstellungen gewaehlte Modell (oder das erste gefundene)."""
    models = find_models(settings)
    if vision_only:
        models = [m for m in models if m.mmproj]
    if not models:
        return None
    if not wanted:
        wanted = str(getattr(settings, "local_model_file", "") or "").strip()
    if wanted:
        for model in models:
            if model.path.lower() == wanted.lower():
                return model
        for model in models:
            if wanted.lower() in model.path.lower():
                return model
    if not vision_only:
        # Ohne Auswahl lieber ein reines Textmodell nehmen - Vision-Modelle
        # sind fuer Werkzeugaufrufe weniger zuverlaessig.
        plain = [m for m in models if not m.mmproj]
        if plain:
            return plain[0]
    return models[0]


def resolve_vision_model(settings, wanted: str = "") -> Optional[LocalModel]:
    """Kleines Bild-Modell fuer Screenshots/Fotos (braucht ``mmproj``)."""
    models = [m for m in find_models(settings) if m.mmproj]
    if not models:
        return None
    if not wanted:
        wanted = str(getattr(settings, "local_vision_model_file", "") or "").strip()
    if wanted:
        for model in models:
            if model.path.lower() == wanted.lower():
                return model
        for model in models:
            if wanted.lower() in model.path.lower():
                return model
    # Ohne Auswahl das kleinste Vision-Modell (schnell, wenig VRAM).
    models.sort(key=lambda m: m.size)
    return models[0]


class LocalModelServer:
    """Startet/beendet ``llama-server`` fuer den lokalen Betrieb."""

    def __init__(self, settings, model_file_attr: str = "local_model_file",
                 port_attr: str = "local_port", ctx_attr: str = "local_ctx",
                 idle_attr: str = "local_idle_minutes",
                 log_name: str = "llama-server.log",
                 vision: bool = False) -> None:
        self.settings = settings
        self._model_file_attr = model_file_attr
        self._port_attr = port_attr
        self._ctx_attr = ctx_attr
        self._idle_attr = idle_attr
        self._log_name = log_name
        self._vision = vision
        self._process: Optional[subprocess.Popen] = None
        self._lock = threading.RLock()
        self._last_used = 0.0
        self._model_path = ""
        self._thread: Optional[threading.Thread] = None
        self._log_file = None
        # Gaming-Schutz: GPU-Nutzung anderer Programme beim Start (MiB).
        self._gpu_baseline_mb: Optional[int] = None
        self._help_cache: Dict[str, str] = {}

    # ------------------------------------------------------------------
    def _wanted_model(self) -> str:
        return str(getattr(self.settings, self._model_file_attr, "") or "").strip()

    def _resolve_model(self) -> Optional[LocalModel]:
        if self._vision:
            return resolve_vision_model(self.settings, self._wanted_model())
        return resolve_model(self.settings, self._wanted_model())

    def _runtime_dir(self) -> str:
        custom = str(getattr(self.settings, "local_runtime_dir", "") or "").strip()
        if custom:
            return custom
        return os.path.join(jarvis_root(), "llama")

    def runtime_exe(self) -> str:
        exe = os.path.join(self._runtime_dir(), _LLAMA_EXE)
        if os.path.isfile(exe):
            return exe
        # Manche Builds entpacken in einen Unterordner; unter Linux liegt das
        # Binary oft schon im PATH (llama.cpp-Paket).
        root = self._runtime_dir()
        if os.path.isdir(root):
            for folder, _dirs, files in os.walk(root):
                for name in files:
                    if name.lower() == _LLAMA_EXE:
                        return os.path.join(folder, name)
        from_path = shutil.which(_LLAMA_EXE)
        if from_path:
            return from_path
        return exe

    def port(self) -> int:
        return int(getattr(self.settings, self._port_attr, 1234) or 1234)

    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port()}/v1"

    def model_id(self) -> str:
        model = self._resolve_model()
        return model.name if model else ""

    # ------------------------------------------------------------------
    def is_running(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    def status(self) -> str:
        if self.is_running():
            name = os.path.basename(self._model_path)
            return f"laeuft: {name}"
        if not os.path.isfile(self.runtime_exe()):
            return "Server-Programm fehlt (tools/llama)"
        if self._resolve_model() is None:
            return "kein lokales Modell gefunden"
        return "aus (startet bei der ersten Anfrage)"

    # ------------------------------------------------------------------
    def ensure_ready(self, timeout: float = STARTUP_TIMEOUT) -> bool:
        """Server starten, falls noetig, und auf Bereitschaft warten."""
        with self._lock:
            self._last_used = time.time()
            if self._running_current_model():
                return True
            return self._start_locked(timeout)

    def start(self, timeout: float = STARTUP_TIMEOUT) -> bool:
        with self._lock:
            if self._running_current_model():
                return True
            return self._start_locked(timeout)

    def _running_current_model(self) -> bool:
        """Laeuft der Server - und zwar mit dem jetzt gewaehlten Modell?"""
        if not self.is_running():
            return False
        model = self._resolve_model()
        if model is None or self._model_path == model.path:
            return True
        # Modell wurde in den Einstellungen gewechselt: neu starten.
        log.info("Anderes Modell gewaehlt - lokaler Server wird neu gestartet.")
        self.stop()
        return False

    @staticmethod
    def _estimate_vram_mb(model: LocalModel) -> int:
        """Mindest-VRAM fuer Modell + Bild-Encoder (ohne KV-Cache-Reserve)."""
        try:
            total = os.path.getsize(model.path)
            if model.mmproj:
                total += os.path.getsize(model.mmproj)
        except OSError:
            return 0
        return int(total / (1024 * 1024)) + 192

    @classmethod
    def _estimate_runtime_vram_mb(cls, model: LocalModel, ctx: int,
                                  gpu_layers: int) -> int:
        """Realistischer VRAM-Bedarf: Gewichte + KV-Cache + CUDA-Puffer.

        Der reine Gewichts-Check war zu optimistisch: Bei 9B-Modellen mit
        8192 Kontext kommen rund 1,8 GB fuer KV-Cache und CUDA-Kontext/Puffer
        dazu. Die Karte landete dann bei fast 100 % Belegung und der Treiber
        musste auslagern. 0 GPU-Layer = reiner CPU-Betrieb, braucht 0 MiB.
        """
        if gpu_layers <= 0:
            return 0
        weights = cls._estimate_vram_mb(model)
        if weights <= 0:
            return 0
        kv_mb = int(max(512, int(ctx)) * _KV_MB_PER_TOKEN)
        return weights + kv_mb + _CUDA_OVERHEAD_MB

    def _process_env(self, exe: str) -> dict:
        """Umgebung mit Bibliothekspfaden fuer llama-server (Linux/CUDA)."""
        env = os.environ.copy()
        if platform_compat.IS_WINDOWS:
            return env
        lib_dirs: List[str] = [os.path.dirname(exe)]
        root = self._runtime_dir()
        if os.path.isdir(root):
            for folder, _dirs, files in os.walk(root):
                if any(f.startswith(("libcudart.so", "libcublas.so",
                                     "libcublasLt.so")) for f in files):
                    if folder not in lib_dirs:
                        lib_dirs.append(folder)
                    break
        for path in _venv_nvidia_lib_dirs():
            if path not in lib_dirs:
                lib_dirs.append(path)
        old = env.get("LD_LIBRARY_PATH", "")
        if old:
            lib_dirs.append(old)
        env["LD_LIBRARY_PATH"] = os.pathsep.join(lib_dirs)
        return env

    def _help_text(self, exe: str, env: dict) -> str:
        """Hilfetext von llama-server (gecacht) fuer Funktionspruefung."""
        if exe in self._help_cache:
            return self._help_cache[exe]
        try:
            result = subprocess.run(
                [exe, "--help"], capture_output=True, text=True,
                timeout=10, env=env, cwd=os.path.dirname(exe),
                creationflags=_NO_WINDOW,
            )
            text = (result.stdout or "") + "\n" + (result.stderr or "")
        except Exception:
            text = ""
        self._help_cache[exe] = text
        return text

    def _start_locked(self, timeout: float) -> bool:
        exe = self.runtime_exe()
        if not os.path.isfile(exe):
            log.error("llama-server.exe nicht gefunden: %s", exe)
            return False
        model = self._resolve_model()
        if model is None:
            log.error("Kein lokales GGUF-Modell in %s gefunden.",
                      _models_dir(self.settings))
            return False

        port = self.port()
        # Ein noch laufender Server aus einer alten Sitzung blockiert den Port.
        if self._port_busy(port):
            log.warning("Port %d ist belegt - versuche den alten Server zu beenden.", port)
            self._kill_port(port)
            if self._port_busy(port):
                log.error("Port %d bleibt belegt - lokaler Server kann nicht starten. "
                          "Bitte in den Einstellungen einen anderen Port waehlen.", port)
                return False

        ctx = int(getattr(self.settings, self._ctx_attr,
                          getattr(self.settings, "local_ctx", 8192)) or 8192)
        gpu_layers = int(getattr(self.settings, "local_gpu_layers", 99))
        threads = effective_threads(self.settings)

        # Gaming-Schutz: nicht starten, wenn ein anderes Programm (Spiel)
        # den Grafikkartenspeicher schon belegt. Der Bedarf enthaelt jetzt
        # auch KV-Cache und CUDA-Puffer - sonst wurde die Karte voll belegt
        # und der Treiber lagerte aus (VRAM 99 %, volle Leistung, CPU hoch).
        guard = bool(getattr(self.settings, "local_gaming_guard", True))
        self._gpu_baseline_mb = None
        need_mb = self._estimate_runtime_vram_mb(model, ctx, gpu_layers)
        if guard:
            free_mb = gpu_memory_free_mb()
            if free_mb is not None and need_mb and free_mb < need_mb:
                log.warning(
                    "Lokales Modell startet nicht: %d MiB VRAM frei, brauche "
                    "ca. %d MiB (Modell+Projektor %d, KV-Cache/CUDA-Puffer %d "
                    "bei %d Kontext). Kleineres Modell, kleineren Kontext "
                    "(local_ctx) waehlen, andere GPU-Programme schliessen oder "
                    "auf API umschalten. Naechste Anfrage versucht es erneut.",
                    free_mb, need_mb, self._estimate_vram_mb(model),
                    need_mb - self._estimate_vram_mb(model), ctx)
                return False
            # Eigene GPU-Nutzung (Whisper im Jarvis-Prozess) zaehlt nicht als
            # fremdes Programm - sonst stoppt der Watchdog das Modell, sobald
            # Jarvis selbst Whisper laedt.
            self._gpu_baseline_mb = gpu_other_used_mb(exclude_pids=[os.getpid()])
        env = self._process_env(exe)
        help_text = self._help_text(exe, env)
        cmd = [
            exe,
            "--model", model.path,
            "--alias", model.name,
            "--host", "127.0.0.1",
            "--port", str(port),
            "--ctx-size", str(ctx),
            "--n-gpu-layers", str(gpu_layers),
            "--parallel", "1",
            "--no-webui",
            "--jinja",
        ]
        if model.mmproj:
            cmd += ["--mmproj", model.mmproj]
        # Ohne mmap laden: auf HDD/NTFS las die Standard-Methode die Gewichte
        # ueber die Speicherkarte und brauchte gemessen 109-125 s; mit
        # --load-mode none sind es ~18 s (sequenzielles Lesen). Aeltere Builds
        # kennen den Schalter nicht -> dann bleibt der Standard.
        if "--load-mode" in help_text:
            cmd += ["--load-mode", "none"]
        # Schonend fuer Desktop und Spiele: wenige CPU-Threads, niedrige
        # Prioritaet, kein Polling. Schnell und sparsam auf der GPU:
        # Flash Attention und komprimierter KV-Cache.
        if "--threads" in help_text:
            cmd += ["--threads", str(threads)]
        if "--threads-batch" in help_text:
            # Prompt-Verarbeitung nicht mit mehr Threads als der Rest laufen
            # lassen - sonst ist die CPU waehrend jeder Anfrage voll ausgelastet.
            cmd += ["--threads-batch", str(threads)]
        if "--prio" in help_text:
            cmd += ["--prio", "-1"]
        if "--poll" in help_text:
            cmd += ["--poll", "0"]
        flash = False
        if "--flash-attn" in help_text:
            cmd += ["--flash-attn", "on"]
            flash = True
        if flash and "--cache-type-k" in help_text:
            cmd += ["--cache-type-k", "q8_0"]
        if flash and "--cache-type-v" in help_text:
            cmd += ["--cache-type-v", "q8_0"]
        # Standard: nicht denken (schnelle Antworten). Denken schaltet der
        # Agent pro Anfrage ueber chat_template_kwargs ein.
        if "--reasoning" in help_text:
            cmd += ["--reasoning", "off"]
        budget = int(getattr(self.settings, "local_reasoning_budget", 512) or 0)
        if budget > 0 and "--reasoning-budget" in help_text:
            cmd += ["--reasoning-budget", str(budget)]

        log.info("Starte lokalen Modell-Server: %s (Port %d, ctx=%d, threads=%d, "
                 "gpu-layers=%d, geschaetzter VRAM=%d MiB)",
                 os.path.basename(model.path), port, ctx, threads,
                 gpu_layers, need_mb)
        try:
            log_path = os.path.join(logs_dir(), self._log_name)
            self._log_file = open(log_path, "a", encoding="utf-8", errors="replace")
            self._log_file.write(
                f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} {model.name} =====\n")
            self._log_file.flush()
            self._process = subprocess.Popen(
                cmd,
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                creationflags=_NO_WINDOW,
                cwd=os.path.dirname(exe),
            )
        except Exception as exc:
            log.exception("Lokaler Modell-Server konnte nicht starten: %s", exc)
            self._process = None
            return False

        self._model_path = model.path
        # Startzeit als letzte Nutzung setzen - sonst wuerde der Watchdog
        # einen gerade gestarteten Server sofort wieder beenden.
        self._last_used = time.time()
        self._ensure_watchdog()

        if self._wait_until_ready(timeout):
            log.info("Lokaler Modell-Server bereit (Port %d, %s).", port, model.name)
            return True

        log.error("Lokaler Modell-Server wurde nicht rechtzeitig bereit.")
        self.stop()
        return False

    def _wait_until_ready(self, timeout: float) -> bool:
        deadline = time.time() + max(10.0, timeout)
        url = f"{self.base_url()}/models"
        while time.time() < deadline:
            process = self._process
            if process is None or process.poll() is not None:
                return False
            try:
                import httpx

                response = httpx.get(url, timeout=2.0)
                if response.status_code == 200:
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    @staticmethod
    def _port_busy(port: int) -> bool:
        try:
            import httpx

            with httpx.Client(timeout=1.0) as client:
                client.get(f"http://127.0.0.1:{port}/v1/models")
            return True
        except Exception:
            return False

    @staticmethod
    def _kill_port(port: int) -> None:
        """Alten llama-server auf dem Port beenden (nur dieses Programm)."""
        try:
            import psutil
        except Exception:
            return
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status != psutil.CONN_LISTEN or not conn.laddr:
                continue
            if int(getattr(conn.laddr, "port", 0) or 0) != int(port):
                continue
            pid = int(conn.pid or 0)
            if pid <= 0:
                continue
            # Nur den eigenen Server beenden - nicht fremde Programme, die
            # zufaellig auf diesem Port lauschen (z.B. LM Studio).
            try:
                process = psutil.Process(pid)
                name = (process.name() or "").lower()
            except Exception:
                continue
            if "llama-server" not in name:
                log.warning("Port %d ist von einem anderen Programm belegt "
                            "(PID %s) - bitte Port in den Einstellungen aendern.",
                            port, pid)
                continue
            try:
                process.terminate()
                process.wait(timeout=5)
                log.info("Alter Server auf Port %d beendet (PID %s).", port, pid)
            except Exception:
                pass

    # ------------------------------------------------------------------
    def touch(self) -> None:
        """Aktivitaet melden - verhindert das Abschalten im Leerlauf."""
        self._last_used = time.time()

    def stop(self) -> None:
        with self._lock:
            process = self._process
            self._process = None
            self._model_path = ""
            if process is not None and process.poll() is None:
                log.info("Beende lokalen Modell-Server.")
                try:
                    process.terminate()
                    process.wait(timeout=10)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
            if self._log_file is not None:
                try:
                    self._log_file.close()
                except Exception:
                    pass
                self._log_file = None

    def _ensure_watchdog(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._watchdog, daemon=True, name="jarvis-local-llm-watchdog")
        self._thread.start()

    def _watchdog(self) -> None:
        """Beendet den Server nach Ruhezeit - oder wenn ein Spiel Platz braucht."""
        while True:
            time.sleep(_WATCHDOG_TICK)
            try:
                if not self.is_running():
                    continue
                idle = time.time() - self._last_used
                guard = bool(getattr(self.settings, "local_gaming_guard", True))
                if (guard and self._gpu_baseline_mb is not None
                        and idle >= _GAMING_IDLE_SECONDS):
                    process = self._process
                    current = gpu_other_used_mb(
                        exclude_pid=process.pid if process is not None else None,
                        exclude_pids=[os.getpid()])
                    if (current is not None
                            and current >= self._gpu_baseline_mb + _GAMING_EXTRA_MB):
                        log.info(
                            "Anderes Programm nutzt jetzt die GPU (Spiel?) - "
                            "lokales Modell wird beendet, um VRAM freizugeben.")
                        self.stop()
                        continue
                minutes = int(getattr(self.settings, self._idle_attr, 3) or 0)
                if minutes <= 0:
                    continue
                if idle >= minutes * 60:
                    log.info("Lokaler Modell-Server %.0f min unbenutzt - wird beendet "
                             "(Strom sparen).", idle / 60)
                    self.stop()
            except Exception:
                log.debug("Watchdog-Fehler", exc_info=True)


# ----------------------------------------------------------------------
# Ein gemeinsamer Server fuer die ganze Anwendung (MainWindow, Bild-Tools).
_SERVER: Optional[LocalModelServer] = None
_SERVER_LOCK = threading.Lock()

# Zweiter Server nur fuer Bilder (Screenshots/Fotos), laeuft parallel.
_VISION_SERVER: Optional[LocalModelServer] = None


def get_local_server(settings) -> LocalModelServer:
    global _SERVER
    with _SERVER_LOCK:
        if _SERVER is None:
            _SERVER = LocalModelServer(settings)
        else:
            _SERVER.settings = settings
        return _SERVER


def get_vision_server(settings) -> LocalModelServer:
    """Server fuer das Bild-Modell (Screenshot-/Foto-Fragen)."""
    global _VISION_SERVER
    with _SERVER_LOCK:
        if _VISION_SERVER is None:
            _VISION_SERVER = LocalModelServer(
                settings,
                model_file_attr="local_vision_model_file",
                port_attr="local_vision_port",
                ctx_attr="local_vision_ctx",
                idle_attr="local_vision_idle_minutes",
                log_name="llama-server-vision.log",
                vision=True,
            )
        else:
            _VISION_SERVER.settings = settings
        return _VISION_SERVER


def main_model_supports_vision(settings) -> bool:
    """Kann das Hauptmodell selbst Bilder sehen (VL als Standardmodell)?"""
    model = resolve_model(settings, str(getattr(settings, "local_model_file", "") or ""))
    return bool(model and model.mmproj)


def vision_model_available(settings) -> bool:
    return resolve_vision_model(settings) is not None


def vision_answer(settings, data_url: str, question: str,
                  timeout: float = 180.0) -> str:
    """Bild an das lokale Vision-Modell schicken und Antwort als Text."""
    server = get_vision_server(settings)
    if not server.ensure_ready():
        raise RuntimeError("Bild-Modell konnte nicht gestartet werden")
    from jarvis.ai.lm_studio_client import LMStudioClient

    model_id = server.model_id()
    client = LMStudioClient(
        server.base_url(),
        model_id,
        api_key="",
        timeout=timeout,
        vision_model=model_id,
        ensure_server=server.ensure_ready,
        keepalive=server.touch,
    )
    try:
        return client.chat_vision(data_url, question)
    finally:
        server.touch()


def stop_local_server() -> None:
    """Beide lokalen Server beenden (Haupt- und Bild-Modell)."""
    with _SERVER_LOCK:
        servers = [s for s in (_SERVER, _VISION_SERVER) if s is not None]
    for server in servers:
        server.stop()

