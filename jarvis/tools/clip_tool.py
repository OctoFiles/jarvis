"""Clip-Funktion ueber den vorhandenen GPU Screen Recorder (gsr).

Jarvis nimmt NICHT selbst auf und startet keinen zweiten Recorder. Er
loest den bereits laufenden ``gpu-screen-recorder`` im Replay-Modus aus:

* Bevorzugt (wenn der Recorder mit ``-ipc <socket>`` laeuft): ``gsr-cli
  -ipc <socket> save-replay [Sekunden]``. Der Befehl wartet bis die Datei
  gespeichert ist und nennt den Pfad.
* Sonst (aktueller Zustand des Nutzers, kein ``-ipc``): Signal ``SIGUSR1``
  an den Recorder-Prozess (speichert den ganzen Puffer) und danach im
  Ausgabeordner auf die neue Clip-Datei warten. Ohne neue Datei gibt es
  nach einem Timeout eine ehrliche Fehlermeldung.

Datenschutz: Es werden nur Dateinamen/Pfade verarbeitet. Clip-Inhalte
landen nie in Gedaechtnis, Logs oder Cloud. Es wird nichts umbenannt,
verschoben, geloescht oder hochgeladen.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from typing import Any, Dict, List, Optional, Tuple

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

RECORDER_NAME = "gpu-screen-recorder"
FLATPAK_ID = "com.dec05eba.gpu_screen_recorder"
CLIP_EXTENSIONS = (".mp4", ".mkv", ".mov", ".webm", ".flv", ".ts")
POLL_INTERVAL = 0.2
STABLE_SECONDS = 0.4
SAVE_TIMEOUT = max(1.0, float(os.environ.get("JARVIS_CLIP_TIMEOUT", "20") or 20))
GSR_CLI_TIMEOUT = 90.0
MAX_SECONDS = 3600
STATE_FILENAME = "clip_state.json"


# ---------------------------------------------------------------------------
# Zustand (nur Ausgabeordner + letzter Dateiname - keine Inhalte)
# ---------------------------------------------------------------------------
def _state_path() -> str:
    return os.path.join(data_dir(), STATE_FILENAME)


def _load_state() -> Dict[str, str]:
    try:
        with open(_state_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(output_dir: str = "", last_clip: str = "") -> None:
    state = _load_state()
    if output_dir:
        state["output_dir"] = output_dir
    if last_clip:
        state["last_clip"] = os.path.basename(last_clip)
    try:
        os.makedirs(data_dir(), exist_ok=True)
        tmp = _state_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, _state_path())
    except (OSError, TypeError, ValueError):
        pass


# ---------------------------------------------------------------------------
# Recorder-Erkennung (nur lesen: /proc/<pid>/cmdline)
# ---------------------------------------------------------------------------
def _read_cmdline(pid: str) -> List[str]:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            raw = fh.read()
    except OSError:
        return []
    if not raw:
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def parse_recorder_args(args: List[str]) -> Dict[str, Any]:
    """Liest die relevanten Optionen aus der Kommandozeile des Recorders."""
    info: Dict[str, Any] = {
        "replay_seconds": None,
        "output": "",
        "ipc": "",
        "window": "",
        "fps": "",
    }
    i = 0
    while i < len(args):
        arg = str(args[i])
        value = args[i + 1] if i + 1 < len(args) else ""
        if arg == "-r":
            try:
                info["replay_seconds"] = int(str(value).strip())
            except (TypeError, ValueError):
                info["replay_seconds"] = None
            i += 2
            continue
        if arg == "-o":
            info["output"] = value
            i += 2
            continue
        if arg == "-ipc":
            info["ipc"] = value
            i += 2
            continue
        if arg == "-w":
            info["window"] = value
            i += 2
            continue
        if arg == "-f":
            info["fps"] = value
            i += 2
            continue
        i += 1
    if info["output"]:
        info["output"] = os.path.abspath(
            os.path.expanduser(os.path.expandvars(str(info["output"])))
        )
        # Replay-Modus: -o ist ein Ordner. Endet der Pfad auf eine Datei,
        # ist es eine normale Aufnahme - dann nicht als Clip-Ordner nutzen.
        if os.path.isfile(info["output"]):
            info["output"] = ""
    return info


def find_recorder() -> Optional[Dict[str, Any]]:
    """Sucht den laufenden gpu-screen-recorder-Prozess des Nutzers."""
    if not os.path.isdir("/proc"):
        return None
    uid = os.getuid() if hasattr(os, "getuid") else None
    candidates: List[Dict[str, Any]] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return None
    for pid in entries:
        if not pid.isdigit():
            continue
        if uid is not None:
            try:
                if os.stat(f"/proc/{pid}").st_uid != uid:
                    continue
            except OSError:
                continue
        cmd = _read_cmdline(pid)
        if not cmd:
            continue
        exe = os.path.basename(cmd[0])
        if exe != RECORDER_NAME:
            continue
        parsed = parse_recorder_args(cmd[1:])
        parsed.update({
            "pid": int(pid),
            "cmdline": cmd,
            "args": cmd[1:],
        })
        candidates.append(parsed)
    if not candidates:
        return None
    # Replay-Instanz mit Puffer bevorzugen.
    for cand in candidates:
        if cand.get("replay_seconds"):
            return cand
    return candidates[0]


# ---------------------------------------------------------------------------
# gsr-cli (Weg a)
# ---------------------------------------------------------------------------
def gsr_cli_command(ipc_path: str, recorder: Optional[Dict[str, Any]] = None
                    ) -> Optional[List[str]]:
    """Baut den gsr-cli-Aufruf (Host oder Flatpak) fuer den IPC-Socket."""
    if not ipc_path:
        return None
    host = shutil.which("gsr-cli")
    if host:
        return [host]
    if shutil.which("flatpak"):
        cmdline = " ".join((recorder or {}).get("cmdline") or [])
        app_id = FLATPAK_ID if FLATPAK_ID in cmdline else FLATPAK_ID
        return ["flatpak", "run", "--command=gsr-cli", app_id]
    return None


def _run_gsr_cli(cmd: List[str], timeout: float = GSR_CLI_TIMEOUT
                 ) -> Tuple[bool, str]:
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False, "gsr-cli hat nicht rechtzeitig geantwortet (Zeitueberschreitung)."
    except OSError as exc:
        return False, f"gsr-cli konnte nicht gestartet werden: {exc}"
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0:
        detail = err or out or f"Fehlercode {proc.returncode}"
        return False, f"gsr-cli fehlgeschlagen: {detail[:300]}"
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    path = lines[-1] if lines else ""
    if not path:
        return False, "gsr-cli hat keinen Dateipfad zurueckgegeben."
    return True, path


# ---------------------------------------------------------------------------
# Signal-Weg (Weg b)
# ---------------------------------------------------------------------------
def _send_signal(pid: int, sig: int = signal.SIGUSR1) -> Tuple[bool, str]:
    try:
        os.kill(int(pid), sig)
        return True, ""
    except ProcessLookupError:
        return False, "Der Recorder-Prozess laeuft nicht mehr."
    except PermissionError:
        return False, "Keine Berechtigung, den Recorder zu benachrichtigen."
    except OSError as exc:
        return False, f"Signal an den Recorder fehlgeschlagen: {exc}"


def _clip_files(directory: str) -> List[str]:
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    result = []
    for name in names:
        if not name.lower().endswith(CLIP_EXTENSIONS):
            continue
        full = os.path.join(directory, name)
        if os.path.isfile(full):
            result.append(full)
    return result


def _snapshot(directory: str) -> Dict[str, Tuple[int, int]]:
    snap: Dict[str, Tuple[int, int]] = {}
    for path in _clip_files(directory):
        try:
            st = os.stat(path)
        except OSError:
            continue
        snap[path] = (int(st.st_mtime_ns), int(st.st_size))
    return snap


def _wait_new_clip(directory: str, before: Dict[str, Tuple[int, int]],
                   timeout: Optional[float] = None,
                   interval: Optional[float] = None,
                   stable: Optional[float] = None) -> Optional[str]:
    """Wartet auf eine neue/geaenderte Clip-Datei im Ausgabeordner."""
    timeout = SAVE_TIMEOUT if timeout is None else float(timeout)
    interval = POLL_INTERVAL if interval is None else float(interval)
    stable = STABLE_SECONDS if stable is None else float(stable)
    deadline = time.monotonic() + max(0.0, timeout)
    candidate = ""
    candidate_sig: Tuple[int, int] = (-1, -1)
    candidate_since = 0.0
    while True:
        now_mono = time.monotonic()
        current = _snapshot(directory)
        newest_path = ""
        newest_sig: Tuple[int, int] = (-1, -1)
        for path, sig in current.items():
            prev = before.get(path)
            if prev is not None and sig[0] <= prev[0] and sig[1] == prev[1]:
                continue
            if sig[1] <= 0:
                continue
            if newest_path == "" or sig[0] > newest_sig[0]:
                newest_path, newest_sig = path, sig
        if newest_path:
            if newest_path != candidate or newest_sig != candidate_sig:
                candidate = newest_path
                candidate_sig = newest_sig
                candidate_since = now_mono
            elif now_mono - candidate_since >= stable:
                return candidate
        else:
            candidate = ""
            candidate_sig = (-1, -1)
        if now_mono >= deadline:
            if candidate:
                # Datei ist da, aber noch nicht lange genug stabil: sie
                # existiert bereits - als Ergebnis melden statt zu verwerfen.
                return candidate
            return None
        time.sleep(max(0.01, interval))


# ---------------------------------------------------------------------------
# Oeffentliche Aktionen (Tool-Gruppe clip)
# ---------------------------------------------------------------------------
def _newest_clip(directory: str) -> Optional[str]:
    best = ""
    best_mtime = -1.0
    for path in _clip_files(directory):
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        if mtime > best_mtime:
            best_mtime = mtime
            best = path
    return best or None


def _output_dir(recorder: Optional[Dict[str, Any]]) -> str:
    if recorder and recorder.get("output"):
        return str(recorder["output"])
    state = _load_state()
    candidate = str(state.get("output_dir") or "")
    if candidate and os.path.isdir(candidate):
        return candidate
    return ""


def _human_time(ts: float) -> str:
    try:
        return time.strftime("%d.%m.%Y %H:%M", time.localtime(ts))
    except (OSError, ValueError, OverflowError):
        return "?"


def clip_status() -> Tuple[bool, str]:
    """Liest den Recorder-Zustand (nur lesen, Stufe 1)."""
    recorder = find_recorder()
    if recorder is None:
        out = _output_dir(None)
        extra = f" Ausgabeordner: {out}." if out else ""
        return True, ("gpu-screen-recorder laeuft nicht. Es kann kein Clip "
                      "gespeichert werden." + extra)
    seconds = recorder.get("replay_seconds")
    out = _output_dir(recorder) or "unbekannt"
    ipc = recorder.get("ipc") or ""
    mode = "gsr-cli ueber -ipc" if ipc else "Signal SIGUSR1 (kein -ipc)"
    if seconds:
        buffer_text = f"Replay-Puffer aktiv ({seconds} s)"
    else:
        buffer_text = "KEIN Replay-Puffer (-r fehlt)"
    lines = [
        f"gpu-screen-recorder laeuft (PID {recorder.get('pid')}).",
        f"{buffer_text}.",
        f"Ausgabeordner: {out}.",
        f"Steuerung: {mode}.",
    ]
    if ipc:
        lines.append(f"IPC-Socket: {ipc}.")
    return True, "\n".join(lines)


def clip_save(seconds: Any = None) -> Tuple[bool, str]:
    """Loest den vorhandenen Recorder aus und speichert einen Clip (Stufe 2)."""
    sec: Optional[int] = None
    if seconds not in (None, "", 0, "0"):
        try:
            sec = int(seconds)
        except (TypeError, ValueError):
            return False, (f"Ungueltige Sekundenangabe '{seconds}'. "
                           "Bitte eine ganze Zahl zwischen 1 und "
                           f"{MAX_SECONDS} angeben.")
        if sec <= 0 or sec > MAX_SECONDS:
            return False, (f"Sekundenangabe muss zwischen 1 und {MAX_SECONDS} "
                           "liegen.")
    recorder = find_recorder()
    if recorder is None:
        return False, ("Clip nicht gespeichert: gpu-screen-recorder laeuft "
                       "nicht. Bitte den Recorder mit Replay-Puffer starten.")
    if not recorder.get("replay_seconds"):
        return False, ("Clip nicht gespeichert: Der Recorder laeuft nicht im "
                       "Replay-Modus (Puffer nicht aktiv, Option -r fehlt).")
    output_dir = _output_dir(recorder)
    if not output_dir or not os.path.isdir(output_dir):
        return False, ("Clip nicht gespeichert: Ausgabeordner des Recorders "
                       "nicht gefunden.")

    ipc = str(recorder.get("ipc") or "")
    if ipc:
        base_cmd = gsr_cli_command(ipc, recorder)
        if base_cmd is None:
            return False, ("Clip nicht gespeichert: Der Recorder nutzt -ipc, "
                           "aber gsr-cli wurde nicht gefunden.")
        cmd = list(base_cmd) + ["-ipc", ipc, "save-replay"]
        if sec is not None:
            cmd.append(str(sec))
        ok, result = _run_gsr_cli(cmd)
        if not ok:
            return False, f"Clip nicht gespeichert: {result}"
        clip_path = result
        name = os.path.basename(clip_path)
        _save_state(output_dir=output_dir, last_clip=clip_path)
        log.info("Clip gespeichert (gsr-cli): %s", name)
        return True, f"Clip gespeichert: {name} (Ausgabeordner {output_dir})."

    # Weg b: Signal SIGUSR1 speichert den ganzen Replay-Puffer.
    before = _snapshot(output_dir)
    ok, err = _send_signal(int(recorder["pid"]), signal.SIGUSR1)
    if not ok:
        return False, f"Clip nicht gespeichert: {err}"
    new_clip = _wait_new_clip(output_dir, before)
    if not new_clip:
        return False, (
            "Clip nicht gespeichert: Zeitueberschreitung - nach dem Ausloesen "
            f"erschien innerhalb von {int(SAVE_TIMEOUT)} s kein neuer Clip in "
            f"{output_dir}. Puffer nicht aktiv oder Recorder pruefen."
        )
    name = os.path.basename(new_clip)
    _save_state(output_dir=output_dir, last_clip=new_clip)
    log.info("Clip gespeichert (Signal): %s", name)
    buffer = recorder.get("replay_seconds")
    if sec is not None:
        return True, (
            f"Clip gespeichert: {name}. Hinweis: ohne -ipc wird der ganze "
            f"Puffer ({buffer} s) gespeichert, nicht nur {sec} s. Fuer eine "
            "genaue Sekundenangabe den Recorder mit -ipc starten."
        )
    return True, (
        f"Clip gespeichert: {name}"
        + (f" (ganzer Puffer, {buffer} s)." if buffer else ".")
    )


def _resolve_existing_clip(recorder: Optional[Dict[str, Any]],
                           name: str = "") -> Optional[str]:
    output_dir = _output_dir(recorder)
    if not output_dir or not os.path.isdir(output_dir):
        return None
    wanted = os.path.basename(str(name or "").strip())
    if wanted:
        candidate = os.path.join(output_dir, wanted)
        if os.path.isfile(candidate):
            return candidate
    state = _load_state()
    last_name = os.path.basename(str(state.get("last_clip") or ""))
    if last_name:
        candidate = os.path.join(output_dir, last_name)
        if os.path.isfile(candidate):
            # Nur nehmen, wenn es der neueste Clip ist; sonst neuester.
            newest = _newest_clip(output_dir)
            if newest and os.path.getmtime(newest) > os.path.getmtime(candidate):
                return newest
            return candidate
    return _newest_clip(output_dir)


def clip_last() -> Tuple[bool, str]:
    """Nennt den neuesten Clip (nur lesen, Stufe 1)."""
    recorder = find_recorder()
    output_dir = _output_dir(recorder)
    if not output_dir or not os.path.isdir(output_dir):
        return False, "Kein Clip-Ausgabeordner gefunden (Recorder laeuft nicht?)."
    path = _resolve_existing_clip(recorder)
    if not path:
        return False, f"Kein Clip in {output_dir} gefunden."
    try:
        size_mb = os.path.getsize(path) / (1024 * 1024)
        mtime = os.path.getmtime(path)
    except OSError:
        size_mb, mtime = 0.0, 0.0
    return True, (
        f"Neuester Clip: {os.path.basename(path)} "
        f"({size_mb:.1f} MB, {_human_time(mtime)})."
    )


def clip_list(limit: Any = 10) -> Tuple[bool, str]:
    """Listet die letzten Clips im Ausgabeordner (nur lesen, Stufe 1)."""
    try:
        max_items = max(1, min(int(limit or 10), 50))
    except (TypeError, ValueError):
        max_items = 10
    recorder = find_recorder()
    output_dir = _output_dir(recorder)
    if not output_dir or not os.path.isdir(output_dir):
        return False, "Kein Clip-Ausgabeordner gefunden (Recorder laeuft nicht?)."
    rows = []
    for path in _clip_files(output_dir):
        try:
            rows.append((os.path.getmtime(path), path))
        except OSError:
            continue
    if not rows:
        return True, f"Keine Clips in {output_dir}."
    rows.sort(reverse=True)
    lines = [f"Letzte Clips in {output_dir}:"]
    for mtime, path in rows[:max_items]:
        try:
            size_mb = os.path.getsize(path) / (1024 * 1024)
        except OSError:
            size_mb = 0.0
        lines.append(f"- {os.path.basename(path)} "
                     f"({size_mb:.1f} MB, {_human_time(mtime)})")
    return True, "\n".join(lines)


def clip_open(name: Any = "") -> Tuple[bool, str]:
    """Oeffnet den neuesten Clip im Standardplayer (Stufe 2)."""
    recorder = find_recorder()
    path = _resolve_existing_clip(recorder, str(name or ""))
    if not path:
        return False, "Kein Clip zum Oeffnen gefunden."
    try:
        from jarvis.utils import platform_compat

        platform_compat.open_path(path)
    except Exception as exc:
        return False, f"Clip gefunden, aber Oeffnen fehlgeschlagen: {exc}"
    return True, f"Clip geoeffnet: {os.path.basename(path)}."


# ---------------------------------------------------------------------------
# CLI: python main.py --clip [Sekunden]
# ---------------------------------------------------------------------------
def cli_main(argv: Optional[List[str]] = None) -> int:
    """Kommandozeilen-Aufruf (z. B. fuer ein KDE-Tastenkürzel)."""
    args = list(argv if argv is not None else [])
    seconds: Optional[str] = None
    skip_next = False
    for idx, token in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if token == "--clip":
            # Optional die naechste Zahl als Sekundenangabe lesen.
            if idx + 1 < len(args) and str(args[idx + 1]).isdigit():
                seconds = args[idx + 1]
                skip_next = True
            continue
        if token in ("--seconds", "-s") and idx + 1 < len(args):
            seconds = args[idx + 1]
            skip_next = True
            continue
        if token.startswith("--seconds="):
            seconds = token.split("=", 1)[1]
    print("Clip wird gespeichert ...", flush=True)
    try:
        # Sofortiger kurzer Ton (wie im Sprachpfad).
        from jarvis.audio.cues import CuePlayer
        CuePlayer().ack()
    except Exception:
        pass
    try:
        from jarvis.config.settings import Settings
        from jarvis.tools.registry import ToolRegistry

        settings = Settings.load()
        registry = ToolRegistry(settings)
        call_args: Dict[str, Any] = {"action": "save"}
        if seconds is not None:
            call_args["seconds"] = seconds
        ok, message = registry.execute("clip", call_args, source="gui")
    except Exception as exc:
        print(f"Clip nicht gespeichert: {exc}", flush=True)
        return 1
    print(message, flush=True)
    return 0 if ok else 1
