"""Gemeinsames Nachrichten-Protokoll fuer den Jarvis-Satelliten.

Bewusst nur Standardbibliothek: So kann dieselbe Datei auch vom schlanken
Laptop-Client genutzt werden, ohne das komplette Jarvis-Paket (PySide6,
Whisper, ...) zu installieren.

Transport: WebSocket auf ``/ws``. Nachrichten sind JSON-Objekte; Audio wird
als Base64 im Feld ``data`` uebertragen (WAV, 16 kHz mono fuer Spracheingabe).
"""
from __future__ import annotations

import base64
import json
from typing import Any, Dict

WS_PATH = "/ws"

# ---------------------------------------------------------------------------
# Client -> Server
# ---------------------------------------------------------------------------
C_HELLO = "hello"
C_TEXT = "text"
C_AUDIO = "audio"
C_CANCEL = "cancel"
C_CONFIRM = "confirm_result"
C_PING = "ping"

# ---------------------------------------------------------------------------
# Server -> Client
# ---------------------------------------------------------------------------
S_READY = "ready"
S_USER = "user"
S_TRANSCRIPT = "transcript"
S_CHUNK = "chunk"
S_ANSWER = "answer"
S_THOUGHT = "thought"
S_TOOL = "tool"
S_STATUS = "status"
S_CONFIRM = "confirm"
S_TTS = "tts"
S_ERROR = "error"
S_PONG = "pong"


def encode(msg: Dict[str, Any]) -> str:
    """Serialisiert eine Nachricht als JSON-Text."""
    return json.dumps(msg, ensure_ascii=False)


def decode(raw: Any) -> Dict[str, Any]:
    """Parst JSON-Text (oder Bytes) zu einem Dict; gibt bei Muell {} zurueck."""
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    try:
        value = json.loads(raw)
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def encode_audio(data: bytes, fmt: str = "wav", sample_rate: int = 0) -> Dict[str, Any]:
    """Baut eine TTS-Nachricht mit Base64-Audio."""
    return {
        "type": S_TTS,
        "format": fmt,
        "sample_rate": int(sample_rate or 0),
        "data": base64.b64encode(data).decode("ascii"),
    }


def decode_audio(msg: Dict[str, Any]) -> bytes:
    """Liest die Base64-Audiodaten aus einer Nachricht."""
    try:
        return base64.b64decode(str(msg.get("data", "") or ""))
    except Exception:
        return b""
