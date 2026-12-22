"""Protokoll und Validierung fuer den MJPEG-Bildschirmstream (/ws/screen).

Jeder Frame wird mit einem kleinen Kopfsatz gesendet:
``b"JFRM"`` + Sequenznummer (uint32) + Sendezeit in ms (uint64) + JPEG.
Der Client kann damit veraltete/doppelte Frames verwerfen und den neuesten
Frame anzeigen. Rohe JPEG-Frames ohne Kopf (z.B. /api/screen-Fallback) werden
weiterhin akzeptiert.
"""
from __future__ import annotations

import io
import struct
from typing import Any, Optional, Tuple

FRAME_MAGIC = b"JFRM"
_HEADER = struct.Struct(">4sIQ")
HEADER_SIZE = _HEADER.size  # 16 Bytes
MIN_JPEG_BYTES = 200
MAX_JPEG_BYTES = 1_500_000
MAX_BLACK_RATIO = 0.985


def is_valid_jpeg(data: bytes) -> bool:
    """Grober, schneller JPEG-Check (Header, Ende, Groesse)."""
    if not isinstance(data, (bytes, bytearray)):
        return False
    raw = bytes(data)
    if len(raw) < MIN_JPEG_BYTES or len(raw) > MAX_JPEG_BYTES:
        return False
    if raw[:2] != b"\xff\xd8":
        return False
    tail = raw.rstrip(b"\x00")
    return tail[-2:] == b"\xff\xd9"


def encode_jpeg(img, quality: int = 50) -> bytes:
    """Kodiert ein PIL-Bild als JPEG."""
    q = max(20, min(int(quality), 85))
    if getattr(img, "mode", "RGB") != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=q)
    return buf.getvalue()


def image_black_ratio(img) -> float:
    """Anteil fast schwarzer Pixel (Luma < 20) eines PIL-Bildes."""
    try:
        hist = img.convert("L").histogram()
        total = sum(hist)
        if total <= 0:
            return 1.0
        return float(sum(hist[:20]) / total)
    except Exception:
        return 0.0


def validate_capture_image(img, max_black_ratio: float = MAX_BLACK_RATIO) -> Tuple[bool, str]:
    """Prueft ein frisch aufgenommenes Bild auf leere/schwarze Fehlframes."""
    try:
        w, h = img.size
    except Exception:
        return False, "Bild ohne Groesse"
    if w < 64 or h < 64:
        return False, f"ungueltige Bildgroesse {w}x{h}"
    ratio = image_black_ratio(img)
    if ratio >= max_black_ratio:
        return False, f"schwarzer Frame ({ratio:.2%} schwarz)"
    return True, ""


def pack_frame(seq: int, jpeg: bytes, ts_ms: Optional[int] = None) -> bytes:
    """Baut ein Stream-Paket mit Sequenznummer und Zeitstempel."""
    if not is_valid_jpeg(jpeg):
        raise ValueError("kein gueltiges JPEG")
    stamp = int(ts_ms) if ts_ms is not None else 0
    return _HEADER.pack(FRAME_MAGIC, int(seq) & 0xFFFFFFFF, max(0, stamp)) + bytes(jpeg)


def unpack_frame(packet: Any) -> Tuple[int, int, bytes]:
    """Liest ein Stream-Paket; liefert (seq, ts_ms, jpeg).

    Alte/rohe JPEG-Pakete ohne Kopf ergeben seq=-1, ts=0.
    """
    raw = bytes(packet or b"")
    if len(raw) >= HEADER_SIZE:
        magic, seq, ts = _HEADER.unpack(raw[:HEADER_SIZE])
        if magic == FRAME_MAGIC:
            jpeg = raw[HEADER_SIZE:]
            if is_valid_jpeg(jpeg):
                return int(seq), int(ts), jpeg
            return -1, 0, b""
    if is_valid_jpeg(raw):
        return -1, 0, raw
    return -1, 0, b""
