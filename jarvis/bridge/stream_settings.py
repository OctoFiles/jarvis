"""Einstellungen fuer alle Streams (FPS, Aufloesung, JPEG-Qualitaet).

Eine kleine, thread-sichere Ablage mit festen Grenzen. Die Werte gelten
fuer:
- PC-Bildschirm an Handy (screen_*): WebRTC-Track, MJPEG-Fallback, Einzelbild
- Handy-Kamera an PC (phone_cam_*): Aufnahme in der Web-Oberflaeche
- Handy-Bildschirm an PC (phone_screen_*): native Freigabe auf dem Handy

Gespeichert wird in ``JarvisData/data/stream-settings.json`` (nicht in der
config.json). Mit ``JARVIS_NO_CONFIG_WRITE`` bleibt alles nur im Speicher.
"""
from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict

# Schluessel: (Default, Min, Max)
SPEC: Dict[str, tuple[int, int, int]] = {
    "screen_width": (1280, 320, 3840),
    "screen_fps": (15, 1, 30),
    "screen_quality": (70, 20, 95),
    "phone_cam_fps": (10, 1, 30),
    "phone_cam_width": (640, 320, 1920),
    "phone_cam_quality": (60, 20, 95),
    "phone_screen_fps": (5, 1, 30),
    "phone_screen_width": (720, 320, 1920),
    "phone_screen_quality": (60, 20, 95),
}

DEFAULTS: Dict[str, int] = {k: v[0] for k, v in SPEC.items()}

FILE_NAME = "stream-settings.json"


def clamp_value(key: str, value: Any) -> int:
    """Wandelt einen Wert in eine ganze Zahl im erlaubten Bereich um."""
    default, low, high = SPEC[key]
    if isinstance(value, bool) or value is None:
        return default
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


class StreamSettings:
    """Thread-sichere Stream-Einstellungen mit JSON-Ablage."""

    def __init__(self, path: str | None = None) -> None:
        self._lock = threading.RLock()
        self._values: Dict[str, int] = dict(DEFAULTS)
        if path is None:
            from jarvis.config.settings import data_dir

            path = os.path.join(data_dir(), FILE_NAME)
        self._path = path
        self._load()

    # ------------------------------------------------------------------
    # Laden / Speichern
    # ------------------------------------------------------------------
    def _load(self) -> None:
        try:
            with open(self._path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            return
        if not isinstance(raw, dict):
            return
        with self._lock:
            for key in SPEC:
                if key in raw:
                    self._values[key] = clamp_value(key, raw[key])

    def _save_locked(self) -> None:
        if os.environ.get("JARVIS_NO_CONFIG_WRITE"):
            return
        try:
            folder = os.path.dirname(self._path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self._values, fh, indent=2, sort_keys=True)
            os.replace(tmp, self._path)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Zugriff
    # ------------------------------------------------------------------
    def all(self) -> Dict[str, int]:
        with self._lock:
            return dict(self._values)

    def get(self, key: str) -> int:
        with self._lock:
            return self._values[key]

    def update(self, data: Any) -> Dict[str, int]:
        """Teil-Update; unbekannte Schluessel werden ignoriert, Werte begrenzt."""
        if isinstance(data, dict) and isinstance(data.get("settings"), dict):
            data = data["settings"]
        if not isinstance(data, dict):
            return self.all()
        changed = False
        with self._lock:
            for key in SPEC:
                if key not in data:
                    continue
                new_value = clamp_value(key, data[key])
                if new_value != self._values[key]:
                    self._values[key] = new_value
                    changed = True
            if changed:
                self._save_locked()
            return dict(self._values)
