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

import os
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import List, Optional

from jarvis.config.settings import jarvis_root, logs_dir
from jarvis.utils.logger import log

# Windows: kein schwarzes Konsolenfenster fuer den Serverprozess.
_NO_WINDOW = 0x08000000

STARTUP_TIMEOUT = 240.0
_WATCHDOG_TICK = 20.0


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
        exe = os.path.join(self._runtime_dir(), "llama-server.exe")
        if os.path.isfile(exe):
            return exe
        # Manche Builds entpacken in einen Unterordner.
        root = self._runtime_dir()
        if os.path.isdir(root):
            for folder, _dirs, files in os.walk(root):
                for name in files:
                    if name.lower() == "llama-server.exe":
                        return os.path.join(folder, name)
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
        cmd = [
            exe,
            "--model", model.path,
            "--alias", model.name,
            "--host", "127.0.0.1",
            "--port", str(port),
            "--ctx-size", str(ctx),
            "--n-gpu-layers", str(int(getattr(self.settings, "local_gpu_layers", 99))),
            "--parallel", "1",
            "--no-webui",
            "--jinja",
        ]
        if model.mmproj:
            cmd += ["--mmproj", model.mmproj]

        log.info("Starte lokalen Modell-Server: %s (Port %d)",
                 os.path.basename(model.path), port)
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
            out = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"],
                capture_output=True, text=True, timeout=10,
                creationflags=_NO_WINDOW,
            ).stdout
        except Exception:
            return
        pids = set()
        needle = f":{port}"
        for line in out.splitlines():
            if needle in line and "LISTENING" in line.upper():
                parts = line.split()
                if parts and parts[-1].isdigit():
                    pids.add(parts[-1])
        for pid in pids:
            # Nur den eigenen Server beenden - nicht fremde Programme, die
            # zufaellig auf diesem Port lauschen (z.B. LM Studio).
            try:
                info = subprocess.run(
                    ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                    capture_output=True, text=True, timeout=10,
                    creationflags=_NO_WINDOW,
                ).stdout
            except Exception:
                continue
            if "llama-server" not in info.lower():
                log.warning("Port %d ist von einem anderen Programm belegt "
                            "(PID %s) - bitte Port in den Einstellungen aendern.",
                            port, pid)
                continue
            try:
                subprocess.run(
                    ["taskkill", "/PID", pid, "/F"],
                    capture_output=True, timeout=10, creationflags=_NO_WINDOW,
                )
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
        """Beendet den Server nach der eingestellten Ruhezeit."""
        while True:
            time.sleep(_WATCHDOG_TICK)
            try:
                if not self.is_running():
                    continue
                minutes = int(getattr(self.settings, self._idle_attr, 10) or 0)
                if minutes <= 0:
                    continue
                idle = time.time() - self._last_used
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

