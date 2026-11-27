"""WebRTC-Bildschirm-Stream (Echtzeit, H.264/VP8) fuer Jarvis.

Ersetzt den langsameren MJPEG-Polling-Stream: mss greift den Bildschirm
sehr schnell ab, aiortc kodiert ihn als Video und die Wellenoberschnitt
uebertraegt die Frames praktisch ohne Wartezeit ans Handy.
"""
from __future__ import annotations

import asyncio
import fractions
import threading
import time

import numpy as np

from aiortc.mediastreams import MediaStreamError, MediaStreamTrack, VideoFrame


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


class FastCapture:
    """Schnellster Bildschirm-Capture auf Windows.

    Nutzt Desktop-Duplication (dxcam, Hardware-beschleunigt, sehr schnell)
    fuer JEDEN Monitor und setzt die Frames zum virtuellen Bildschirm zusammen.
    Faellt Solid auf mss zurueck, falls dxcam nicht verfuegbar ist.
    """

    _instance = None
    _instance_lock = threading.Lock()

    @classmethod
    def get(cls) -> "FastCapture":
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def __init__(self) -> None:
        self._outs = None
        self._enabled = False
        try:
            import dxcam

            from jarvis.utils.logger import log

            rects = _monitor_rects()
            if not rects:
                return
            # Grundbild einmalig per mss (zuverlaessig) fuer die Zuordnung
            full_rgb = _mss_full_rgb()
            bbox = _screen_bbox()
            regions = []
            for r in rects:
                x0 = r["left"] - bbox["left"]
                y0 = r["top"] - bbox["top"]
                patch = full_rgb[y0:y0 + r["height"], x0:x0 + r["width"]]
                regions.append(patch)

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

    def grab_full_rgb(self) -> np.ndarray:
        """Neuester voller virtueller Bildschirm als RGB-numpy (oder None)."""
        if not self.live:
            return None
        self._start_outs()
        frames = []
        for rect, cam in self._outs:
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
        frames.sort(key=lambda t: t[0]["left"])
        heights = [t[0]["height"] for t in frames]
        if len(set(heights)) != 1:
            return None  # verschiedene Hoehen -> mss-Fallback
        return np.ascontiguousarray(np.hstack([t[1] for t in frames]))


def _mss_full_rgb() -> np.ndarray:
    """Kompletter virtueller Bildschirm als RGB-numpy via mss (zuverlaessig)."""
    import mss

    with mss.mss() as sct:
        shot = sct.grab(dict(sct.monitors[0]))
    arr = np.frombuffer(shot.bgra, dtype=np.uint8)
    arr = arr.reshape(shot.height, shot.width, 4)[:, :, :3][:, :, ::-1]
    return np.ascontiguousarray(arr)


def _grab_rgb_full() -> np.ndarray:
    """Greift den kompletten virtuellen Bildschirm als RGB-numpy ab."""
    try:
        frame = FastCapture.get().grab_full_rgb()
        if frame is not None:
            return frame
    except Exception:
        pass
    return _mss_full_rgb()


def _cursor_pos() -> tuple:
    """Aktuelle Mausposition in Bildschirm-Koordinaten (oder None)."""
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
    box = _screen_bbox()
    cx = (pos[0] - box["left"]) * scale
    cy = (pos[1] - box["top"]) * scale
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


def fast_snapshot_rgb(max_width=None, draw_cursor=True):
    """Schneller Bildschirm-Grab (dxcam, sonst mss) inkl. Mauszeiger als PIL-RGB.

    max_width: auf diese Breite verkleinern (bildschirmverhaeltnis bleibt).
    """
    from PIL import Image, ImageDraw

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

    try:
        fc = FastCapture.get()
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
        self._fps = max(10, min(int(fps), 60))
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
                scale = bgr.shape[1] / max(1, _screen_bbox()["width"])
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
            scale = base.shape[1] / max(1, _screen_bbox()["width"])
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
            box = _screen_bbox()
            cx = (pos[0] - box["left"]) * scale
            cy = (pos[1] - box["top"]) * scale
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