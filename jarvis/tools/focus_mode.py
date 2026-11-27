"""Tactical Gaming & Performance Focus Mode.

Beendet definierbare Hintergrundprozesse, regelt Audio-Verhaeltnisse und
startet eine Temperatur-Wache, die bei Grenzwertueberschreitung warnt.
"""
from __future__ import annotations

import shutil
import subprocess
import time
from typing import Optional

import psutil
from PySide6.QtCore import QObject, QThread, Signal

from jarvis.utils.logger import log

try:
    from pycaw.pycaw import AudioUtilities
    _HAS_PYCAW = True
except Exception:
    _HAS_PYCAW = False

# Standard-Killliste (an dein System anpassen!)
DEFAULT_KILL_LIST = ["discord", "chrome", "epicgameslauncher", "onedrive", "dropbox"]

_GPU_WARN_COOLDOWN = 30.0


class _TempWatch(QThread):
    overheat = Signal(str)

    def __init__(self, limit: int = 83) -> None:
        super().__init__()
        self._limit = limit
        self._nv = None
        self._nvml = None
        self._smi = None
        self._hot = False
        self._last_warn = 0.0
        pynvml_err = None
        try:
            import pynvml
            pynvml.nvmlInit()
            self._nv = pynvml.nvmlDeviceGetHandleByIndex(0)
            self._nvml = pynvml
        except Exception as exc:
            pynvml_err = exc
            self._nv = None
            self._nvml = None
        if self._nv is None:
            try:
                self._smi = shutil.which("nvidia-smi")
            except Exception:
                self._smi = None
        if self._nv is None and not self._smi:
            log.warning(
                "GPU-Temperatur-Wache nicht verfuegbar: weder pynvml (%s) noch "
                "nvidia-smi gefunden - es wird keine Temperatur ueberwacht.",
                pynvml_err,
            )
        self.temp_available = self._nv is not None or bool(self._smi)

    def _read_temp(self) -> Optional[int]:
        if self._nv is not None and self._nvml is not None:
            try:
                return int(self._nvml.nvmlDeviceGetTemperature(
                    self._nv, self._nvml.NVML_TEMPERATURE_GPU))
            except Exception:
                return None
        if not self._smi:
            return None
        try:
            out = subprocess.run(
                [self._smi, "--query-gpu=temperature.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=3,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if out.returncode != 0:
            return None
        lines = [ln.strip() for ln in (out.stdout or "").splitlines() if ln.strip()]
        if not lines:
            return None
        try:
            return int(float(lines[0]))
        except ValueError:
            return None

    def run(self) -> None:
        while not self.isInterruptionRequested():
            t = self._read_temp()
            if t is not None:
                now = time.monotonic()
                if t > self._limit:
                    if not self._hot and (now - self._last_warn) >= _GPU_WARN_COOLDOWN:
                        self._hot = True
                        self._last_warn = now
                        self.overheat.emit(f"GPU ueberhitzt mit {t:.0f} Grad!")
                elif self._hot:
                    self._hot = False
                    self._last_warn = now
            # In kleinen Schritten schlafen, damit requestInterruption()
            # schnell wirkt (msleep(2000) ignoriert es).
            for _ in range(20):
                if self.isInterruptionRequested():
                    break
                self.msleep(100)


_watch: Optional[_TempWatch] = None


class _FocusBridge(QObject):
    """Leitet GPU-Ueberhitzungs-Warnungen in den GUI-Thread weiter."""
    overheat = Signal(str)


_focus_bridge = _FocusBridge()


def _normalize_kill_list(kill_list) -> list:
    if isinstance(kill_list, str):
        names = [n.strip() for n in kill_list.split(",") if n.strip()]
    elif isinstance(kill_list, (list, tuple, set)):
        names = [str(n).strip() for n in kill_list if str(n).strip()]
    else:
        names = []
    if not names:
        names = list(DEFAULT_KILL_LIST)
    return names


def _kill_processes(names: list) -> list:
    wanted = {str(n).lower() for n in names}
    procs = []
    for proc in psutil.process_iter(["name"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if name and name in wanted:
                procs.append(proc)
        except psutil.Error:
            continue
    for proc in procs:
        try:
            proc.terminate()  # sanft
        except psutil.Error:
            continue
    gone, _alive = psutil.wait_procs(procs, timeout=2)
    killed = []
    for proc in gone:
        try:
            name = proc.info.get("name")
            if name:
                killed.append(name)
        except Exception:
            continue
    return killed


def _set_audio_duck(game_app: str = "game") -> str:
    if not _HAS_PYCAW:
        return "pycaw nicht verfuegbar (Audio-Regelung uebersprungen)."
    sessions = AudioUtilities.GetAllSessions()
    for s in sessions:
        try:
            if s.Process and game_app.lower() in s.Process.name().lower():
                s.SimpleAudioVolume.SetMasterVolume(0.6, None)  # Game leiser
        except (psutil.Error, AttributeError, OSError):
            continue
    return "Audio-Profil angewendet (Game geduckt)."


def _stop_watch() -> None:
    global _watch
    watch = _watch
    _watch = None
    if watch is None:
        return
    try:
        watch.requestInterruption()
        watch.quit()
        if not watch.wait(3000):
            # KEIN terminate(): QThread::terminate() ist nicht thread-safe.
            log.warning(
                "Focus-Mode-Thread stoppte nicht innerhalb von 3 s - "
                "laeuft ggf. noch bis zum naechsten Zyklus weiter."
            )
    except RuntimeError:
        pass


def set_focus_mode(enabled: bool, kill_list: list = None, temp_limit: int = 83) -> tuple:
    """Schaltet den Tactical/Focus Mode ein oder aus.

    Returns: (bool, status_text)
    """
    global _watch
    if enabled:
        if _watch is not None and _watch.isRunning():
            return (True, "Focus Mode ist bereits aktiv.")
        if _watch is not None:
            _stop_watch()
        names = _normalize_kill_list(kill_list)
        killed = _kill_processes(names)
        audio = _set_audio_duck()
        watch = _TempWatch(temp_limit)
        watch.overheat.connect(_focus_bridge.overheat)
        _watch = watch
        watch.start()
        note = ("" if watch.temp_available
                else " Temperaturueberwachung nicht verfuegbar (kein pynvml/nvidia-smi).")
        return (True, f"Focus Mode AN. Beendet: {killed}. {audio}{note}")
    _stop_watch()
    return (True, "Focus Mode AUS.")


def get_temp_watch() -> Optional[_TempWatch]:
    """Gibt die laufende Temperatur-Wache zurueck (fuer Signal-Verdrahtung)."""
    return _watch


def get_focus_overheat_signal() -> Signal:
    """Signal (str), das bei GPU-Ueberhitzung im Focus Mode emitten wird."""
    return _focus_bridge.overheat
