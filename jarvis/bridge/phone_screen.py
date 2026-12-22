"""In-Memory-Puffer fuer die Handy-Bildschirmfreigabe im Web-Anruf.

Die Freigabe kommt ausschliesslich ueber die bereits authentifizierte
Anruf-Sitzung (``VoiceCallSession`` auf ``/ws/call``). Der Puffer haelt nur
das letzte gueltige JPEG im Speicher, gebunden an die aktuell laufende
Anruf-Sitzung. Beim Beenden, Trennen oder Wechsel der Sitzung werden Bild und
Zustand geloescht. Desktop-Clients (Web-Bridge/Tauri) lesen den Zustand ueber
``/ws/phone-screen``; sie koennen keine Bilder einspeisen.
"""
from __future__ import annotations

import queue
import threading
import time
from typing import Any, Dict, Optional

from jarvis.bridge.screen_stream import is_valid_jpeg


class PhoneScreenBuffer:
    """Thread-sicherer Frame-Puffer + Verteilung an Desktop-Anzeigen."""

    MAX_FRAME_BYTES = 700_000
    MAX_B64_CHARS = 900_000

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._owner: Any = None
        self._active = False
        self._frame: Optional[bytes] = None
        self._seq = 0
        self._ts = 0.0
        self._ts_ms = 0
        self._subscribers: set[queue.Queue] = set()

    # ------------------------------------------------------------------
    # Abonnenten (Desktop-Anzeige)
    # ------------------------------------------------------------------
    def subscribe(self) -> "queue.Queue":
        q: queue.Queue = queue.Queue(maxsize=1)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: "queue.Queue") -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _push_locked(self, event: Dict[str, Any]) -> None:
        # Pro Abonnent nur das neueste Ereignis halten: ein langsamer oder
        # haengender Desktop-Client bekommt keinen Stau alter Bilder.
        for q in list(self._subscribers):
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass

    # ------------------------------------------------------------------
    # Sitzungsbindung / Autorisierung
    # ------------------------------------------------------------------
    def bind_session(self, session: Any) -> None:
        with self._lock:
            if self._owner is session:
                return
            had_state = self._active or self._frame is not None
            self._clear_locked()
            self._owner = session
            if had_state:
                self._push_locked({"kind": "state", "active": False})

    def unbind_session(self, session: Any) -> bool:
        with self._lock:
            if self._owner is not session:
                return False
            changed = self._clear_locked()
            self._owner = None
            if changed:
                self._push_locked({"kind": "state", "active": False})
            return True

    def is_owner(self, session: Any) -> bool:
        with self._lock:
            return session is not None and self._owner is session

    def _clear_locked(self) -> bool:
        changed = self._active or self._frame is not None
        self._active = False
        self._frame = None
        self._seq = 0
        self._ts = 0.0
        self._ts_ms = 0
        return changed

    # ------------------------------------------------------------------
    # Freigabe steuern
    # ------------------------------------------------------------------
    def start(self, session: Any) -> bool:
        with self._lock:
            if session is None or self._owner is not session:
                return False
            self._active = True
            self._frame = None
            self._seq = 0
            self._ts = 0.0
            self._ts_ms = 0
            self._push_locked({"kind": "state", "active": True})
            return True

    def publish(self, session: Any, jpeg: bytes) -> bool:
        """Nimmt ein Bild nur von der gebundenen Anruf-Sitzung an."""
        if session is None or not isinstance(jpeg, (bytes, bytearray)):
            return False
        raw = bytes(jpeg)
        if len(raw) > self.MAX_FRAME_BYTES or not is_valid_jpeg(raw):
            return False
        with self._lock:
            if self._owner is not session or not self._active:
                return False
            now = time.monotonic()
            self._frame = raw
            self._seq += 1
            self._ts = now
            self._ts_ms = int(now * 1000)
            self._push_locked({
                "kind": "frame",
                "seq": self._seq,
                "ts": now,
                "frame": raw,
            })
            return True

    def stop(self, session: Any = None) -> bool:
        """Beendet die Freigabe und leert den Puffer.

        ``session`` muss, wenn angegeben, die gebundene Sitzung sein. Ohne
        Sitzung darf der Server (Desktop-Beenden-Knopf, nach Auth-Pruefung)
        die Freigabe stoppen.
        """
        with self._lock:
            if session is not None and self._owner is not session:
                return False
            changed = self._clear_locked()
            if changed:
                self._push_locked({"kind": "state", "active": False})
            return True

    def reset(self) -> None:
        with self._lock:
            changed = self._clear_locked()
            self._owner = None
            if changed:
                self._push_locked({"kind": "state", "active": False})

    # ------------------------------------------------------------------
    # Lesen (nur im Speicher)
    # ------------------------------------------------------------------
    def frame_if_active(self, max_age: float = 4.5) -> Optional[bytes]:
        with self._lock:
            if (self._active and self._frame is not None
                    and (time.monotonic() - self._ts) <= max_age):
                return self._frame
        return None

    def snapshot(self, *, include_frame: bool = False) -> Dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            frame = self._frame if (include_frame and self._active) else None
            return {
                "active": bool(self._active),
                "has_frame": self._frame is not None,
                "seq": int(self._seq),
                "bytes": len(self._frame) if self._frame is not None else 0,
                "ts_ms": int(self._ts_ms),
                "age_ms": (int((now - self._ts) * 1000) if self._ts else 0),
                "owner_bound": self._owner is not None,
                "frame": frame,
            }
