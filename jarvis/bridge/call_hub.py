"""Steuerung fuer Anrufe von Jarvis auf dem Handy.

Der Hub merkt sich einen offenen eingehenden Anruf (Anlass, laut/lautlos,
Ablaufzeit), den gerade laufenden Anruf und den letzten automatischen Anruf.
Die Handy-App fragt den offenen Anruf regelmaessig ab und nimmt ihn an oder
lehnt ihn ab. Jarvis nutzt denselben Hub fuer ``call_user`` und
``call_control``.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Optional, Tuple


class CallHub:
    """Thread-sichere Verwaltung fuer eingehende Anrufe und Auflegen."""

    INCOMING_TTL_S = 75.0

    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self._lock = threading.RLock()
        self._pending: Optional[dict[str, Any]] = None
        self._session: Any = None
        self._last_auto_call = 0.0

    # ------------------------------------------------------------------
    # Einstellungen
    # ------------------------------------------------------------------
    def _enabled(self) -> bool:
        return bool(getattr(self.settings, "call_auto_enabled", True))

    def _silent_default(self) -> bool:
        return bool(getattr(self.settings, "call_auto_silent", False))

    def _cooldown_s(self) -> int:
        try:
            minutes = int(getattr(self.settings, "call_auto_cooldown_minutes", 15) or 0)
        except (TypeError, ValueError):
            minutes = 15
        return max(0, minutes) * 60

    def _expire_locked(self) -> None:
        pending = self._pending
        if pending and time.time() > float(pending.get("expires_at") or 0.0):
            self._pending = None

    # ------------------------------------------------------------------
    # Anruf an das Handy stellen
    # ------------------------------------------------------------------
    def request_call(
        self,
        reason: Any = "",
        *,
        source: str = "agent",
        silent: Optional[bool] = None,
    ) -> Tuple[bool, str, Optional[dict[str, Any]]]:
        """Legt einen eingehenden Anruf fuer die Handy-App an.

        ``source='agent'`` unterliegt der Einstellung ``call_auto_enabled``
        und dem Cooldown. ``source='manual'`` (z.B. Test/PC) darf auch bei
        ausgeschalteter Automatik anrufen.
        """
        text = " ".join(str(reason or "").split())[:240]
        if not text:
            return False, "Kein Anrufgrund angegeben.", None
        src = (source or "agent").strip().lower()
        with self._lock:
            self._expire_locked()
            if self._session is not None:
                return False, "Es laeuft bereits ein Anruf.", None
            if src == "agent" and not self._enabled():
                return (
                    False,
                    "Automatische Anrufe von Jarvis sind in den Einstellungen ausgeschaltet.",
                    None,
                )
            if self._pending is not None:
                return False, "Ein Anruf klingelt bereits auf dem Handy.", None
            now = time.time()
            cooldown = self._cooldown_s()
            if src == "agent" and cooldown and self._last_auto_call:
                elapsed = now - self._last_auto_call
                if elapsed < cooldown:
                    wait_min = max(1, int((cooldown - elapsed + 59) // 60))
                    return (
                        False,
                        f"Anruf-Cooldown aktiv: noch etwa {wait_min} Minute(n).",
                        None,
                    )
            if silent is None:
                silent = self._silent_default()
            call = {
                "id": uuid.uuid4().hex[:16],
                "reason": text,
                "silent": bool(silent),
                "source": src,
                "created_at": now,
                "expires_at": now + self.INCOMING_TTL_S,
            }
            self._pending = call
            if src == "agent":
                self._last_auto_call = now
            message = (
                "Anruf wird lautlos auf dem Handy gestellt."
                if call["silent"]
                else "Anruf wird auf dem Handy gestellt."
            )
            return True, message, dict(call)

    # ------------------------------------------------------------------
    # Abfrage durch die Handy-App
    # ------------------------------------------------------------------
    def get_incoming(self) -> Optional[dict[str, Any]]:
        with self._lock:
            self._expire_locked()
            return dict(self._pending) if self._pending else None

    def dismiss(self, call_id: Any = "") -> bool:
        wanted = str(call_id or "").strip()
        with self._lock:
            self._expire_locked()
            if self._pending is None:
                return False
            if wanted and str(self._pending.get("id") or "") != wanted:
                return False
            self._pending = None
            return True

    def take_incoming(self, call_id: Any = "") -> Optional[dict[str, Any]]:
        """Nimmt den offenen Anruf an und entfernt ihn aus der Warteschlange."""
        wanted = str(call_id or "").strip()
        with self._lock:
            self._expire_locked()
            if self._pending is None:
                return None
            if wanted and str(self._pending.get("id") or "") != wanted:
                return None
            call = dict(self._pending)
            self._pending = None
            return call

    # ------------------------------------------------------------------
    # Laufender Anruf
    # ------------------------------------------------------------------
    def attach_session(self, session: Any) -> None:
        with self._lock:
            self._session = session

    def detach_session(self, session: Any) -> None:
        with self._lock:
            if self._session is session:
                self._session = None

    def has_session(self) -> bool:
        with self._lock:
            return self._session is not None

    def current_session(self) -> Any:
        with self._lock:
            return self._session

    def request_hangup(self) -> bool:
        with self._lock:
            session = self._session
        if session is None:
            return False
        try:
            session.request_hangup()
        except Exception:
            return False
        return True
