"""Bildschirmaufnahme unter Linux/Wayland (KDE Plasma).

Schneller Weg: KWin-D-Bus ``org.kde.KWin.ScreenShot2`` liefert ein Rohbild
(RGBX) in ~10 ms. Das ist die Grundlage fuer fluessige Streams (MJPEG/WebRTC)
und schnelle Screenshot-Werkzeuge. Faellt KWin aus (andere Desktop-Umgebung),
wird auf ``spectacle`` zurueckgegriffen.
"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile
import threading
import time

from jarvis.utils.logger import log

IS_WAYLAND = (
    bool(os.environ.get("WAYLAND_DISPLAY"))
    or (os.environ.get("XDG_SESSION_TYPE", "") or "").lower() == "wayland"
)

# Ein spectacle-Aufruf dauert auf diesem Rechner etwa 0.7 s. Innerhalb
# dieses Fensters wird das zuletzt gueltige Bild wiederverwendet.
DEFAULT_MAX_AGE = 0.25
# Bei einem kurzen Ausfall darf das letzte Bild weiter dienen, damit ein
# laufender Stream nicht sofort schwarz wird. Fehler werden trotzdem geloggt.
STALE_MAX_AGE = 10.0


class ScreenCaptureError(RuntimeError):
    """Bildschirmaufnahme fehlgeschlagen (deutsche Meldung)."""


_lock = threading.Lock()
_kwin_lock = threading.Lock()
_kwin_iface = None
_kwin_failed_until = 0.0
_cache_png: bytes | None = None
_cache_ts: float = 0.0
_cache_size: tuple[int, int] | None = None


def clear_cache() -> None:
    global _cache_png, _cache_ts, _cache_size
    with _lock:
        _cache_png = None
        _cache_ts = 0.0
        _cache_size = None


def _png_size(data: bytes) -> tuple[int, int] | None:
    """Liest Breite/Hoehe aus dem PNG-Header (ohne vollstaendiges Dekodieren)."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    try:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    except Exception:
        return None


def _get_kwin_iface():
    """Verbindet sich einmalig mit KWin ScreenShot2 (oder None)."""
    global _kwin_iface, _kwin_failed_until
    if _kwin_iface is not None:
        return _kwin_iface
    if time.monotonic() < _kwin_failed_until:
        return None
    try:
        import dbus

        bus = dbus.SessionBus()
        obj = bus.get_object("org.kde.KWin", "/org/kde/KWin/ScreenShot2")
        _kwin_iface = dbus.Interface(obj, "org.kde.KWin.ScreenShot2")
        return _kwin_iface
    except Exception as exc:
        _kwin_failed_until = time.monotonic() + 30.0
        log.debug("KWin ScreenShot2 nicht verfuegbar: %s", exc)
        return None


def capture_rgb_image():
    """Schnelles Workspace-Bild als PIL-RGB (KWin, inkl. Mauszeiger).

    Liest das Rohbild direkt aus dem memfd (ohne zusaetzliche Byte-Kopie) und
    wandelt es in ein eigenstaendiges RGB-Bild um.
    """
    global _kwin_failed_until
    iface = _get_kwin_iface()
    if iface is None:
        raise ScreenCaptureError("KWin ScreenShot2 nicht verfuegbar.")
    try:
        import dbus
        import mmap

        from PIL import Image
    except Exception as exc:
        raise ScreenCaptureError(f"Capture-Bibliothek fehlt: {exc}") from exc
    with _kwin_lock:
        fd = -1
        data = None
        try:
            fd = os.memfd_create("jarvis-screen")
            os.ftruncate(fd, 256 * 1024 * 1024)
            result = iface.CaptureWorkspace(
                {"include-cursor": dbus.Boolean(True)},
                dbus.types.UnixFd(fd),
            )
            width = int(result.get("width", 0))
            height = int(result.get("height", 0))
            stride = int(result.get("stride", 0))
            fmt = int(result.get("format", 0))
            if width <= 0 or height <= 0 or stride < width * 4:
                raise ScreenCaptureError("KWin lieferte ungueltige Bildgroesse.")
            if fmt != 16:  # QImage::Format_RGBX8888
                raise ScreenCaptureError(f"KWin-Bildformat {fmt} nicht unterstuetzt.")
            data = mmap.mmap(fd, stride * height, access=mmap.ACCESS_READ)
            src = Image.frombuffer(
                "RGBX", (width, height), data, "raw", "RGBX", stride, 1
            )
            img = src.convert("RGB")
            del src
            return img
        except ScreenCaptureError:
            raise
        except Exception as exc:
            _kwin_failed_until = time.monotonic() + 10.0
            raise ScreenCaptureError(f"KWin-Aufnahme fehlgeschlagen: {exc}") from exc
        finally:
            if data is not None:
                try:
                    data.close()
                except Exception:
                    pass
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass


def capture_rgb_numpy():
    """Schneller Rohbild-Grab ueber KWin ScreenShot2 als RGB-numpy-Array.

    Enthaelt alle Monitore in der echten Workspace-Anordnung (z. B. untereinander)
    inklusive Mauszeiger. Wirft :class:`ScreenCaptureError`, wenn KWin nicht
    antwortet oder ein unerwartetes Format liefert.
    """
    import numpy as np

    return np.asarray(capture_rgb_image(), dtype=np.uint8)


def _capture_png_spectacle(max_age: float, timeout: float) -> bytes:
    """Langsamer Fallback: spectacle-PNG (mit Cache)."""
    global _cache_png, _cache_ts, _cache_size
    exe = shutil.which("spectacle")
    if not exe:
        raise ScreenCaptureError(
            "Bildschirmaufnahme unter KDE Wayland fehlgeschlagen: "
            "Das Programm 'spectacle' wurde nicht gefunden. "
            "Bitte spectacle installieren."
        )
    with _lock:
        now = time.monotonic()
        if _cache_png is not None and max_age > 0 and (now - _cache_ts) <= max_age:
            return _cache_png

        temp_dir = tempfile.mkdtemp(prefix="jarvis-screen-")
        path = os.path.join(temp_dir, "screen.png")
        try:
            command = [exe, "-b", "-n", "-f", "-o", path]
            # spectacle muss sich mit dem echten Wayland-Display verbinden.
            # Ein geerbtes QT_QPA_PLATFORM=offscreen (Headless-Backend) wuerde
            # die Aufnahme sonst ohne Bild und mit Exit-Code 0 beenden.
            child_env = os.environ.copy()
            child_env.pop("QT_QPA_PLATFORM", None)
            try:
                result = subprocess.run(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=max(1.0, float(timeout)),
                    check=False,
                    env=child_env,
                )
            except subprocess.TimeoutExpired:
                message = (
                    "Bildschirmaufnahme unter KDE Wayland fehlgeschlagen: "
                    f"spectacle hat nicht innerhalb von {timeout:g} s geantwortet."
                )
                if _cache_png is not None and (now - _cache_ts) <= STALE_MAX_AGE:
                    log.warning("%s Nutze letztes Bild (%.1f s alt).",
                                message, now - _cache_ts)
                    return _cache_png
                raise ScreenCaptureError(message) from None
            except OSError as exc:
                message = (
                    "Bildschirmaufnahme unter KDE Wayland fehlgeschlagen: "
                    f"spectacle konnte nicht gestartet werden ({exc})."
                )
                if _cache_png is not None and (now - _cache_ts) <= STALE_MAX_AGE:
                    log.warning("%s Nutze letztes Bild (%.1f s alt).",
                                message, now - _cache_ts)
                    return _cache_png
                raise ScreenCaptureError(message) from exc

            size = 0
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            stderr = (result.stderr or b"").decode("utf-8", "replace").strip()
            if result.returncode != 0 or size <= 0:
                detail = stderr[:200] if stderr else f"Exit-Code {result.returncode}"
                message = (
                    "Bildschirmaufnahme unter KDE Wayland fehlgeschlagen: "
                    f"spectacle hat kein Bild geliefert ({detail})."
                )
                if _cache_png is not None and (now - _cache_ts) <= STALE_MAX_AGE:
                    log.warning("%s Nutze letztes Bild (%.1f s alt).",
                                message, now - _cache_ts)
                    return _cache_png
                raise ScreenCaptureError(message)

            try:
                with open(path, "rb") as fh:
                    data = fh.read()
            except OSError as exc:
                message = (
                    "Bildschirmaufnahme unter KDE Wayland fehlgeschlagen: "
                    f"Bilddatei von spectacle nicht lesbar ({exc})."
                )
                if _cache_png is not None and (now - _cache_ts) <= STALE_MAX_AGE:
                    log.warning("%s Nutze letztes Bild (%.1f s alt).",
                                message, now - _cache_ts)
                    return _cache_png
                raise ScreenCaptureError(message) from exc

            dims = _png_size(data)
            if dims is None or dims[0] <= 0 or dims[1] <= 0:
                message = (
                    "Bildschirmaufnahme unter KDE Wayland fehlgeschlagen: "
                    "spectacle hat kein gueltiges PNG geliefert."
                )
                if _cache_png is not None and (now - _cache_ts) <= STALE_MAX_AGE:
                    log.warning("%s Nutze letztes Bild (%.1f s alt).",
                                message, now - _cache_ts)
                    return _cache_png
                raise ScreenCaptureError(message)

            _cache_png = data
            _cache_ts = time.monotonic()
            _cache_size = dims
            return data
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)


def capture_png_bytes(max_age: float = DEFAULT_MAX_AGE,
                      timeout: float = 5.0) -> bytes:
    """Liefert ein PNG des gesamten Desktops.

    ``max_age``: So lange (Sekunden) darf das gecachte Bild wiederverwendet
    werden. ``0`` erzwingt eine neue Aufnahme. Fehler werden als
    :class:`ScreenCaptureError` mit klarer deutscher Meldung geworfen.
    """
    global _cache_png, _cache_ts, _cache_size
    with _lock:
        now = time.monotonic()
        if _cache_png is not None and max_age > 0 and (now - _cache_ts) <= max_age:
            return _cache_png

    # Schneller Weg: KWin-Rohbild -> PNG (nur einmal kodieren, compress_level=1).
    if IS_WAYLAND or os.environ.get("WAYLAND_DISPLAY"):
        try:
            from PIL import Image

            arr = capture_rgb_numpy()
            img = Image.fromarray(arr, mode="RGB")
            buf = io.BytesIO()
            img.save(buf, format="PNG", compress_level=1)
            data = buf.getvalue()
            with _lock:
                _cache_png = data
                _cache_ts = time.monotonic()
                _cache_size = (img.width, img.height)
            return data
        except Exception as exc:
            log.debug("KWin-Capture fehlgeschlagen, nutze spectacle: %s", exc)

    return _capture_png_spectacle(max_age, timeout)


def cached_png_size() -> tuple[int, int] | None:
    """Groesse des zuletzt erfolgreich aufgenommenen PNG (oder None)."""
    return _cache_size


def capture_png_image():
    """Liefert das aktuelle Bild als PIL-Image (RGB) fuer Werkzeuge."""
    from PIL import Image

    if IS_WAYLAND or os.environ.get("WAYLAND_DISPLAY"):
        try:
            return capture_rgb_image()
        except Exception as exc:
            log.debug("KWin-Bild fehlgeschlagen, nutze PNG-Fallback: %s", exc)
    data = capture_png_bytes()
    with Image.open(io.BytesIO(data)) as shot:
        return shot.convert("RGB")
