"""Hardware-Kennwerte, die psutil allein nicht liefert.

psutil kennt CPU-Last, RAM und Datentraeger - aber keinen Prozessornamen,
keine Grafikkarte und keine GPU-Auslastung. Genau diese Werte sammelt
dieses Modul an einer Stelle, damit ``system_tools.system_info()`` und die
Oberflaeche denselben, vollstaendigen Stand zeigen.

Reihenfolge der GPU-Abfrage: NVML (schnell, live) -> ``nvidia-smi`` ->
Kartenamen (Windows: CIM, Linux: ``lspci``). Faellt alles aus, bleibt die
Liste leer - der Aufrufer entscheidet, ob er die Zeile weglaesst.

Alle Abfragen sind so gebaut, dass ein Fehler nur "kein Wert" bedeutet und
niemals eine Ausnahme nach aussen dringt: Hardware-Abfragen laufen auch auf
Rechnern ohne NVIDIA-Karte.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass

from jarvis.utils import platform_compat

# Windows: kein Konsolenfenster fuer Hilfsprozesse aufblitzen lassen.
# Linux: 0 (subprocess erlaubt creationflags nur auf Windows).
_NO_WINDOW = platform_compat.NO_WINDOW

# Alles, was sich waehrend einer Sitzung nicht aendert, wird einmal gelesen.
_CACHE: dict[str, object] = {}


@dataclass
class GpuInfo:
    """Eine Grafikkarte mit den Kennwerten, die gerade verfuegbar sind."""

    name: str
    util: int | None = None          # Auslastung in Prozent
    mem_used_mb: int | None = None   # belegter VRAM
    mem_total_mb: int | None = None  # gesamter VRAM
    temp_c: int | None = None        # Temperatur in Grad Celsius


# ---------------------------------------------------------------------------
# CPU
# ---------------------------------------------------------------------------
def cpu_name() -> str:
    """Echter Prozessorname (z. B. 'AMD Ryzen 7 5800X 8-Core Processor').

    ``platform.processor()`` liefert unter Windows nur 'AMD64 Family ...'.
    Der Klartext-Name steht in der Registry und wird einmal gelesen.
    """
    cached = _CACHE.get("cpu_name")
    if isinstance(cached, str) and cached:
        return cached
    name = ""
    if platform_compat.IS_LINUX:
        # /proc/cpuinfo: "model name" (x86) bzw. "Model"/"Hardware" (ARM).
        # Wichtig: "model" NICHT vor "model name" pruefen - AMD listet
        # "model : 113" vor dem Klartextnamen.
        wanted = ("model name", "hardware", "cpu model", "processor")
        try:
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    key = line.split(":", 1)[0].strip().lower()
                    if key not in wanted:
                        continue
                    name = line.split(":", 1)[-1].strip()
                    if name and not name.isdigit():
                        break
                    name = ""
        except OSError:
            name = ""
    else:
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                name = str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except Exception:
            name = ""
    if not name:
        import platform

        name = platform.processor() or "unbekannt"
    # Mehrfache Leerzeichen aus der Registry zusammenziehen.
    name = " ".join(name.split())
    _CACHE["cpu_name"] = name
    return name


# ---------------------------------------------------------------------------
# GPU
# ---------------------------------------------------------------------------
def gpus() -> list[GpuInfo]:
    """Alle Grafikkarten mit aktuellen Kennwerten (leer, wenn nicht lesbar)."""
    cards = _gpus_nvml()
    if not cards:
        cards = _gpus_smi()
    if not cards:
        cards = [GpuInfo(name) for name in gpu_names()]
    return cards


def gpu_names() -> list[str]:
    """Nur die Namen - gecacht, weil die CIM-Abfrage spuerbar dauert."""
    cached = _CACHE.get("gpu_names")
    if isinstance(cached, list):
        return list(cached)
    names = _names_cim()
    if names:
        _CACHE["gpu_names"] = names
    return names


def _gpus_nvml() -> list[GpuInfo]:
    try:
        import pynvml
    except Exception:
        return []
    try:
        pynvml.nvmlInit()
        count = pynvml.nvmlDeviceGetCount()
    except Exception:
        return []

    cards: list[GpuInfo] = []
    for index in range(count):
        try:
            handle = pynvml.nvmlDeviceGetHandleByIndex(index)
            name = pynvml.nvmlDeviceGetName(handle)
            if isinstance(name, bytes):
                name = name.decode("utf-8", "replace")
            card = GpuInfo(str(name))
            try:
                card.util = int(pynvml.nvmlDeviceGetUtilizationRates(handle).gpu)
            except Exception:
                pass
            try:
                mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
                card.mem_used_mb = int(mem.used // (1024 ** 2))
                card.mem_total_mb = int(mem.total // (1024 ** 2))
            except Exception:
                pass
            try:
                card.temp_c = int(pynvml.nvmlDeviceGetTemperature(
                    handle, pynvml.NVML_TEMPERATURE_GPU))
            except Exception:
                pass
            cards.append(card)
        except Exception:
            continue
    # Nicht herunterfahren: der Fokus-Modus haelt parallel einen Handle.
    return cards


def _gpus_smi() -> list[GpuInfo]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    query = "name,utilization.gpu,memory.used,memory.total,temperature.gpu"
    try:
        proc = subprocess.run(
            [exe, f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4,
            creationflags=_NO_WINDOW,
        )
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    cards: list[GpuInfo] = []
    for line in proc.stdout.splitlines():
        fields = [part.strip() for part in line.split(",")]
        if not fields or not fields[0]:
            continue
        card = GpuInfo(fields[0])
        if len(fields) > 1 and fields[1].isdigit():
            card.util = int(fields[1])
        if len(fields) > 3 and fields[2].isdigit() and fields[3].isdigit():
            card.mem_used_mb, card.mem_total_mb = int(fields[2]), int(fields[3])
        if len(fields) > 4 and fields[4].isdigit():
            card.temp_c = int(fields[4])
        cards.append(card)
    return cards


def _names_lspci() -> list[str]:
    """Kartennamen unter Linux ueber lspci (auch ohne NVIDIA-Treiber)."""
    exe = shutil.which("lspci")
    if not exe:
        return []
    try:
        proc = subprocess.run([exe, "-mm"], capture_output=True, text=True,
                              timeout=6, check=False)
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    names: list[str] = []
    for line in proc.stdout.splitlines():
        lowered = line.lower()
        if not any(kind in lowered for kind in ("vga compatible", "3d controller",
                                                "display controller")):
            continue
        fields = line.split('"')
        # lspci -mm: "Slot" "Klasse" "Hersteller" "Geraet" ...
        vendor = fields[3] if len(fields) > 3 else ""
        device = fields[5] if len(fields) > 5 else ""
        name = " ".join(part for part in (vendor, device) if part).strip()
        if name and name not in names:
            names.append(name)
    return names


def _names_cim() -> list[str]:
    """Namen ueber Windows-CIM (auch ohne NVIDIA-Treiber, z. B. AMD/Intel)."""
    if platform_compat.IS_LINUX:
        return _names_lspci()
    script = ("Get-CimInstance Win32_VideoController | "
              "ForEach-Object { $_.Name }")
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, timeout=6,
            creationflags=_NO_WINDOW,
        )
    except Exception:
        return []
    if proc.returncode != 0:
        return []
    names = []
    for line in proc.stdout.splitlines():
        clean = " ".join(line.split())
        if clean and clean not in names:
            names.append(clean)
    return names


# ---------------------------------------------------------------------------
# Datentraeger
# ---------------------------------------------------------------------------
def drives() -> list[tuple[str, float, float, float]]:
    """Feste Laufwerke als (Laufwerk, belegt GB, frei GB, gesamt GB)."""
    try:
        import psutil
    except Exception:
        return []
    result: list[tuple[str, float, float, float]] = []
    try:
        parts = psutil.disk_partitions(all=False)
    except Exception:
        return []
    for part in parts:
        if "cdrom" in part.opts or not part.fstype:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except Exception:
            continue
        gb = 1024 ** 3
        if platform_compat.IS_LINUX:
            # Linux: Mountpoint ist die verstaendliche Bezeichnung ("/", "/home").
            label = part.mountpoint
        else:
            # "C:\\" -> "C", damit die Anzeige nicht "C::" ergibt.
            label = part.device.rstrip("\\").rstrip(":") or part.mountpoint
        result.append((label, usage.used / gb, usage.free / gb, usage.total / gb))
    return result


def cpu_temperature() -> float | None:
    """CPU-Temperatur, wenn das System sie hergibt (Windows meist nicht)."""
    try:
        import psutil

        sensors = getattr(psutil, "sensors_temperatures", None)
        if sensors is None:
            return None
        data = sensors() or {}

        def _pick(entries) -> float | None:
            for entry in entries or []:
                current = getattr(entry, "current", None)
                if current:
                    return float(current)
            return None

        # Linux liefert mehrere Sensoren: zuerst die echten CPU-Fuehler
        # (AMD k10temp/zenpower, Intel coretemp), nicht z.B. die NVMe-Platte.
        preferred = ("k10temp", "zenpower", "coretemp", "cpu_thermal",
                     "cpu-thermal", "soc_thermal")
        skip = ("nvme", "iwlwifi", "amdgpu", "nouveau", "nvidia")
        ordered = [key for key in preferred if key in data]
        ordered += [key for key in data
                    if key not in preferred and key not in skip
                    and not any(token in key.lower() for token in skip)]
        for key in ordered:
            value = _pick(data.get(key))
            if value is not None:
                return value
    except Exception:
        return None
    return None
