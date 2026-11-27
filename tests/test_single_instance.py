"""Test fuer den Einzelinstanz-Schutz in ``jarvis.main``.

Zwei Jarvis-Instanzen auf denselben Daten wuerden Mikrofon, TTS, Web-Bridge
und Hintergrunddienste doppelt belegen. Der Schutz ist eine QLockFile im
Datenverzeichnis (``JARVIS_ROOT``).

Der Test startet einen Kindprozess, der die Sperre haelt, und prueft dann:

  * eine zweite Sperre wird abgelehnt (``(None, False)``),
  * ``JARVIS_ALLOW_MULTI=1`` umgeht sie (fuer bewusst parallele Laeufe),
  * ``--satellite`` (``JARVIS_SATELLITE=1``) umgeht sie ebenfalls,
  * nach dem Ende des Halters ist die Sperre wieder frei.

Der Dialog wird mit ``notify=False`` unterdrueckt, damit der Test ohne
Klicken laeuft.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

HOLDER = r"""
import os, sys, time
sys.path.insert(0, os.getcwd())
from PySide6.QtCore import QLockFile
from jarvis.config.settings import data_dir
lock = QLockFile(os.path.join(data_dir(), "jarvis.lock"))
if not lock.tryLock(100):
    print("FAIL")
    raise SystemExit(1)
print("LOCKED", flush=True)
time.sleep(30)
"""


def _wait_for_line(proc: subprocess.Popen, timeout: float = 20.0) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = proc.stdout.readline() if proc.stdout else ""
        if line:
            return line.strip()
        if proc.poll() is not None:
            break
        time.sleep(0.05)
    return ""


def main() -> int:
    root = tempfile.mkdtemp(prefix="jarvis_instance_")
    env = os.environ.copy()
    env["JARVIS_ROOT"] = root
    env["QT_QPA_PLATFORM"] = "offscreen"
    for name in ("JARVIS_NO_CONFIG_WRITE", "JARVIS_ALLOW_MULTI", "JARVIS_SATELLITE"):
        env.pop(name, None)

    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER],
        cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
    )
    try:
        assert _wait_for_line(holder) == "LOCKED", "Halter konnte die Sperre nicht setzen"

        os.environ["JARVIS_ROOT"] = root
        for name in ("JARVIS_NO_CONFIG_WRITE", "JARVIS_ALLOW_MULTI", "JARVIS_SATELLITE"):
            os.environ.pop(name, None)

        from jarvis.main import _acquire_instance_lock

        lock, ok = _acquire_instance_lock(None, notify=False)
        assert lock is None and ok is False, "zweite Instanz wurde nicht blockiert"

        os.environ["JARVIS_ALLOW_MULTI"] = "1"
        lock, ok = _acquire_instance_lock(None, notify=False)
        assert lock is None and ok is True, "JARVIS_ALLOW_MULTI umgeht die Sperre nicht"
        del os.environ["JARVIS_ALLOW_MULTI"]

        os.environ["JARVIS_SATELLITE"] = "1"
        lock, ok = _acquire_instance_lock(None, notify=False)
        assert lock is None and ok is True, "Satelliten-Modus wird blockiert"
        del os.environ["JARVIS_SATELLITE"]
    finally:
        holder.kill()
        holder.wait(timeout=10)

    time.sleep(0.5)
    lock, ok = _acquire_instance_lock(None, notify=False)
    assert ok is True and lock is not None, "Sperre bleibt nach dem Ende des Halters bestehen"
    lock.unlock()

    print("SINGLE INSTANCE TEST OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
