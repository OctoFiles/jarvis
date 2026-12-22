"""WebRTC-Bildschirm-Stream (Echtzeit, H.264/VP8) fuer Jarvis.

Ersetzt den langsameren MJPEG-Polling-Stream: mss greift den Bildschirm
sehr schnell ab, aiortc kodiert ihn als Video und die Wellenoberschnitt
uebertraegt die Frames praktisch ohne Wartezeit ans Handy.
"""
from __future__ import annotations

import asyncio
import fractions
import io
import os
import sys
import threading
import time

import numpy as np

from aiortc.mediastreams import MediaStreamError, MediaStreamTrack, VideoFrame


def _rtc_frame_usable(bgr: np.ndarray) -> bool:
    """True, wenn ein BGR-Frame nicht (fast) komplett schwarz ist.

    Gleiche Schwelle wie im MJPEG-Stream (Luma < 20, hoechstens 98,5 %
    schwarze Pixel): schwarze Fehlerbilder duerfen den letzten gueltigen
    Frame im WebRTC-Producer nicht ersetzen.
    """
    try:
        if bgr is None or bgr.size == 0 or bgr.ndim != 3 or bgr.shape[2] < 3:
            return False
        sample = bgr[::4, ::4]
        if sample.size == 0:
            return False
        luma = (sample[..., 2].astype(np.uint16) * 77
                + sample[..., 1].astype(np.uint16) * 150
                + sample[..., 0].astype(np.uint16) * 29) >> 8
        black = float(np.count_nonzero(luma < 20)) / float(luma.size)
        return black < 0.985
    except Exception:
        return False


def _is_linux_wayland() -> bool:
    """Laeuft Jarvis unter Linux Wayland (z.B. KDE Plasma)?"""
    if not sys.platform.startswith("linux"):
        return False
    return (
        bool(os.environ.get("WAYLAND_DISPLAY"))
        or (os.environ.get("XDG_SESSION_TYPE", "") or "").lower() == "wayland"
    )


def _screen_bbox() -> dict:
    """Virtuellen Bildschirm (alle Monitore) als Region. Wird gecached."""
    if not hasattr(_screen_bbox, "_cache"):
        rects = _monitor_rects()
        if not rects:
            import mss

            with mss.mss() as sct:
                _screen_bbox._cache = dict(sct.monitors[0])
                return _screen_bbox._cache
        left = min(r["left"] for r in rects)
        top = min(r["top"] for r in rects)
        right = max(r["left"] + r["width"] for r in rects)
        bottom = max(r["top"] + r["height"] for r in rects)
        _screen_bbox._cache = {
            "left": left, "top": top,
            "width": right - left, "height": bottom - top,
        }
    return _screen_bbox._cache


def _monitor_rects() -> list:
    """Alle Monitor-Rechtecke in virtuellen Bildschirm-Koordinaten."""
    if sys.platform.startswith("linux"):
        # Unter Wayland liefert xrandr/KWin die echten Monitorpositionen.
        # mss wuerde dort nur den XWayland-Bildschirm sehen (oft schwarz).
        try:
            from jarvis.utils import platform_compat as _pc

            rects = []
            for mon in _pc.list_monitors():
                width = int(mon.get("width") or 0)
                height = int(mon.get("height") or 0)
                if width <= 0 or height <= 0:
                    continue
                rects.append({
                    "left": int(mon.get("left") or 0),
                    "top": int(mon.get("top") or 0),
                    "width": width,
                    "height": height,
                })
            if rects:
                return rects
        except Exception:
            pass
        return []
    if not sys.platform.startswith("win"):
        return []
    import ctypes
    from ctypes import wintypes

    rects = []

    @ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                        ctypes.POINTER(wintypes.RECT), ctypes.c_void_p)
    def _enum(hmon, hdc, lprect, data):
        r = lprect.contents
        rects.append(dict(
            left=r.left, top=r.top,
            width=r.right - r.left, height=r.bottom - r.top,
        ))
        return 1

    try:
        ctypes.windll.user32.EnumDisplayMonitors(0, 0, _enum, 0)
    except Exception:
        pass
    return rects


def monitor_layout() -> list:
    """Monitore NEBENEINANDER als ein gemeinsames Bild.

    Windows kennt die echten Positionen (auch uebereinander). Fuer die
    Anzeige am Handy ist nebeneinander besser lesbar: der obere Monitor
    steht links, der untere rechts. Jeder Monitor behaelt seine Aufloesung.
    Rueckgabe: je Monitor ein dict mit dem echten rect (left/top/width/
    height) und der Lage im Bild (x/y/w/h).
    """
    rects = _monitor_rects()
    if not rects:
        if _is_linux_wayland():
            return []
        try:
            import mss

            with mss.mss() as sct:
                rects = [dict(m) for m in sct.monitors[1:]] or [dict(sct.monitors[0])]
        except Exception:
            return []
    key = tuple((r["left"], r["top"], r["width"], r["height"]) for r in rects)
    cached = getattr(monitor_layout, "_cache", None)
    if cached and cached[0] == key:
        return cached[1]
    ordered = sorted(rects, key=lambda r: (r["top"], r["left"]))
    layout = []
    x = 0
    for r in ordered:
        layout.append({
            "left": int(r["left"]), "top": int(r["top"]),
            "width": int(r["width"]), "height": int(r["height"]),
            "x": x, "y": 0, "w": int(r["width"]), "h": int(r["height"]),
        })
        x += int(r["width"])
    monitor_layout._cache = (key, layout)
    return layout


def composed_size() -> tuple:
    """Groesse der gemeinsamen Anzeige (Monitore nebeneinander)."""
    layout = monitor_layout()
    if not layout:
        return 1920, 1080
    return sum(m["w"] for m in layout), max(m["h"] for m in layout)


def screen_to_composed(sx: int, sy: int):
    """Echter Bildschirmpunkt -> Punkt in der nebeneinander-Anzeige."""
    for m in monitor_layout():
        if (m["left"] <= sx < m["left"] + m["width"]
                and m["top"] <= sy < m["top"] + m["height"]):
            return m["x"] + (sx - m["left"]), m["y"] + (sy - m["top"])
    return None


def composed_to_screen(px: int, py: int):
    """Punkt in der nebeneinander-Anzeige -> echter Bildschirmpunkt."""
    for m in monitor_layout():
        if m["x"] <= px < m["x"] + m["w"] and m["y"] <= py < m["y"] + m["h"]:
            return m["left"] + (px - m["x"]), m["top"] + (py - m["y"])
    return None


class FastCapture:
    """Schnellster Bildschirm-Capture auf Windows.

    Nutzt Desktop-Duplication (dxcam, Hardware-beschleunigt, sehr schnell)
    fuer JEDEN Monitor und setzt die Frames zum virtuellen Bildschirm zusammen.
    Faellt Solid auf mss zurueck, falls dxcam nicht verfuegbar ist.
    """

    _instance = None
    _instance_lock = threading.Lock()

    @classmethod
    def get(cls):
        """Instanz holen - oder None, wenn die Initialisierung haengt.

        dxcam blockiert beim Start des Capture-Loops schon mal dauerhaft
        (Desktop-Duplication-Fehler). Ohne Zeitlimit wuerde dann JEDER
        Bildschirm-Aufruf (Web-Ansicht, Video-Stream) auf denselben Lock
        warten und nie antworten. Nach dem Timeout faellt der Aufrufer
        auf mss zurueck.
        """
        if cls._instance is not None:
            return cls._instance
        if not cls._instance_lock.acquire(timeout=2.0):
            return None
        try:
            if cls._instance is None:
                cls._instance = cls()
        finally:
            cls._instance_lock.release()
        return cls._instance

    def __init__(self) -> None:
        self._outs = None
        self._enabled = False
        self._started = False
        try:
            import dxcam

            from jarvis.utils.logger import log

            rects = _monitor_rects()
            if not rects:
                return
            # Grundbild je Monitor per mss (zuverlaessig) fuer die Zuordnung
            regions = [_mss_grab_rgb(r) for r in rects]

            def _shrink(a: np.ndarray) -> np.ndarray:
                import cv2

                h = 32
                w = max(1, int(a.shape[1] * h / max(1, a.shape[0])))
                return cv2.resize(a, (w, h), interpolation=cv2.INTER_AREA).astype(np.float64)

            cams = []
            for idx in range(len(rects)):
                try:
                    cams.append(dxcam.create(output_idx=idx))
                except Exception as exc:
                    log.warning("dxcam-Monitor %s nicht verfuegbar: %s", idx, exc)
                    break
            # Grob-Vorauswahl nach Aufloesung
            by_rkey = {}
            for ci, cam in enumerate(cams):
                try:
                    f = cam.grab()
                except Exception as exc:
                    log.warning("dxcam-Frame Monitor %s nicht lesbar: %s", ci, exc)
                    continue
                if f is None or f.ndim != 3:
                    continue
                by_rkey.setdefault((f.shape[1], f.shape[0]), []).append(cam)

            matched = []
            for r, patch in zip(rects, regions):
                key = (r["width"], r["height"])
                pool = by_rkey.get(key, [])
                if not pool:
                    return  # Monitor nicht abbildbar -> mss-Fallback
                if len(pool) == 1:
                    matched.append((r, pool[0]))
                    by_rkey[key] = []
                    continue
                # Gleiche Aufloesung mehrfach -> per Bildinhalt zuordnen
                ps = _shrink(patch)
                best, best_score = None, None
                for cam in pool:
                    try:
                        f = cam.grab()
                        if f is None or f.ndim != 3:
                            continue
                    except Exception as exc:
                        log.warning("dxcam-Grab Monitor %sx%s fehlgeschlagen: %s",
                                    r["width"], r["height"], exc)
                        continue
                    score = float(np.abs(_shrink(f) - ps).mean())
                    if best_score is None or score < best_score:
                        best_score, best = score, cam
                if best is None or best in [m[1] for m in matched]:
                    return
                matched.append((r, best))
                by_rkey[key].remove(best)
            # Sicherheit: KEINE Kamera doppelt verwenden (Sonst Bildschirm doppelt)
            if len({id(c) for _, c in matched}) != len(rects):
                return
            self._outs = [
                (r, c) for r, c in sorted(matched, key=lambda t: t[0]["left"])
            ]
            self._started = False
            self._enabled = True
        except Exception as exc:
            from jarvis.utils.logger import log

            log.warning("dxcam-Capture nicht verfuegbar, nutze mss: %s", exc)
            self._outs = None
            self._enabled = False

    @property
    def live(self) -> bool:
        return bool(self._enabled and self._outs)

    def _start_outs(self) -> None:
        if self._started:
            return
        for rect, cam in self._outs:
            try:
                cam.start(target_fps=30, video_mode=True)
            except Exception:
                pass
        self._started = True

    def release(self) -> None:
        if not self._outs:
            return
        for rect, cam in self._outs:
            try:
                cam.stop()
            except Exception:
                pass
        self._started = False

    def grab_full_rgb(self, timeout: float = 1.2):
        """Neuester voller virtueller Bildschirm als RGB-numpy (oder None).

        Laeuft mit Zeitlimit: liefert dxcam kein Bild (haengender
        Capture-Loop), wird der schnelle Weg fuer diese Sitzung abgeschaltet
        und der Aufrufer nimmt mss. So antwortet die Bildschirm-Ansicht
        immer, statt ewig zu warten.
        """
        if not self.live:
            return None
        result = {}
        done = threading.Event()

        def _run() -> None:
            try:
                result["frame"] = self._grab_now()
            except Exception as exc:
                result["error"] = exc
            finally:
                done.set()

        threading.Thread(target=_run, daemon=True, name="jarvis-screen-grab").start()
        if not done.wait(timeout):
            self._disable("Zeitueberschreitung beim Bildschirm-Grab")
            return None
        if "error" in result:
            self._disable(f"Grab-Fehler: {result['error']}")
            return None
        return result.get("frame")

    def _disable(self, reason: str) -> None:
        """Schnellen Capture abschalten; Sperren im Hintergrund loesen."""
        outs = self._outs
        self._outs = None
        self._enabled = False
        try:
            from jarvis.utils.logger import log

            log.warning("dxcam-Capture abgeschaltet (%s) - nutze mss", reason)
        except Exception:
            pass

        def _release() -> None:
            for _rect, cam in (outs or []):
                try:
                    cam.stop()
                except Exception:
                    pass

        threading.Thread(target=_release, daemon=True, name="jarvis-dxcam-release").start()

    def _grab_now(self):
        """Bild ohne Zeitlimit holen (wird nur im Zeitlimit-Thread benutzt)."""
        outs = self._outs
        if not outs:
            return None
        self._start_outs()
        frames = []
        for rect, cam in outs:
            frame = cam.get_latest_frame()
            if frame is None:
                return None
            # WICHTIG: dxcam liefert einen Blick in seinen INTERNEN
            # Ringpuffer, den der Capture-Thread laufend ueberschreibt
            # (davon gingen die Access-Violations/Heap-Corruptions aus).
            # ascontiguousarray kopiert bei contiguousen Arrays nichts!
            frames.append((rect, np.array(frame, copy=True)))
        if len(frames) == 1:
            return frames[0][1]
        return _compose_rgb({(rect["left"], rect["top"]): arr for rect, arr in frames})


def _bgra_to_rgb(shot) -> np.ndarray:
    arr = np.frombuffer(shot.bgra, dtype=np.uint8)
    arr = arr.reshape(shot.height, shot.width, 4)[:, :, :3][:, :, ::-1]
    return np.ascontiguousarray(arr)


def _mss_grab_rgb(rect) -> np.ndarray:
    """Einen Monitor direkt per mss holen (RGB)."""
    import mss

    region = {
        "left": int(rect["left"]), "top": int(rect["top"]),
        "width": int(rect["width"]), "height": int(rect["height"]),
    }
    with mss.mss() as sct:
        shot = sct.grab(region)
    return _bgra_to_rgb(shot)


def _compose_rgb(images: dict) -> np.ndarray:
    """Setzt Monitorbilder NEBENEINANDER auf eine schwarze Flaeche."""
    layout = monitor_layout()
    if not layout:
        return next(iter(images.values()))
    width = max(m["x"] + m["w"] for m in layout)
    height = max(m["h"] for m in layout)
    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    for m in layout:
        arr = images.get((m["left"], m["top"]))
        if arr is None:
            continue
        h = min(arr.shape[0], height)
        w = min(arr.shape[1], width - m["x"])
        canvas[0:h, m["x"]:m["x"] + w] = arr[:h, :w, :3]
    return np.ascontiguousarray(canvas)


def _mss_full_rgb() -> np.ndarray:
    """Alle Monitore NEBENEINANDER als RGB-numpy via mss (zuverlaessig)."""
    import mss

    layout = monitor_layout()
    if not layout:
        with mss.mss() as sct:
            shot = sct.grab(dict(sct.monitors[0]))
        return _bgra_to_rgb(shot)
    images = {}
    with mss.mss() as sct:
        for m in layout:
            shot = sct.grab({
                "left": m["left"], "top": m["top"],
                "width": m["width"], "height": m["height"],
            })
            images[(m["left"], m["top"])] = _bgra_to_rgb(shot)
    return _compose_rgb(images)


def _compose_wayland_raw(raw: np.ndarray, layout: list) -> np.ndarray:
    """Setzt ein KWin-Workspace-RGB (echte Anordnung) NEBENEINANDER."""
    if not layout:
        return np.ascontiguousarray(raw)
    if (len(layout) == 1
            and layout[0]["left"] == 0 and layout[0]["top"] == 0
            and layout[0]["width"] == raw.shape[1]
            and layout[0]["height"] == raw.shape[0]):
        return np.ascontiguousarray(raw)
    bbox_left = min(m["left"] for m in layout)
    bbox_top = min(m["top"] for m in layout)
    bbox_right = max(m["left"] + m["width"] for m in layout)
    bbox_bottom = max(m["top"] + m["height"] for m in layout)
    box_w = max(1, bbox_right - bbox_left)
    box_h = max(1, bbox_bottom - bbox_top)
    sx = raw.shape[1] / box_w
    sy = raw.shape[0] / box_h
    width = max(m["x"] + m["w"] for m in layout)
    height = max(m["h"] for m in layout)
    canvas = np.zeros((height, width, 3), dtype=np.uint8)
    for m in layout:
        x0 = int(round((m["left"] - bbox_left) * sx))
        y0 = int(round((m["top"] - bbox_top) * sy))
        x1 = int(round((m["left"] - bbox_left + m["width"]) * sx))
        y1 = int(round((m["top"] - bbox_top + m["height"]) * sy))
        crop = raw[y0:y1, x0:x1]
        if crop.size == 0:
            continue
        if crop.shape[1] != m["w"] or crop.shape[0] != m["h"]:
            from PIL import Image

            crop = np.asarray(
                Image.fromarray(crop, mode="RGB").resize(
                    (int(m["w"]), int(m["h"])), Image.BILINEAR
                ),
                dtype=np.uint8,
            )
        canvas[0:m["h"], m["x"]:m["x"] + m["w"]] = crop[:m["h"], :m["w"], :3]
    return np.ascontiguousarray(canvas)


def _wayland_full_rgb() -> np.ndarray:
    """Holt ein Bild (schnell per KWin, sonst spectacle) und setzt die
    Monitore NEBENEINANDER fuer die Handy-Anzeige und Klick-Zuordnung."""
    from jarvis.utils import screen_capture

    try:
        raw = screen_capture.capture_rgb_numpy()
        return _compose_wayland_raw(raw, monitor_layout())
    except Exception as exc:
        from jarvis.utils.logger import log

        log.debug("KWin-Rohbild fehlgeschlagen, nutze spectacle: %s", exc)

    from PIL import Image

    png = screen_capture.capture_png_bytes()
    with Image.open(io.BytesIO(png)) as shot:
        shot = shot.convert("RGB")
        layout = monitor_layout()
        if not layout:
            return np.ascontiguousarray(np.asarray(shot, dtype=np.uint8))
        if (len(layout) == 1
                and layout[0]["left"] == 0 and layout[0]["top"] == 0
                and layout[0]["width"] == shot.width
                and layout[0]["height"] == shot.height):
            return np.ascontiguousarray(np.asarray(shot, dtype=np.uint8))

        bbox_left = min(m["left"] for m in layout)
        bbox_top = min(m["top"] for m in layout)
        bbox_right = max(m["left"] + m["width"] for m in layout)
        bbox_bottom = max(m["top"] + m["height"] for m in layout)
        box_w = max(1, bbox_right - bbox_left)
        box_h = max(1, bbox_bottom - bbox_top)
        sx = shot.width / box_w
        sy = shot.height / box_h
        width = max(m["x"] + m["w"] for m in layout)
        height = max(m["h"] for m in layout)
        canvas = np.zeros((height, width, 3), dtype=np.uint8)
        for m in layout:
            x0 = int(round((m["left"] - bbox_left) * sx))
            y0 = int(round((m["top"] - bbox_top) * sy))
            x1 = int(round((m["left"] - bbox_left + m["width"]) * sx))
            y1 = int(round((m["top"] - bbox_top + m["height"]) * sy))
            crop = shot.crop((x0, y0, x1, y1))
            if crop.size != (m["w"], m["h"]):
                crop = crop.resize((int(m["w"]), int(m["h"])), Image.BILINEAR)
            arr = np.asarray(crop, dtype=np.uint8)
            canvas[0:m["h"], m["x"]:m["x"] + m["w"]] = arr[:m["h"], :m["w"], :3]
        return np.ascontiguousarray(canvas)


def _grab_rgb_full() -> np.ndarray:
    """Greift den kompletten virtuellen Bildschirm als RGB-numpy ab."""
    if _is_linux_wayland():
        return _wayland_full_rgb()
    try:
        capture = FastCapture.get()
        if capture is not None:
            frame = capture.grab_full_rgb()
            if frame is not None:
                return frame
    except Exception:
        pass
    return _mss_full_rgb()


# Unter Linux/Wayland gibt es keinen zuverlaessigen Weg, die globale
# Mausposition zu lesen. Die Fernsteuerung meldet jede Bewegung hierher,
# damit der Cursor im Stream an der richtigen Stelle gezeichnet wird.
_CURSOR_LOCK = threading.Lock()
_CURSOR_STATE = {"pos": None}


def set_cursor_pos(x: int, y: int) -> None:
    """Merkt sich die letzte Fernsteuerungs-Position (Bildschirm-Koordinaten)."""
    with _CURSOR_LOCK:
        _CURSOR_STATE["pos"] = (int(x), int(y))


def get_cursor_pos():
    # KDE Wayland: echte Position aus KWin (vom Cursor-Dienst gemeldet).
    if _is_linux_wayland():
        try:
            from jarvis.utils import kwin_cursor

            pos = kwin_cursor.get_position()
            if pos is not None:
                return int(pos[0]), int(pos[1])
        except Exception:
            pass
    with _CURSOR_LOCK:
        return _CURSOR_STATE["pos"]


def _cursor_pos() -> tuple:
    """Aktuelle Mausposition in Bildschirm-Koordinaten (oder None)."""
    if not sys.platform.startswith("win"):
        # Linux (auch Wayland): von der Fernsteuerung getrackte Position.
        return get_cursor_pos()
    try:
        import ctypes
        from ctypes import wintypes

        point = wintypes.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(point)):
            return int(point.x), int(point.y)
    except Exception:
        pass
    return None


def _draw_cursor(img, scale: float):
    """Zeichnet den Mauszeiger auf ein PIL-RGB-Bild (skaliert)."""
    from PIL import ImageDraw

    pos = _cursor_pos()
    if not pos:
        return img
    composed = screen_to_composed(pos[0], pos[1])
    if composed is None:
        return img
    cx = composed[0] * scale
    cy = composed[1] * scale
    if not (0 <= cx < img.width and 0 <= cy < img.height):
        return img
    img = img.copy()
    d = ImageDraw.Draw(img)
    s = max(0.6, min(scale * 2.0, 2.0))
    dx = cx
    dy = cy
    d.polygon(
        [
            (dx, dy),
            (dx, dy + 16 * s),
            (dx + 4 * s, dy + 13 * s),
            (dx + 7 * s, dy + 18 * s),
            (dx + 9 * s, dy + 17 * s),
            (dx + 6 * s, dy + 12 * s),
            (dx + 11 * s, dy + 12 * s),
        ],
        fill=(255, 255, 255),
    )
    d.polygon(
        [
            (dx, dy),
            (dx, dy + 15 * s),
            (dx + 5 * s, dy + 12 * s),
            (dx + 12 * s, dy + 11 * s),
        ],
        fill=(20, 20, 20),
    )
    return img


def _wayland_fast_snapshot(max_width=None, draw_cursor=True):
    """Wayland-Schnellpfad: KWin-Bild holen und jeden Monitor direkt auf
    Zielgroesse skalieren (statt erst 3840x1080 zusammenzusetzen)."""
    from PIL import Image

    from jarvis.utils import screen_capture

    full = screen_capture.capture_rgb_image()
    layout = monitor_layout()
    if not layout:
        img = full
        scale = 1.0
        if max_width and img.width > max_width:
            scale = max_width / img.width
            img = img.resize((max_width, int(img.height * scale)), Image.BILINEAR)
        # Der echte Mauszeiger steckt bereits im KWin-Bild (include-cursor).
        return img

    bbox_left = min(m["left"] for m in layout)
    bbox_top = min(m["top"] for m in layout)
    bbox_right = max(m["left"] + m["width"] for m in layout)
    bbox_bottom = max(m["top"] + m["height"] for m in layout)
    box_w = max(1, bbox_right - bbox_left)
    box_h = max(1, bbox_bottom - bbox_top)
    sx = full.width / box_w
    sy = full.height / box_h
    comp_w = max(m["x"] + m["w"] for m in layout)
    comp_h = max(m["h"] for m in layout)
    scale = 1.0
    if max_width and comp_w > max_width:
        scale = max_width / comp_w
    out_w = max(1, int(round(comp_w * scale)))
    out_h = max(1, int(round(comp_h * scale)))
    canvas = Image.new("RGB", (out_w, out_h), (0, 0, 0))
    for m in layout:
        x0 = int(round((m["left"] - bbox_left) * sx))
        y0 = int(round((m["top"] - bbox_top) * sy))
        x1 = int(round((m["left"] - bbox_left + m["width"]) * sx))
        y1 = int(round((m["top"] - bbox_top + m["height"]) * sy))
        if x1 <= x0 or y1 <= y0:
            continue
        tile = full.crop((x0, y0, x1, y1))
        tw = max(1, int(round(m["w"] * scale)))
        th = max(1, int(round(m["h"] * scale)))
        if tile.size != (tw, th):
            # Ganzzahliger Verkleinerungsfaktor (z. B. 1920 -> 640 = 3):
            # PIL reduce() ist deutlich schneller als resize().
            ratio = tile.width / float(tw)
            n = int(round(ratio))
            if (n >= 2 and abs(ratio - n) < 0.02
                    and abs(tile.height / float(max(1, th)) - ratio) < 0.05):
                tile = tile.reduce(n)
            else:
                tile = tile.resize((tw, th), Image.BOX if ratio >= 1.5 else Image.BILINEAR)
        canvas.paste(tile, (int(round(m["x"] * scale)), int(round(m["y"] * scale))))
    # Kein zweiter gezeichneter Zeiger: KWin liefert den echten bereits mit.
    return canvas


def fast_snapshot_rgb(max_width=None, draw_cursor=True):
    """Schneller Bildschirm-Grab (KWin/dxcam, sonst mss) inkl. Mauszeiger als PIL-RGB.

    max_width: auf diese Breite verkleinern (bildschirmverhaeltnis bleibt).
    """
    from PIL import Image, ImageDraw

    if _is_linux_wayland():
        try:
            return _wayland_fast_snapshot(max_width=max_width, draw_cursor=draw_cursor)
        except Exception as exc:
            from jarvis.utils.logger import log

            log.debug("Wayland-Schnellpfad fehlgeschlagen, nutze Fallback: %s", exc)

    arr = _grab_rgb_full()
    img = Image.fromarray(arr, mode="RGB")

    scale = 1.0
    if max_width and arr.shape[1] > max_width:
        scale = max_width / arr.shape[1]
        try:  # cv2 ist wesentlich schneller beim Herunterskalieren
            import cv2

            arr = cv2.resize(
                arr, (max_width, int(arr.shape[0] * scale)),
                interpolation=cv2.INTER_LINEAR,
            )
            return _snapshot_with_cursor(arr, max_width, draw_cursor, scale)
        except Exception:
            pass
        img = Image.fromarray(arr, mode="RGB")
        img = img.resize((max_width, int(img.height * scale)), Image.BILINEAR)
    else:
        img = Image.fromarray(arr, mode="RGB")

    if draw_cursor:
        img = _draw_cursor(img, scale)
    return img


def _snapshot_with_cursor(arr, max_width, draw_cursor, scale):
    """Wie fast_snapshot_rgb, aber auf numpy-Ebene (cv2-Ausgang)."""
    from PIL import Image

    img = Image.fromarray(arr, mode="RGB")
    if draw_cursor:
        img = _draw_cursor(img, scale)
    return img


def warm_capture() -> None:
    """Startet den schnellen Capture im Hintergrund (vermeidet Kaltstart-Latenz)."""
    import time as _t

    if _is_linux_wayland():
        try:
            from jarvis.utils.screen_capture import capture_rgb_numpy

            capture_rgb_numpy()
        except Exception as exc:
            from jarvis.utils.logger import log

            log.debug("Wayland-Capture-Aufwaermen fehlgeschlagen: %s", exc)
        return
    try:
        fc = FastCapture.get()
        if fc is None:
            return
        for _ in range(15):
            if fc.grab_full_rgb() is not None:
                return
            _t.sleep(0.1)
    except Exception:
        pass


class ScreenVideoTrack(MediaStreamTrack):
    """Streamt den PC-Bildschirm als VideoTrack (mit Mauszeiger-Oberflaeche)."""

    kind = "video"

    def __init__(self, fps: int = 24, max_width: int = 1280) -> None:
        super().__init__()
        if _is_linux_wayland():
            # spectacle braucht ~0,7 s pro Bild; Echtzeit-WebRTC waere hier
            # instabil. Der Aufrufer faellt sauber auf MJPEG zurueck.
            raise RuntimeError(
                "WebRTC-Bildschirmstream ist unter KDE Wayland nicht verfuegbar."
            )
        self._fps = max(1, min(int(fps), 60))
        self._max_width = int(max_width)
        self._frame_ms = int(1000 / self._fps)
        self._pts = 0
        self._start = time.monotonic()
        self._closed = False
        self._base_bgr = None
        self._base_scale = 1.0
        self._base_lock = threading.Lock()
        self._producer = None
        self._start_producer()

    def _start_producer(self) -> None:
        """Grab-Thread: holt den (teuren) Desktop-Frame im Hintergrund.

        Die Event-Loop von aiortc bleibt frei; recv() zeichnet nur noch den
        Mauszeiger auf den jeweils neuesten Stand -> kein Stottern mehr.
        """
        if self._producer is not None:
            return
        self._producer = threading.Thread(
            target=self._producer_loop, daemon=True, name="rtc-screen-grab"
        )
        self._producer.start()

    def _producer_loop(self) -> None:
        while not self._closed:
            try:
                img = fast_snapshot_rgb(
                    max_width=self._max_width, draw_cursor=False
                )
                bgr = np.ascontiguousarray(np.array(img)[:, :, ::-1])
                if not _rtc_frame_usable(bgr):
                    time.sleep(0.015)
                    continue
                scale = bgr.shape[1] / max(1, composed_size()[0])
                with self._base_lock:
                    self._base_bgr = bgr
                    self._base_scale = scale
            except BaseException as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                from jarvis.utils.logger import log

                log.exception("RTC-Screen-Frame konnte nicht geholt werden")
                time.sleep(0.5)
                continue
            time.sleep(0.015)

    def stop(self) -> None:
        self._closed = True
        if self._producer and threading.current_thread() is not self._producer:
            self._producer.join(timeout=1.0)

    async def recv(self) -> VideoFrame:
        if self._closed:
            raise MediaStreamError
        # Pacing: Frame nur im Takt ausliefern
        self._pts += self._frame_ms

        start = self._start
        now = time.monotonic()
        target_in_ms = start * 1000 + self._pts
        wait = target_in_ms / 1000 - now
        if wait > 0:
            await asyncio.sleep(wait)

        try:
            frame = self._next_frame()
        except Exception as exc:
            raise MediaStreamError from exc

        video = VideoFrame.from_ndarray(frame, format="bgr24")
        video.pts = self._pts
        video.time_base = fractions.Fraction(1, 1000)
        return video

    def _next_frame(self) -> np.ndarray:
        with self._base_lock:
            base = self._base_bgr
            scale = self._base_scale
        if base is None:
            # Allererster Frame: einmal synchron holen (danach laeuft der Thread)
            img = fast_snapshot_rgb(
                max_width=self._max_width, draw_cursor=False
            )
            base = np.ascontiguousarray(np.array(img)[:, :, ::-1])
            if not _rtc_frame_usable(base):
                raise RuntimeError("Bildschirm liefert einen schwarzen Frame")
            scale = base.shape[1] / max(1, composed_size()[0])
            with self._base_lock:
                self._base_bgr = base
                self._base_scale = scale
        frame = base.copy()
        self._draw_cursor_np(frame, scale)
        return frame

    def _draw_cursor_np(self, frame: np.ndarray, scale: float) -> None:
        try:
            import cv2

            pos = _cursor_pos()
            if not pos:
                return
            composed = screen_to_composed(pos[0], pos[1])
            if composed is None:
                return
            cx = composed[0] * scale
            cy = composed[1] * scale
            if not (0 <= cx < frame.shape[1] and 0 <= cy < frame.shape[0]):
                return
            s = max(0.8, min(scale * 2.0, 2.0))
            pts = np.array(
                [
                    (cx, cy),
                    (cx, cy + 16 * s),
                    (cx + 4 * s, cy + 13 * s),
                    (cx + 7 * s, cy + 18 * s),
                    (cx + 9 * s, cy + 17 * s),
                    (cx + 6 * s, cy + 12 * s),
                    (cx + 11 * s, cy + 12 * s),
                ],
                dtype=np.int32,
            )
            cv2.fillPoly(frame, [pts], (255, 255, 255))
            cv2.fillPoly(
                frame,
                [np.array(
                    [(cx, cy), (cx, cy + 15 * s), (cx + 5 * s, cy + 12 * s),
                     (cx + 12 * s, cy + 11 * s)],
                    dtype=np.int32,
                )],
                (20, 20, 20),
            )
        except Exception:
            pass