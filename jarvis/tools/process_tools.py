"""Kontrollierte Prozessverwaltung (Windows und Linux).

Ergaenzt die bestehende Werkzeug-Registry um:
- Auflisten/Suchen von Prozessen (PID, CPU, RAM, Status, kritische Markierung)
- Beenden GENAU einer PID nach expliziter Bestaetigung

Sicherheitsregeln:
- Kritische Systemprozesse werden nie beendet.
- Jarvis selbst, seine Elternprozesse und Shell-Prozesse sind geschuetzt.
- Es gibt keinen Kill per Name und keine Kill-Schleife: nur eine konkrete PID.
- ``terminate()`` sendet ein normales Abbruchsignal; kein Force-Kill-Fallback.
"""
from __future__ import annotations

import os
import time
from typing import Dict, List, Optional, Tuple

from jarvis.tools.safety import is_critical_process

# Zusaetzlich zu safety.CRITICAL_PROCESSES: Shell-/Sitzungsprozesse, deren
# Beendigung Windows sichtbar instabil macht. Sie werden in der Liste als
# kritisch markiert und vom Beenden ausgeschlossen.
EXTRA_PROTECTED_PROCESSES = {
    "explorer.exe",
    "taskhostw.exe",
    "sihost.exe",
    "ctfmon.exe",
    "spoolsv.exe",
    "audiodg.exe",
    "lsaiso.exe",
    "memory compression",
    "secure system",
    "system idle process",
    "idle",
    "jarvis.exe",
    "jarvis",
    # Linux: Sitzung/Desktop - ein Kill beendet die grafische Sitzung.
    "kwin_wayland",
    "kwin_x11",
    "plasmashell",
    "ksmserver",
    "gnome-shell",
    "Xorg",
    "Xwayland",
    "dbus-daemon",
    "dbus-broker",
    "systemd-logind",
    "pulseaudio",
    "pipewire",
    "wireplumber",
}

MAX_PROCESSES = 200
MAX_KILL_WAIT_SECONDS = 3.0


def _normalized_name(name: str) -> str:
    return os.path.basename(str(name or "").strip()).casefold().removesuffix(".exe")


def is_protected_process(name: str) -> bool:
    """True, wenn dieser Prozess niemals beendet werden darf."""
    basename = os.path.basename(str(name or "").strip()).casefold()
    stem = basename.removesuffix(".exe")
    if not stem:
        return True
    # is_critical_process erwartet den echten Dateinamen (svchost.exe) ODER
    # den Stamm (system); deshalb hier NICHT vorsaeglich .exe entfernen.
    extra = {n.casefold().removesuffix(".exe") for n in EXTRA_PROTECTED_PROCESSES}
    return is_critical_process(basename) or stem in extra


def _iter_processes():
    """Testbarer Einstiegspunkt fuer psutil.process_iter()."""
    import psutil

    return psutil.process_iter(
        ["pid", "name", "username", "status", "memory_info", "cpu_percent"]
    )


def _read_process(proc) -> Optional[Dict[str, object]]:
    """Liest einen Prozess defensiv; ein gesperrter Prozess wird uebersprungen."""
    try:
        info = getattr(proc, "info", {}) or {}
        pid = int(info.get("pid") or getattr(proc, "pid", 0) or 0)
        if pid <= 0:
            return None
        name = str(info.get("name") or "")
        if not name:
            name = str(proc.name() or "")
        if not name:
            return None
        username = info.get("username")
        if not username:
            try:
                username = proc.username()
            except Exception:
                username = ""
        status = info.get("status")
        if not status:
            try:
                status = proc.status()
            except Exception:
                status = ""
        memory = info.get("memory_info")
        if memory is None:
            try:
                memory = proc.memory_info()
            except Exception:
                memory = None
        rss = int(getattr(memory, "rss", 0) or 0) if memory is not None else 0
        # _collect_processes hat die Messung geprimed und kurz gewartet;
        # dieser zweite Aufruf liefert die tatsaechliche Last im Messfenster.
        try:
            cpu = proc.cpu_percent(None)
        except Exception:
            cpu = info.get("cpu_percent")
        try:
            cpu_value = max(0.0, float(cpu or 0.0))
        except (TypeError, ValueError):
            cpu_value = 0.0
        return {
            "pid": pid,
            "name": name,
            "stem": _normalized_name(name),
            "username": str(username or ""),
            "status": str(status or ""),
            "cpu": cpu_value,
            "ram_mb": rss / (1024 * 1024),
            "critical": is_protected_process(name),
        }
    except Exception:
        # AccessDenied/NoSuchProcess/psutil.Error: Prozess ist nicht lesbar.
        return None


def _collect_processes() -> Optional[List[Dict[str, object]]]:
    """Liest Prozesse mit kurzem CPU-Messabstand statt nur 0.0-Werten."""
    try:
        procs = list(_iter_processes())
        if procs:
            for proc in procs:
                try:
                    proc.cpu_percent(None)  # priming
                except Exception:
                    pass
            time.sleep(0.08)
        rows = []
        for proc in procs:
            row = _read_process(proc)
            if row is not None:
                rows.append(row)
        return rows
    except Exception:
        return None


def _format_row(row: Dict[str, object]) -> str:
    name = str(row["name"])
    if len(name) > 34:
        name = name[:31] + "..."
    username = str(row.get("username") or "")
    if len(username) > 28:
        username = username[:25] + "..."
    marker = "JA" if row.get("critical") else "-"
    line = (
        f"{int(row['pid']):>7}  {name:<34}  "
        f"{float(row['cpu']):>5.1f}  {float(row['ram_mb']):>8.1f}  "
        f"{str(row.get('status') or '-'):<11}  {marker}"
    )
    if username:
        line += f"  {username}"
    return line


def _format_table(rows: List[Dict[str, object]], header: str) -> str:
    lines = [
        header,
        f"{'PID':>7}  {'Name':<34}  {'CPU%':>5}  {'RAM MB':>8}  "
        f"{'Status':<11}  Krit",
    ]
    lines.extend(_format_row(row) for row in rows)
    lines.append(
        "Hinweis: CPU% ist die Last im kurzen Messabstand; ohne Messwert "
        "oder bei Zugriffsfehlern steht 0.0."
    )
    return "\n".join(lines)


def list_processes(query: str = "", limit: int = 50) -> Tuple[bool, str]:
    """Listet laufende Prozesse, optional gefiltert nach Name/PID/User."""
    try:
        limit = max(1, min(int(limit or 50), MAX_PROCESSES))
    except (TypeError, ValueError):
        limit = 50
    rows = _collect_processes()
    if rows is None:
        return False, "Prozessliste nicht verfuegbar (psutil fehlt oder Zugriff verweigert)."

    text = str(query or "").strip().casefold()
    total = len(rows)
    critical = sum(1 for row in rows if row.get("critical"))
    if text:
        rows = [
            row for row in rows
            if text in str(row["name"]).casefold()
            or text in str(row["stem"]).casefold()
            or text == str(row["pid"])
            or text in str(row.get("username") or "").casefold()
        ]
    rows.sort(key=lambda row: (
        -float(row["cpu"]), -float(row["ram_mb"]), str(row["name"]).casefold()
    ))
    shown = rows[:limit]
    scope = f" fuer '{query}'" if text else ""
    header = (
        f"Prozesse{scope}: {len(rows)} Treffer von {total} gesamt "
        f"({critical} kritisch/geschuetzt). Angezeigt: {len(shown)}."
    )
    if not shown:
        return True, header + "\nKein passender Prozess gefunden."
    return True, _format_table(shown, header)


def find_processes(name: str, limit: int = 25) -> Tuple[bool, str]:
    """Sucht Prozesse nach (Teil-)Name und liefert die konkreten PIDs."""
    query = _normalized_name(name)
    if not query:
        return False, "Kein Prozessname angegeben."
    try:
        limit = max(1, min(int(limit or 25), 100))
    except (TypeError, ValueError):
        limit = 25
    rows = _collect_processes()
    if rows is None:
        return False, "Prozesssuche nicht verfuegbar (psutil fehlt oder Zugriff verweigert)."

    matches = [
        row for row in rows
        if row["stem"] == query or query in row["stem"]
    ]
    matches.sort(key=lambda row: (not bool(row.get("critical")), row["stem"], int(row["pid"])))
    if not matches:
        return True, f"Kein laufender Prozess mit '{name}' gefunden."

    shown = matches[:limit]
    header = (
        f"Prozesssuche '{name}': {len(matches)} Treffer. "
        f"Fuer das Beenden ist die eindeutige PID noetig."
    )
    if len(matches) > 1:
        header += " Mehrere gleichnamige Prozesse: bitte die gewuenschte PID waehlen."
    return True, _format_table(shown, header)


def _get_process(pid: int):
    """Testbarer Einstiegspunkt fuer psutil.Process(pid)."""
    import psutil

    return psutil.Process(int(pid))


def _protected_pids() -> set:
    """Jarvis, aktueller Thread-Prozess und alle Elternprozesse schuetzen."""
    pids = {os.getpid()}
    try:
        import psutil

        proc = psutil.Process(os.getpid())
        for _ in range(10):
            parent = proc.ppid()
            if parent <= 0 or parent in pids:
                break
            pids.add(parent)
            proc = psutil.Process(parent)
    except Exception:
        pass
    return pids


def _wait_stopped(proc, timeout: float = MAX_KILL_WAIT_SECONDS) -> bool:
    """Wartet begrenzt auf das Ende; kein Force-Kill als Fallback."""
    try:
        proc.wait(timeout=timeout)
        return True
    except Exception:
        try:
            return not bool(proc.is_running())
        except Exception:
            return False


def kill_process_confirmation(args: dict) -> str:
    """Konkrete Bestaetigung: echten Prozessnamen zur PID aufloesen."""
    data = dict(args or {})
    try:
        pid = int(data.get("pid"))
    except (TypeError, ValueError):
        return "Ungueltige PID. Es wird nichts beendet."
    expected = str(data.get("expected_name") or "").strip()
    if pid <= 4 or pid in _protected_pids():
        return f"PID {pid} ist ein System-/geschuetzter Prozess. Es wird nichts beendet."
    try:
        actual = str(_get_process(pid).name() or "")
    except Exception as exc:
        return (
            f"PID {pid} konnte nicht gelesen werden ({exc}). "
            "Es wird nichts beendet."
        )
    if is_protected_process(actual):
        return (
            f"'{actual}' (PID {pid}) ist ein kritischer/geschuetzter Systemprozess. "
            "Es wird nichts beendet."
        )
    if expected and _normalized_name(expected) != _normalized_name(actual):
        return (
            f"ACHTUNG: PID {pid} gehoert zu '{actual}', nicht zu '{expected}'. "
            "Es wird nichts beendet."
        )
    return f"Prozess '{actual}' (PID {pid}) wirklich beenden?"


def kill_process(pid: int, expected_name: str) -> Tuple[bool, str]:
    """Beendet genau den Prozess mit dieser PID - nur nach Bestaetigung.

    ``expected_name`` verhindert, dass eine falsche/veraltete PID beendet
    wird. Die Bestaetigung nennt PID und erwarteten Namen; der Name wird hier
    noch einmal gegen den echten Prozess geprueft.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False, "Ungueltige PID."
    if pid <= 4:
        return False, f"PID {pid} ist ein Systemprozess und wird niemals beendet."
    if pid in _protected_pids():
        return False, "Dieser Prozess gehoert zu Jarvis oder einem Elternprozess und ist geschuetzt."

    try:
        proc = _get_process(pid)
        actual_name = str(proc.name() or "")
    except Exception as exc:
        return False, f"Prozess mit PID {pid} nicht lesbar oder nicht vorhanden: {exc}"

    expected = _normalized_name(expected_name)
    actual = _normalized_name(actual_name)
    if not expected:
        return False, "Zur Sicherheit muss der erwartete Prozessname mitgegeben werden."
    if expected != actual:
        return False, (
            f"PID {pid} gehoert zu '{actual_name}', nicht zu '{expected_name}'. "
            "Es wurde nichts beendet."
        )
    if is_protected_process(actual_name):
        return False, (
            f"'{actual_name}' (PID {pid}) ist ein kritischer/geschuetzter Systemprozess "
            "und wird niemals beendet."
        )

    try:
        if not proc.is_running():
            return False, f"'{actual_name}' (PID {pid}) laeuft bereits nicht mehr."
    except Exception:
        pass

    try:
        proc.terminate()
    except Exception as exc:
        return False, (
            f"'{actual_name}' (PID {pid}) konnte nicht beendet werden: {exc}. "
            "Es wurde kein Force-Kill versucht."
        )

    if _wait_stopped(proc, MAX_KILL_WAIT_SECONDS):
        return True, f"Prozess '{actual_name}' (PID {pid}) wurde beendet."
    return False, (
        f"'{actual_name}' (PID {pid}) hat das Abbruchsignal erhalten, laeuft aber nach "
        f"{MAX_KILL_WAIT_SECONDS:.0f} s noch. Kein Force-Kill; bitte im Task-Manager pruefen."
    )
