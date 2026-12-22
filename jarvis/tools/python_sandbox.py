"""Schritt 10: Sandboxed Python (Tool ``python``).

Fuehrt kurzen Python-Code in einem getrennten Prozess mit reduzierten Rechten
aus:

* eigener Prozess mit ``-I -S`` (isolierte Umgebung, kein site-packages),
* eigenes temporaeres Arbeitsverzeichnis, das danach geloescht wird,
* minimale Umgebungsvariablen (keine Geheimnisse/API-Keys),
* Ressourcenlimits (CPU, Speicher, Dateigroesse, Dateideskriptoren),
* harte Zeitgrenze im Elternprozess (Prozessgruppe wird beendet),
* Audit-Hook + eingeschraenkte Builtins/Imports: kein Netzwerk, keine
  Subprozesse, kein Zugriff auf Dateien ausserhalb des Temp-Ordners oder der
  Python-Standardbibliothek (nur lesend), Schreibzugriff nur im Temp-Ordner.

Das ist eine mehrschichtige Absicherung fuer kleine Rechen-/Logikaufgaben,
keine vollstaendige OS-Sandbox. Das Tool ist Stufe 3 und verlangt immer eine
Bestaetigung.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from typing import Tuple

MAX_CODE_CHARS = 20000
DEFAULT_TIMEOUT = 5.0
MAX_TIMEOUT = 30.0
MAX_OUTPUT_CHARS = 6000
SANDBOX_MEMORY_BYTES = 256 * 1024 * 1024
SANDBOX_FILE_BYTES = 5 * 1024 * 1024
_RESULT_MARKER = "__JARVIS_SANDBOX_RESULT__"

_RUNNER = r'''
import builtins as _b
import contextlib as _ctx
import io as _io
import json as _json
import os as _os
import sys as _sys
import traceback as _tb

_payload = _json.loads(_sys.stdin.read() or "{}")
_code = str(_payload.get("code") or "")
_workdir = _os.path.realpath(str(_payload.get("workdir") or "."))
_cpu = int(_payload.get("cpu") or 5)
_os.chdir(_workdir)
try:
    import resource as _resource
    _resource.setrlimit(_resource.RLIMIT_CPU, (_cpu, _cpu + 1))
    _resource.setrlimit(_resource.RLIMIT_AS, (256 * 1024 * 1024, 256 * 1024 * 1024))
    _resource.setrlimit(_resource.RLIMIT_FSIZE, (5 * 1024 * 1024, 5 * 1024 * 1024))
    _resource.setrlimit(_resource.RLIMIT_CORE, (0, 0))
    _resource.setrlimit(_resource.RLIMIT_NOFILE, (64, 64))
except Exception:
    pass

_stdlib_roots = []
for _p in list(_sys.path):
    try:
        if _p and _os.path.exists(_p):
            _stdlib_roots.append(_os.path.realpath(_p))
    except Exception:
        pass
for _cand in (_os.path.dirname(_os.__file__),):
    try:
        if _cand and _os.path.exists(_cand):
            _stdlib_roots.append(_os.path.realpath(_cand))
    except Exception:
        pass
_dev_ok = {_os.path.realpath(p) for p in ("/dev/null", "/dev/urandom", "/dev/random") if _os.path.exists(p)}


def _inside_workdir(path):
    try:
        real = _os.path.realpath(path)
        return real == _workdir or real.startswith(_workdir + _os.sep)
    except Exception:
        return False


def _inside_stdlib(path):
    try:
        real = _os.path.realpath(path)
    except Exception:
        return False
    if real in _dev_ok:
        return True
    for root in _stdlib_roots:
        if real == root or real.startswith(root + _os.sep):
            return True
    return False


def _check_path(value, write=False):
    if isinstance(value, int):
        return
    try:
        path = _os.fspath(value)
    except Exception:
        return
    if isinstance(path, bytes):
        try:
            path = path.decode("utf-8", "replace")
        except Exception:
            raise PermissionError("Sandbox: ungueltiger Pfad")
    if write:
        if not _inside_workdir(path):
            raise PermissionError("Sandbox: Schreiben ausserhalb des Temp-Ordners verweigert")
    else:
        if not (_inside_workdir(path) or _inside_stdlib(path)):
            raise PermissionError("Sandbox: Lesen ausserhalb des Temp-Ordners verweigert")


def _audit(event, args):
    if event == "open":
        try:
            path, mode, flags = args[0], args[1], args[2]
        except Exception:
            return
        mode_text = str(mode or "")
        write = any(ch in mode_text for ch in "wax+")
        try:
            if not write and isinstance(flags, int):
                write = bool(flags & (_os.O_WRONLY | _os.O_RDWR | _os.O_CREAT | _os.O_APPEND | _os.O_TRUNC))
        except Exception:
            pass
        _check_path(path, write=write)
    elif event in ("os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.chown",
                   "os.truncate", "os.utime", "os.listdir", "os.scandir"):
        for arg in args[:2]:
            _check_path(arg, write=event not in ("os.listdir", "os.scandir"))
    elif event in ("os.rename", "os.replace", "os.symlink", "os.link"):
        for arg in args[:2]:
            _check_path(arg, write=True)
    elif event in ("subprocess.Popen", "os.system", "os.exec", "os.fork",
                   "os.posix_spawn", "os.spawn", "os.putenv", "os.unsetenv"):
        raise PermissionError("Sandbox: Aktion nicht erlaubt")
    elif event in ("socket.connect", "socket.bind", "socket.getaddrinfo",
                   "socket.gethostbyname", "socket.sendto", "socket.sendmsg"):
        raise PermissionError("Sandbox: Netzwerk nicht erlaubt")
    elif event in ("ctypes.dlopen", "ctypes.dlsym", "ctypes.call_function"):
        raise PermissionError("Sandbox: ctypes nicht erlaubt")
    elif event in ("sys.addaudithook", "sys.settrace", "sys.setprofile"):
        raise PermissionError("Sandbox: Debug-/Hook-Zugriff nicht erlaubt")


_SAFE_MODULES = {
    "math", "cmath", "statistics", "json", "re", "datetime", "time", "random",
    "string", "textwrap", "csv", "io", "base64", "hashlib", "uuid", "decimal",
    "fractions", "collections", "itertools", "functools", "operator",
    "unicodedata", "calendar", "copy", "bisect", "heapq", "array", "struct",
    "typing", "dataclasses", "enum", "abc", "numbers",
}


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = str(name or "").split(".")[0]
    if level != 0 or root not in _SAFE_MODULES:
        raise ImportError("Sandbox: Modul '%s' ist nicht erlaubt" % name)
    return _b.__import__(name, globals, locals, fromlist, level)


def _safe_open(file, mode="r", *args, **kwargs):
    return _b.open(file, mode, *args, **kwargs)


_SAFE_NAMES = (
    "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes",
    "callable", "chr", "complex", "dict", "divmod", "enumerate", "filter",
    "float", "format", "frozenset", "hash", "hex", "id", "int", "isinstance",
    "issubclass", "iter", "len", "list", "map", "max", "min", "next", "object",
    "oct", "ord", "pow", "print", "range", "repr", "reversed", "round", "set",
    "slice", "sorted", "str", "sum", "super", "tuple", "type", "zip",
    "getattr", "hasattr", "setattr", "delattr", "classmethod", "staticmethod",
    "property", "__build_class__", "vars", "dir",
    "Exception", "ValueError", "TypeError", "KeyError", "IndexError",
    "ZeroDivisionError", "RuntimeError", "ArithmeticError", "AssertionError",
    "StopIteration", "ImportError", "OSError", "LookupError", "NotImplementedError",
    "NameError", "AttributeError", "OverflowError", "MemoryError", "SystemExit",
)
_safe_builtins = {name: getattr(_b, name) for name in _SAFE_NAMES if hasattr(_b, name)}
_safe_builtins["__import__"] = _safe_import
_safe_builtins["open"] = _safe_open
_safe_globals = {"__builtins__": _safe_builtins, "__name__": "__main__"}

_sys.addaudithook(_audit)
_out = _io.StringIO()
_err = _io.StringIO()
_status = {"ok": True, "stdout": "", "stderr": "", "error": ""}
try:
    with _ctx.redirect_stdout(_out), _ctx.redirect_stderr(_err):
        exec(compile(_code, "<sandbox>", "exec"), _safe_globals, _safe_globals)
except BaseException as _exc:
    _status["ok"] = False
    _status["error"] = "%s: %s" % (type(_exc).__name__, _exc)
    try:
        with _ctx.redirect_stderr(_err):
            _tb.print_exc()
    except Exception:
        pass
_status["stdout"] = _out.getvalue()
_status["stderr"] = _err.getvalue()
try:
    _sys.stdout.write("__JARVIS_SANDBOX_RESULT__" + _json.dumps(_status, ensure_ascii=False))
    _sys.stdout.flush()
except Exception:
    pass
'''


def _truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n[... gekuerzt]"


def run_python(code: str, timeout: float = DEFAULT_TIMEOUT) -> Tuple[bool, str]:
    """Fuehrt Python-Code sandboxed aus (Tool-Vertrag ``(ok, text)``)."""
    source = str(code or "")
    if not source.strip():
        return False, "Kein Python-Code angegeben."
    if len(source) > MAX_CODE_CHARS:
        return False, (f"Python-Code ist zu lang ({len(source)} Zeichen). "
                       f"Maximal {MAX_CODE_CHARS} Zeichen erlaubt.")
    try:
        timeout_value = float(timeout)
    except (TypeError, ValueError):
        return False, "Argument 'timeout' muss eine Zahl in Sekunden sein."
    if timeout_value <= 0:
        return False, "Argument 'timeout' muss groesser als 0 sein."
    timeout_value = min(timeout_value, MAX_TIMEOUT)

    workdir = tempfile.mkdtemp(prefix="jarvis_py_sandbox_")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": workdir,
        "TMPDIR": workdir,
        "TEMP": workdir,
        "TMP": workdir,
        "PYTHONIOENCODING": "utf-8",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    payload = json.dumps({"code": source, "workdir": workdir,
                          "cpu": max(1, int(timeout_value) + 1)})
    proc = None
    try:
        proc = subprocess.Popen(
            [sys.executable, "-I", "-S", "-c", _RUNNER],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            cwd=workdir, env=env, start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(payload, timeout=timeout_value)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                stdout, stderr = proc.communicate(timeout=2)
            except Exception:
                stdout, stderr = "", ""
            return False, (f"Zeitlimit von {timeout_value:g} s ueberschritten - "
                           "Sandbox-Prozess wurde beendet.")
        marker_at = (stdout or "").rfind(_RESULT_MARKER)
        if marker_at < 0:
            detail = _truncate((stderr or stdout or "").strip(), 1500)
            return False, ("Sandbox-Prozess endete ohne Ergebnis"
                           + (f": {detail}" if detail else ".")
                           + f" (Exit-Code {proc.returncode}).")
        try:
            result = json.loads(stdout[marker_at + len(_RESULT_MARKER):].strip())
        except ValueError:
            return False, "Sandbox-Ergebnis konnte nicht gelesen werden."
        out_text = _truncate(str(result.get("stdout") or ""))
        err_text = _truncate(str(result.get("stderr") or ""))
        if result.get("ok"):
            parts = ["Python-Sandbox: OK"]
            parts.append(out_text if out_text.strip() else "(keine Ausgabe)")
            if err_text.strip():
                parts.append("Hinweise/Stderr:\n" + err_text)
            return True, "\n".join(parts)
        parts = [f"Python-Sandbox: Fehler - {result.get('error') or 'unbekannt'}"]
        if out_text.strip():
            parts.append("Ausgabe:\n" + out_text)
        if err_text.strip():
            parts.append("Details:\n" + err_text)
        return False, "\n".join(parts)
    except Exception as exc:  # noqa: BLE001
        return False, f"Python-Sandbox konnte nicht gestartet werden: {exc}"
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(workdir, ignore_errors=True)
