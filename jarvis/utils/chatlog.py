"""Gemeinsames Chat-Protokoll: Eine Zeile pro Ereignis, eine Datei pro Tag.

Wird vom Chat-Widget (Gespraech), von Tools (Screenshots) und von der GUI
(Tool-Fehler wie 'App konnte nicht geoeffnet werden') beschrieben. Dateien
liegen unter <Jarvis>/data/chat_verlauf/JJJJ-MM-TT.txt.
"""
from __future__ import annotations

import os
import threading
from datetime import datetime

from jarvis.config.settings import data_dir
from jarvis.utils.logger import log

_LOCK = threading.Lock()
_DIR: str = ""


def _history_dir() -> str:
    global _DIR
    if not _DIR:
        try:
            _DIR = os.path.join(data_dir(), "chat_verlauf")
            os.makedirs(_DIR, exist_ok=True)
        except Exception:
            log.exception("Chat-Verlauf-Ordner konnte nicht angelegt werden: %s", _DIR)
            try:
                os.makedirs(_DIR, exist_ok=True)
            except Exception:
                log.exception("Chat-Verlauf-Ordner erneut fehlgeschlagen: %s", _DIR)
    return _DIR


def log_event(who: str, text: str) -> None:
    """Haengt eine protokollierte Zeile '[HH:MM:SS] WER: TEXT' an."""
    folder = _history_dir()
    clean = str(text or "").strip()
    if not folder or not clean:
        return
    clean = " ".join(clean.splitlines())
    try:
        now = datetime.now()
        filename = os.path.join(folder, f"{now:%Y-%m-%d}.txt")
        line = f"[{now:%H:%M:%S}] {who}: {clean}\n"
        with _LOCK:
            with open(filename, "a", encoding="utf-8") as fh:
                fh.write(line)
    except Exception:
        log.exception("Chat-Protokoll konnte nicht geschrieben werden")
