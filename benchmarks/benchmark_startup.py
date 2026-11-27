"""Reproduzierbarer Start-/RAM-Benchmark fuer Jarvis.

Misst in EINEM Prozess die echten Phasen des Startpfads:

    1. Interpreter-Import von PySide6
    2. Import von jarvis.gui.main_window (inkl. Agent, Registry, Tools)
    3. Erzeugung der QApplication
    4. Konstruktion des MainWindow
    5. show() + erste Event-Loop-Runden
    6. Working Set / Private Bytes / Commit / Threads / Handles

Der Benchmark laeuft standardmaessig offscreen und mit einem temporaeren
JARVIS_ROOT, damit weder echte Konfiguration noch echte Daten angefasst
werden. Warmups (Whisper/Piper), Guardian, Web-Bridge, Telegram und
Satelliten-Server sind deaktiviert, damit die Messung den UI-Startpfad
isoliert und reproduzierbar bleibt.

Aufruf (aus dem Projektroot, mit dem Projekt-venv):

    venv\\Scripts\\python.exe benchmarks\\benchmark_startup.py
    venv\\Scripts\\python.exe benchmarks\\benchmark_startup.py --runs 3
    venv\\Scripts\\python.exe benchmarks\\benchmark_startup.py --json out.json

Exitcode 0 = Messung erfolgreich.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

T0 = time.perf_counter()

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Wichtig: VOR jedem jarvis-Import setzen (settings.JARVIS_ROOT wird beim
# Import berechnet).
_TMP_ROOT = tempfile.mkdtemp(prefix="jarvis_bench_")
os.environ["JARVIS_ROOT"] = _TMP_ROOT
os.environ["JARVIS_NO_CONFIG_WRITE"] = "1"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Keine echten Geraete/Netzaktionen aus dem Benchmark.
os.environ.setdefault("JARVIS_BENCH", "1")

HEAVY_MODULES = (
    "cv2",
    "onnxruntime",
    "comtypes",
    "pycaw",
    "httpx",
    "numpy",
    "PIL",
    "psutil",
    "faster_whisper",
    "edge_tts",
    "kokoro_onnx",
    "pyautogui",
    "uiautomation",
)


def _import_quiet_settings(full_ui: bool = False):
    """Settings mit deaktivierten optionalen Diensten (Benchmark-Setup)."""
    from jarvis.config.settings import Settings

    def _load() -> "Settings":
        s = Settings()
        s.wake_word_enabled = False
        s.auto_listen_on_start = False
        s.tts_enabled = False
        s.web_enabled = False
        s.telegram_enabled = False
        s.satellite_enabled = False
        s.resource_watch_enabled = False
        if not full_ui or os.environ.get("JARVIS_BENCH_NO_DYNAMIC_BAR") == "1":
            s.dynamic_bar_enabled = False
        if not full_ui:
            s.hud_enabled = False
            s.idle_animation = False
        if os.environ.get("JARVIS_BENCH_NO_IDLE_ANIM") == "1":
            s.idle_animation = False
        s.widget_mode = False
        s.model_name = ""
        s.api_base_url = ""
        s.api_key = ""
        return s

    Settings.load = staticmethod(_load)
    return Settings


def run_once(idle_seconds: float = 0.0, full_ui: bool = False) -> dict:
    import psutil  # leichtgewichtig, bereits im Projekt-venv

    proc = psutil.Process()
    marks: dict[str, float] = {}

    t = time.perf_counter()
    from PySide6.QtWidgets import QApplication  # noqa: F401

    marks["import_pyside6_ms"] = (time.perf_counter() - t) * 1000

    _import_quiet_settings(full_ui)

    t = time.perf_counter()
    from jarvis.gui import main_window as mw

    marks["import_main_window_ms"] = (time.perf_counter() - t) * 1000
    loaded_after_import = [m for m in HEAVY_MODULES if m in sys.modules]

    # Nur fuer den Benchmark: schwere Modell-Warmups und Guardian-Thread
    # fernhalten. Am Produktivpfad aendert das nichts.
    mw.MainWindow._run_warmups = lambda self: None  # type: ignore[method-assign]
    mw.MainWindow._start_guardian_watch = lambda self: None  # type: ignore[method-assign]

    t = time.perf_counter()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("JarvisBench")
    marks["qapplication_ms"] = (time.perf_counter() - t) * 1000

    t = time.perf_counter()
    window = mw.MainWindow()
    marks["main_window_ctor_ms"] = (time.perf_counter() - t) * 1000

    t = time.perf_counter()
    window.show()
    if os.environ.get("JARVIS_BENCH_ACTIVATE") == "1":
        window.activateWindow()
        window.raise_()
    app.processEvents()
    marks["show_ms"] = (time.perf_counter() - t) * 1000

    t = time.perf_counter()
    for _ in range(10):
        app.processEvents()
        time.sleep(0.05)
    marks["first_events_ms"] = (time.perf_counter() - t) * 1000

    idle: dict = {}
    if idle_seconds > 0:
        before = proc.cpu_times()
        t_idle = time.perf_counter()
        # Bewusst processEvents statt app.exec(): exec() wuerde beim Quit den
        # echten closeEvent-Pfad (os._exit) ausloesen, bevor das Ergebnis
        # geschrieben ist.
        end = t_idle + idle_seconds
        while time.perf_counter() < end:
            app.processEvents()
            time.sleep(0.02)
        wall = max(0.001, time.perf_counter() - t_idle)
        after = proc.cpu_times()
        cpu_s = (after.user + after.system) - (before.user + before.system)
        idle = {
            "seconds": round(wall, 2),
            "cpu_seconds": round(cpu_s, 3),
            "process_cpu_percent": round(cpu_s / wall * 100, 1),
        }

    info = proc.memory_info()
    full = proc.memory_full_info()
    loaded_end = [m for m in HEAVY_MODULES if m in sys.modules]

    result = {
        "phases_ms": {k: round(v, 1) for k, v in marks.items()},
        "to_window_shown_ms": round(sum(
            marks[k] for k in (
                "import_pyside6_ms", "import_main_window_ms",
                "qapplication_ms", "main_window_ctor_ms", "show_ms",
            )
        ), 1),
        "process_total_ms": round((time.perf_counter() - T0) * 1000, 1),
        "memory_mb": {
            "working_set_rss": round(info.rss / 1048576, 1),
            "private_bytes": round(getattr(info, "private", 0) / 1048576, 1),
            "commit_vms": round(info.vms / 1048576, 1),
            "uss": round(getattr(full, "uss", 0) / 1048576, 1),
        },
        "threads": proc.num_threads(),
        "handles": getattr(proc, "num_handles", lambda: None)(),
        "idle": idle,
        "heavy_after_import": loaded_after_import,
        "heavy_after_start": loaded_end,
        "qt_platform": os.environ.get("QT_QPA_PLATFORM"),
        "jarvis_root": os.environ.get("JARVIS_ROOT"),
    }

    # Kein window.close(): der echte closeEvent beendet den Prozess hart
    # (os._exit), bevor der Benchmark sein Ergebnis schreiben kann. Der
    # Benchmark-Prozess wird am Ende von main() selbst beendet.
    del window
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=1,
                        help="Anzahl Laeufe (Median wird ausgegeben)")
    parser.add_argument("--json", default="", help="Ergebnis zusaetzlich als JSON speichern")
    parser.add_argument("--idle-seconds", type=float, default=0.0,
                        help="Nach dem Start so viele Sekunden echtem Event-Loop "
                             "laufen und CPU-Verbrauch messen")
    parser.add_argument("--full-ui", action="store_true",
                        help="Dynamic Bar, HUD und Leerlauf-Animationen anlassen")
    args = parser.parse_args()

    # Mehrere Laeufe brauchen frische Prozesse (Import-Cache!), deshalb
    # startet der Modus --runs>1 sich selbst neu.
    if args.runs > 1:
        import subprocess

        runs = []
        for i in range(args.runs):
            cp = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), "--runs", "1",
                 "--idle-seconds", str(args.idle_seconds)]
                + (["--full-ui"] if args.full_ui else []),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                cwd=str(ROOT), timeout=300,
            )
            line = ""
            for candidate in cp.stdout.splitlines():
                if candidate.startswith("{"):
                    line = candidate
            if cp.returncode != 0 or not line:
                print(cp.stdout)
                print(cp.stderr, file=sys.stderr)
                return 1
            runs.append(json.loads(line))
        keys = ("to_window_shown_ms", "process_total_ms",
                "working_set_rss", "private_bytes", "commit_vms", "threads", "handles")
        summary = {
            "runs": len(runs),
            "median": {k: statistics.median(
                (r["memory_mb"][k] if k in r["memory_mb"] else r[k]) for r in runs
            ) for k in keys},
            "idle_cpu_percent_median": statistics.median(
                r["idle"].get("process_cpu_percent", 0.0) for r in runs
            ) if args.idle_seconds > 0 else None,
            "all": runs,
        }
        if args.json:
            Path(args.json).write_text(json.dumps(summary, indent=2, ensure_ascii=False),
                                       encoding="utf-8")
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return 0

    result = run_once(args.idle_seconds, args.full_ui)
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=2, ensure_ascii=False),
                                   encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    sys.stdout.flush()
    sys.stderr.flush()
    # Daemon-Threads (Verbindungscheck, Presets) nicht auslaufen lassen.
    os._exit(0)


if __name__ == "__main__":
    raise SystemExit(main())
