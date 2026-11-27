"""Zentrales Logging für Jarvis (Datei unter %APPDATA%/Jarvis/logs).

Rotierend: die Datei waechst nicht unbegrenzt (vorher >50 MB ohne
Rotation, was den Start und die Fehlersuche ausbremst).
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import sys

from jarvis.config.settings import logs_dir

MAX_LOG_BYTES = 5 * 1024 * 1024   # 5 MB pro Datei
LOG_BACKUPS = 3                   # jarvis.log.1 .. .3

# WICHTIG: Ohne das wirft logging.handleError bei jedem Schreibfehler den
# Traceback inklusive Fehlermeldung nach stderr - und scheitert dort wieder,
# weil die Konsole cp1252 ist. Aus einem Einzelfehler wurde so eine Kaskade
# ("During handling of the above exception, another exception occurred"),
# die pro Log-Zeile erneut ausgeloest wurde: CPU-Last ohne Ende.
logging.raiseExceptions = False


def _safe_console(stream):
    """Macht stderr/stdout unempfindlich gegen Encoding-Fehler.

    Die Windows-Konsole kann cp1252; Jarvis loggt aber Emojis und Pfeile
    (⚙, ✅, ➜). Ohne dieses Reconfigure bricht jeder Log-Aufruf ab.
    """
    if stream is None:
        return None
    try:
        stream.reconfigure(errors="backslashreplace")
        return stream
    except Exception:
        pass
    try:
        # Ersatzstrom, der nicht scheitern kann (z.B. devnull).
        return open(os.devnull, "w")
    except Exception:
        return None


class _SafeStreamHandler(logging.StreamHandler):
    """StreamHandler, der bei Schreibfehlern still bleibt statt zu eskalieren."""

    def handleError(self, record):  # noqa: N802
        # Absichtlich leer: die Meldung selbst landet bereits im Logfile.
        # Ein weiterer Versuch hier erzeugt nur die Fehlerkaskade.
        pass

    def emit(self, record):
        try:
            super().emit(record)
        except Exception:
            pass


def setup_logger(name: str = "jarvis") -> logging.Logger:
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    try:
        file_handler = logging.handlers.RotatingFileHandler(
            os.path.join(logs_dir(), "jarvis.log"),
            maxBytes=MAX_LOG_BYTES,
            backupCount=LOG_BACKUPS,
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
    except OSError:
        pass

    console = _safe_console(sys.stderr)
    if console is not None:
        stream_handler = _SafeStreamHandler(console)
        stream_handler.setFormatter(formatter)
        logger.addHandler(stream_handler)
    return logger


log = setup_logger()
