"""Live-Anruf von der Jarvis-Handy-App (WebSocket /ws/call).

Protokoll:
* Client -> Server: JSON-Steuerung (start, stop, mute, interrupt, ping)
  und binaere Audioframes (16 kHz, Mono, PCM16 little-endian, ~20-40 ms).
* Server -> Client: JSON (ready, state, transcript, reply, audio_start,
  audio_end, audio_stop, error) und binaere WAV-Chunks zwischen
  ``audio_start`` und ``audio_end``.

Die Sprachgrenzen werden mit einer einfachen Energie-/Stille-Erkennung
(VAD) bestimmt. Transkription und Antwort nutzen die vorhandenen Bausteine
(Whisper, Agent, TTS); am PC wird waehrend des Anrufs kein TTS abgespielt.
"""
from __future__ import annotations

import base64
import io
import json
import os
import queue
import re
import tempfile
import threading
import time
import wave
from collections import deque
from typing import Any, Callable, Optional

import numpy as np

from jarvis.bridge.phone_screen import PhoneScreenBuffer
from jarvis.utils.logger import log
from jarvis.voice.hallucination import clean_transcript, is_echo_text

SAMPLE_RATE = 16000
SAMPLE_WIDTH = 2  # PCM16


class VoiceCallSession:
    """Ein Anruf pro WebSocket. Laeuft im Flask-Sock-Worker-Thread."""

    SPEECH_RMS = 0.012
    MIN_UTTERANCE_S = 0.25
    MAX_UTTERANCE_S = 15.0
    SILENCE_S = 0.9
    PRE_ROLL_S = 0.35
    BARGE_IN_FRAMES = 8
    AGENT_TIMEOUT_S = 90.0
    TTS_TIMEOUT_S = 60.0
    # Auflegen per Zuruf (zusaetzlich zum Tool call_control).
    HANGUP_RE = re.compile(
        r"(?i)(?:"
        r"\b(?:leg|lege)\s+(?:mal\s+|bitte\s+)?auf\b|"
        r"\bauflegen\b|"
        r"\b(?:beende|beenden)\s+(?:mal\s+|bitte\s+)?(?:den\s+|das\s+)?(?:anruf|telefonat|gespraech|gespr\u00e4ch)\b|"
        r"\banruf\s+(?:bitte\s+)?(?:beenden|auflegen)\b|"
        r"\b(?:telefonat|gespraech|gespr\u00e4ch)\s+beenden\b|"
        r"\b(?:kannst|koenntest|k\u00f6nntest|willst)\s+du\s+(?:bitte\s+)?auflegen\b|"
        r"\b(?:haeng|h\u00e4ng)\s+(?:bitte\s+)?auf\b"
        r")"
    )

    def __init__(self, bridge: Any, ws: Any, *,
                 transcriber: Any = None, agent: Any = None,
                 tts: Any = None, settings: Any = None,
                 tts_synth: Optional[Callable[[str, str], bool]] = None,
                 speak_speech_on_pc: bool = False,
                 greeting: str = "", incoming_id: str = "",
                 screen_authorized: bool = False) -> None:
        self.bridge = bridge
        self.ws = ws
        self.transcriber = transcriber or getattr(
            getattr(bridge, "window", None), "transcriber", None)
        self.agent = agent or getattr(bridge, "agent", None)
        self.tts = tts or getattr(getattr(bridge, "window", None), "tts", None)
        self.settings = settings or getattr(bridge, "settings", None)
        self._tts_synth_override = tts_synth
        self._speak_on_pc = bool(speak_speech_on_pc)
        # Bildschirmfreigabe nur fuer echte Login-Sitzungen (kein Loopback-
        # oder Leerpasswort-Bypass); der Desktop-Viewer bleibt separat.
        self._screen_authorized = bool(screen_authorized)

        self._send_lock = threading.Lock()
        self._closed = threading.Event()
        self._started = False
        self._muted = False
        self._generation = 0
        self._greeting = str(greeting or "").strip()
        self._incoming_id = str(incoming_id or "").strip()
        self._greeting_started = False
        self._hangup_requested = threading.Event()
        self._ended_sent = False
        self._state_lock = threading.Lock()
        self._speaking_until = 0.0
        # Eigene TTS-Ausgabe der letzten Sekunden fuer Echo-Textabgleich.
        self._recent_tts_text = ""
        self._recent_tts_until = 0.0
        self._tts_discard_logged = 0.0

        # Videoanruf: letztes Kamerabild vom Handy (JPEG) fuer die naechste Frage.
        self._video_lock = threading.Lock()
        self._video_active = False
        self._video_frame: Optional[bytes] = None
        self._video_ts = 0.0
        # Bildschirmfreigabe des Handys im Anruf: nur im Speicher, gebunden
        # an diese authentifizierte Anruf-Sitzung (fuer Bildanalyse UND
        # Desktop-Anzeige ueber /ws/phone-screen).
        self._phone_screen = getattr(bridge, "_phone_screen", None)
        if not isinstance(self._phone_screen, PhoneScreenBuffer):
            self._phone_screen = PhoneScreenBuffer()

        self._audio_lock = threading.Lock()
        self._pre: deque[bytes] = deque()
        self._pre_bytes = 0
        self._utterance: list[bytes] = []
        self._utterance_bytes = 0
        self._speech_frames = 0
        self._silence_frames = 0
        self._in_speech = False
        self._frame_dur = 0.0

        self._turn_q: "queue.Queue[Optional[tuple[int, bytes]]]" = queue.Queue(maxsize=4)
        self._worker: Optional[threading.Thread] = None
        self._reply_event = threading.Event()
        self._reply_lock = threading.Lock()
        self._reply_text = ""
        self._reply_error = ""
        self._agent_connected = False
        self._call_active_prev = bool(getattr(bridge, "_call_active", False))

    # ------------------------------------------------------------------
    # Senden
    # ------------------------------------------------------------------
    def _send_json(self, payload: dict) -> None:
        if self._closed.is_set():
            return
        try:
            with self._send_lock:
                self.ws.send(json.dumps(payload, ensure_ascii=False))
        except Exception:
            self._closed.set()

    def _send_bytes(self, data: bytes) -> bool:
        if self._closed.is_set():
            return False
        try:
            with self._send_lock:
                self.ws.send(data)
            return True
        except Exception:
            self._closed.set()
            return False

    def _log(self, level: str, message: str, *args: Any) -> None:
        getattr(log, level)(message, *args)

    # ------------------------------------------------------------------
    # Lebenszyklus
    # ------------------------------------------------------------------
    def _connect_agent(self) -> None:
        if self.agent is None:
            return
        try:
            from PySide6.QtCore import Qt

            def on_reply(text: str) -> None:
                if self._closed.is_set():
                    return
                with self._reply_lock:
                    self._reply_text = str(text or "")
                self._reply_event.set()

            def on_error(message: str) -> None:
                if self._closed.is_set():
                    return
                with self._reply_lock:
                    self._reply_error = str(message or "")
                self._reply_event.set()

            self.agent.reply_ready.connect(on_reply, Qt.DirectConnection)
            self.agent.error_occurred.connect(on_error, Qt.DirectConnection)
            self._reply_slot = on_reply
            self._error_slot = on_error
            self._agent_connected = True
        except Exception as exc:
            self._log("warning", "Anruf: Agent-Signal nicht verbunden: %s", exc)

    def _disconnect_agent(self) -> None:
        if not self._agent_connected or self.agent is None:
            return
        try:
            self.agent.reply_ready.disconnect(getattr(self, "_reply_slot", None))
        except Exception:
            pass
        try:
            self.agent.error_occurred.disconnect(getattr(self, "_error_slot", None))
        except Exception:
            pass
        self._agent_connected = False

    def _set_pc_call_active(self, active: bool) -> None:
        try:
            setattr(self.bridge, "_call_active", bool(active))
        except Exception:
            pass
        win = getattr(self.bridge, "window", None)
        if win is not None:
            try:
                setattr(win, "_call_active", bool(active))
            except Exception:
                pass

    def request_hangup(self) -> None:
        """Auflegen anfordern (durch Tool call_control oder Nutzerwunsch)."""
        self._hangup_requested.set()
        self._log("info", "Anruf: Auflegen angefordert")

    @classmethod
    def _is_hangup_phrase(cls, text: str) -> bool:
        return bool(cls.HANGUP_RE.search(str(text or "")))

    @classmethod
    def _is_stop_phrase(cls, text: str) -> bool:
        """'Stop', 'stopp', 'halt', 'sei still' brechen nur die Antwort ab."""
        norm = re.sub(r"[^a-z\u00e4\u00f6\u00fc\u00df ]+", " ",
                      str(text or "").lower()).strip()
        norm = re.sub(r"\s+", " ", norm)
        if norm in ("stop", "stopp", "stopp mal", "stop mal", "halt",
                    "halt mal", "halt stop", "ruhe", "sei still", "sei ruhig",
                    "abbrechen", "abbruch", "cancel", "jarvis stop",
                    "jarvis stopp", "jarvis halt"):
            return True
        try:
            from jarvis.voice.controller import looks_like_stop_command
            return bool(looks_like_stop_command(text))
        except Exception:
            return False

    def _end_call(self, by: str = "jarvis") -> None:
        """Sendet 'ended', schliesst den WebSocket und beendet den Anruf."""
        if self._ended_sent:
            return
        self._ended_sent = True
        self._send_json({"type": "ended", "by": by})
        with self._state_lock:
            self._generation += 1
        self._closed.set()
        try:
            close = getattr(self.ws, "close", None)
            if callable(close):
                close()
        except Exception:
            pass

    def run(self) -> None:
        self._set_pc_call_active(True)
        if self._screen_authorized:
            try:
                self._phone_screen.bind_session(self)
            except Exception as exc:
                self._log("warning", "Anruf: Bildschirm-Puffer nicht bindbar: %s", exc)
        else:
            self._log("info", "Anruf: Bildschirmfreigabe nicht freigegeben (keine Login-Sitzung)")
        hub = getattr(self.bridge, "_call_hub", None)
        if hub is not None:
            try:
                hub.attach_session(self)
            except Exception:
                pass
        self._connect_agent()
        self._worker = threading.Thread(
            target=self._worker_loop, daemon=True, name="jarvis-call-worker")
        self._worker.start()
        self._send_json({"type": "ready", "state": "listening"})
        try:
            while not self._closed.is_set():
                msg = self.ws.receive()
                if msg is None:
                    break
                if isinstance(msg, (bytes, bytearray)):
                    self._on_audio(bytes(msg))
                else:
                    if not self._on_control(str(msg)):
                        break
        except Exception as exc:
            if not self._closed.is_set():
                self._log("info", "Anruf-Verbindung beendet: %s", exc)
        finally:
            self.close()

    def close(self) -> None:
        if self._closed.is_set() and self._worker is None:
            return
        self._closed.set()
        with self._state_lock:
            self._generation += 1
        self._stop_tts()
        self._disconnect_agent()
        with self._video_lock:
            self._video_active = False
            self._video_frame = None
            self._video_ts = 0.0
        try:
            self._phone_screen.unbind_session(self)
        except Exception as exc:
            self._log("warning", "Anruf: Bildschirm-Puffer nicht leerbar: %s", exc)
        try:
            self._turn_q.put_nowait(None)
        except Exception:
            pass
        worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=1.5)
        self._worker = None
        hub = getattr(self.bridge, "_call_hub", None)
        if hub is not None:
            try:
                hub.detach_session(self)
            except Exception:
                pass
        self._set_pc_call_active(self._call_active_prev)
        self._send_json({"type": "state", "state": "ended"})

    # ------------------------------------------------------------------
    # Steuerung vom Client
    # ------------------------------------------------------------------
    def _on_control(self, raw: str) -> bool:
        try:
            data = json.loads(raw)
        except Exception:
            return True
        if not isinstance(data, dict):
            return True
        typ = str(data.get("type", "")).lower()
        if typ == "start":
            self._started = True
            self._send_json({"type": "state",
                             "state": "muted" if self._muted else "listening"})
            self._start_greeting()
        elif typ == "stop":
            return False
        elif typ == "mute":
            self._muted = bool(data.get("muted", True))
            self._send_json({"type": "state",
                             "state": "muted" if self._muted else "listening"})
        elif typ == "interrupt":
            self._interrupt(send_stop=True)
        elif typ == "ping":
            self._send_json({"type": "pong"})
        elif typ in ("video_start", "video_on"):
            with self._video_lock:
                self._video_active = True
            self._send_json({"type": "video_state", "active": True})
        elif typ in ("video_stop", "video_off"):
            with self._video_lock:
                self._video_active = False
                self._video_frame = None
                self._video_ts = 0.0
            self._send_json({"type": "video_state", "active": False})
        elif typ == "video_frame":
            data_b64 = data.get("data")
            if isinstance(data_b64, str) and 0 < len(data_b64) <= 900000:
                try:
                    raw = base64.b64decode(data_b64)
                except Exception:
                    raw = b""
                # Nur echte JPEG-Bilder akzeptieren.
                if raw[:2] == b"\xff\xd8" and len(raw) > 200:
                    with self._video_lock:
                        self._video_active = True
                        self._video_frame = raw
                        self._video_ts = time.monotonic()
        elif typ in ("phone_screen_start", "phone_screen_on"):
            if not self._screen_authorized or not self._phone_screen.start(self):
                self._log("warning",
                          "Handy-Bildschirmfreigabe: Start von nicht angemeldeter "
                          "oder fremder Quelle abgelehnt")
                return True
            self._log("info", "Handy-Bildschirmfreigabe gestartet")
            self._send_json({"type": "phone_screen_state", "active": True})
        elif typ in ("phone_screen_stop", "phone_screen_off"):
            self._phone_screen.stop(self)
            self._log("info", "Handy-Bildschirmfreigabe beendet")
            self._send_json({"type": "phone_screen_state", "active": False})
        elif typ == "phone_screen_frame":
            if not self._screen_authorized:
                self._log("warning",
                          "Handy-Bildschirmfreigabe: Frame von nicht angemeldeter "
                          "Quelle abgelehnt")
                return True
            data_b64 = data.get("data")
            if (isinstance(data_b64, str)
                    and 0 < len(data_b64) <= PhoneScreenBuffer.MAX_B64_CHARS):
                try:
                    raw = base64.b64decode(data_b64)
                except Exception:
                    raw = b""
                if raw and not self._phone_screen.publish(self, raw):
                    self._log("warning",
                              "Handy-Bildschirmfreigabe: ungueltiges Bild oder "
                              "nicht gebundene Sitzung verworfen")
        return True

    def _current_video_frame(self, max_age: float = 4.0) -> Optional[bytes]:
        """Aktuelles Kamerabild aus dem Videoanruf (oder None)."""
        with self._video_lock:
            if (self._video_active and self._video_frame is not None
                    and (time.monotonic() - self._video_ts) <= max_age):
                return self._video_frame
        return None

    def _current_screen_frame(self, max_age: float = 4.5) -> Optional[bytes]:
        """Aktueller Screenshot des Handy-Bildschirms aus der Freigabe."""
        if (not self._screen_authorized
                or not self._phone_screen.is_owner(self)):
            return None
        return self._phone_screen.frame_if_active(max_age=max_age)

    def stop_phone_screen(self) -> bool:
        """Beendet die Freigabe auf Wunsch der Desktop-Anzeige."""
        if not self._screen_authorized:
            return False
        stopped = self._phone_screen.stop(self)
        if stopped:
            self._log("info", "Handy-Bildschirmfreigabe vom Desktop beendet")
            if not self._closed.is_set():
                self._send_json({"type": "phone_screen_state", "active": False})
        return stopped

    def _submit_turn(self, text: str, origin: str = "call-stt") -> None:
        """Reicht den Transkript-Text beim Agenten ein - mit Bild, falls
        die Handy-Kamera oder Handy-Bildschirmfreigabe im Anruf aktiv ist."""
        screen = self._current_screen_frame()
        frame = screen if screen else self._current_video_frame()
        is_screen = bool(screen)
        image_path: Optional[str] = None
        if frame:
            try:
                fd, image_path = tempfile.mkstemp(
                    prefix="jarvis_call_screen_" if is_screen else "jarvis_call_cam_",
                    suffix=".jpg")
                with os.fdopen(fd, "wb") as fh:
                    fh.write(frame)
            except Exception as exc:
                self._log("warning", "Anruf: Bild nicht speicherbar: %s", exc)
                image_path = None
        if is_screen:
            vision_hint = (
                "\n(Bild des Handy-Bildschirms aus der Bildschirmfreigabe im "
                "Anruf ist angehaengt. Beziehe dich kurz darauf, wenn der Nutzer "
                "etwas auf seinem Handy zeigt oder fragt.)"
            )
            analyze_prompt = (
                "Beschreibe kurz und sachlich, was auf diesem Screenshot vom "
                "Handy-Bildschirm zu sehen ist. Antworte auf Deutsch."
            )
            image_tag = "Handy-Bildschirm"
        else:
            vision_hint = (
                "\n(Bild der Handykamera aus dem Videoanruf ist angehaengt. "
                "Beziehe dich kurz darauf, wenn der Nutzer etwas zeigt oder fragt.)"
            )
            analyze_prompt = (
                "Beschreibe kurz und sachlich, was auf diesem Kamerabild "
                "vom Handy zu sehen ist. Antworte auf Deutsch."
            )
            image_tag = "Kamerabild vom Handy"
        try:
            if image_path and bool(getattr(self.agent, "_vision_ok", False)):
                self.agent.submit_image(
                    image_path,
                    user_text=text + vision_hint,
                    source="call",
                    origin=origin,
                )
            elif image_path:
                # Hauptmodell kann keine Bilder sehen: Bild kurz beschreiben lassen.
                extra = ""
                try:
                    from jarvis.tools import image_tools

                    ok_img, desc = image_tools.analyze_image(image_path, analyze_prompt)
                    if ok_img and desc:
                        extra = f"\n[{image_tag}: {desc}]"
                except Exception as exc:
                    self._log("warning", "Anruf: Bild-Analyse fehlgeschlagen: %s", exc)
                self.agent.submit(text + extra, source="call", origin=origin)
            else:
                self.agent.submit(text, source="call", origin=origin)
        finally:
            if image_path:
                try:
                    os.remove(image_path)
                except OSError:
                    pass

    def _start_greeting(self) -> None:
        """Begruessung bei einem eingehenden Anruf von Jarvis."""
        if not self._greeting or self._greeting_started:
            return
        self._greeting_started = True
        threading.Thread(
            target=self._greet, daemon=True, name="jarvis-call-greeting"
        ).start()

    def _greet(self) -> None:
        generation = self._generation
        if not self._is_current(generation):
            return
        self._send_json({"type": "state", "state": "thinking"})
        self._send_json({"type": "reply", "text": self._greeting})
        self._speak_reply(self._greeting, generation)

    def _interrupt(self, send_stop: bool = False) -> None:
        with self._state_lock:
            self._generation += 1
            self._speaking_until = 0.0
        self._stop_tts()
        # Laufende Agent-/Tool-Arbeit wirklich abbrechen (nicht nur TTS) -
        # sonst blockiert der naechste Turn bis zu 90 s auf is_busy und alte
        # Antworten landen im neuen Turn.
        agent = self.agent
        if agent is not None:
            try:
                agent.request_cancel()
            except Exception:
                pass
        self._reply_event.clear()
        with self._reply_lock:
            self._reply_text = ""
            self._reply_error = ""
        if send_stop:
            self._send_json({"type": "audio_stop"})
            self._send_json({"type": "state", "state": "listening"})

    def _stop_tts(self) -> None:
        tts = self.tts
        if tts is not None:
            try:
                stop = getattr(tts, "stop", None)
                if callable(stop):
                    stop()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Audio-Eingang und VAD
    # ------------------------------------------------------------------
    def _recent_tts_echo(self, text: str) -> bool:
        """True, wenn der Text die eigene TTS-Ausgabe der letzten Sekunden ist."""
        with self._state_lock:
            spoken = self._recent_tts_text
            until = self._recent_tts_until
        if not spoken or time.monotonic() > until + 1.5:
            return False
        return is_echo_text(text, spoken)

    def _on_audio(self, chunk: bytes) -> None:
        if self._closed.is_set() or not self._started or self._muted:
            return
        if len(chunk) < 2:
            return
        if len(chunk) % 2:
            chunk = chunk[:-1]
        try:
            pcm = np.frombuffer(chunk, dtype="<i2").astype(np.float32) / 32768.0
        except Exception:
            return
        if pcm.size == 0:
            return
        rms = float(np.sqrt(np.mean(pcm * pcm)) + 1e-9)
        frame_dur = pcm.size / float(SAMPLE_RATE)
        self._frame_dur = frame_dur
        now = time.monotonic()
        speaking_now = now < self._speaking_until
        if speaking_now:
            # Waehrend der eigenen Sprachausgabe wird kein Mikrofon-Audio
            # gesammelt oder transkribiert (Echo-Schutz). Der Nutzer kann
            # ueber den Interrupt-Knopf unterbrechen.
            with self._audio_lock:
                self._pre.clear()
                self._pre_bytes = 0
                self._utterance = []
                self._utterance_bytes = 0
                self._speech_frames = 0
                self._silence_frames = 0
                self._in_speech = False
            if now - self._tts_discard_logged > 5.0:
                self._tts_discard_logged = now
                self._log("info", "Anruf: Mikrofon waehrend TTS verworfen")
            return

        finalize: Optional[bytes] = None
        barge_in = False
        with self._audio_lock:
            if not self._in_speech:
                self._pre.append(chunk)
                self._pre_bytes += len(chunk)
                max_pre = int(self.PRE_ROLL_S * SAMPLE_RATE) * SAMPLE_WIDTH
                while self._pre_bytes > max_pre and len(self._pre) > 1:
                    self._pre_bytes -= len(self._pre.popleft())
                if rms >= self.SPEECH_RMS:
                    self._speech_frames += 1
                    if self._speech_frames >= 2:
                        self._in_speech = True
                        self._silence_frames = 0
                        self._utterance = list(self._pre)
                        self._utterance_bytes = self._pre_bytes
                        self._pre.clear()
                        self._pre_bytes = 0
                else:
                    self._speech_frames = 0
            else:
                self._utterance.append(chunk)
                self._utterance_bytes += len(chunk)
                if rms >= self.SPEECH_RMS:
                    self._silence_frames = 0
                else:
                    self._silence_frames += 1
                if speaking_now and self._speech_frames >= 0:
                    # Anhaltende Sprache waehrend der Ausgabe = Barge-In.
                    if self._silence_frames == 0:
                        self._speech_frames += 1
                    if self._speech_frames >= self.BARGE_IN_FRAMES:
                        barge_in = True
                        self._speech_frames = 0
                elif self._silence_frames == 0:
                    self._speech_frames = 0
                duration = self._utterance_bytes / (SAMPLE_RATE * SAMPLE_WIDTH)
                if (self._silence_frames * frame_dur >= self.SILENCE_S
                        or duration >= self.MAX_UTTERANCE_S):
                    if duration >= self.MIN_UTTERANCE_S:
                        finalize = b"".join(self._utterance)
                    self._utterance = []
                    self._utterance_bytes = 0
                    self._in_speech = False
                    self._speech_frames = 0
                    self._silence_frames = 0
        if barge_in:
            self._interrupt(send_stop=True)
        if finalize:
            generation = self._generation
            try:
                self._turn_q.put_nowait((generation, finalize))
            except queue.Full:
                self._send_json({"type": "error",
                                 "error": "Zu viele Anfragen gleichzeitig."})

    # ------------------------------------------------------------------
    # Turn-Verarbeitung (STT -> Agent -> TTS)
    # ------------------------------------------------------------------
    def _worker_loop(self) -> None:
        while not self._closed.is_set():
            try:
                item = self._turn_q.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                break
            generation, audio = item
            if generation != self._generation or self._closed.is_set():
                continue
            try:
                self._process_turn(generation, audio)
            except Exception as exc:
                self._log("warning", "Anruf-Turn fehlgeschlagen: %s", exc)
                if generation == self._generation:
                    self._send_json({"type": "error",
                                     "error": "Anfrage konnte nicht verarbeitet werden."})
                    self._send_json({"type": "state", "state": "listening"})

    def _is_current(self, generation: int) -> bool:
        return (not self._closed.is_set()
                and generation == self._generation)

    def _process_turn(self, generation: int, audio_pcm: bytes) -> None:
        if self.transcriber is None:
            self._send_json({"type": "error",
                             "error": "Spracherkennung ist nicht verfügbar."})
            return
        self._send_json({"type": "state", "state": "thinking"})
        pcm = np.frombuffer(audio_pcm, dtype="<i2").astype(np.float32) / 32768.0
        lang = str(getattr(self.settings, "stt_language", "de") or "de")
        try:
            text = self.transcriber.transcribe(pcm, language=lang)
        except Exception as exc:
            self._log("warning", "Anruf-Spracherkennung fehlgeschlagen: %s", exc)
            if self._is_current(generation):
                self._send_json({"type": "error",
                                 "error": f"Spracherkennung fehlgeschlagen: {exc}"})
                self._send_json({"type": "state", "state": "listening"})
            return
        text = str(text or "").strip()
        if not self._is_current(generation):
            return
        if not text:
            self._send_json({"type": "error",
                             "error": "Keine Sprache erkannt. Bitte noch einmal sprechen."})
            self._send_json({"type": "state", "state": "listening"})
            return
        # Zweite Verteidigungslinie: Stille/Rauschen/Floskeln auch dann
        # filtern, wenn der Transcriber (z.B. Test-Fake oder Cloud-Fallback)
        # selbst nichts gefiltert hat.
        text = clean_transcript(text, audio=pcm, logger=log)
        if not text:
            self._send_json({"type": "state", "state": "listening"})
            return
        if self._recent_tts_echo(text):
            self._log("info", "Anruf: Echo der Sprachausgabe verworfen: %r",
                      text[:80])
            self._send_json({"type": "state", "state": "listening"})
            return
        self._send_json({"type": "transcript", "text": text})
        try:
            if hasattr(self.bridge, "_log_web_message"):
                self.bridge._log_web_message("DU", text)
            if hasattr(self.bridge, "_emit"):
                self.bridge._emit("user", text=text)
        except Exception:
            pass

        if self._is_stop_phrase(text):
            # Nur abbrechen (kein neuer Agent-Auftrag, kein Auflegen).
            if self.agent is not None:
                try:
                    self.agent.request_cancel()
                except Exception:
                    pass
            self._send_json({"type": "state", "state": "listening"})
            return

        if self._is_hangup_phrase(text):
            reply = "Alles klar, ich lege auf. Bis bald."
            self._send_json({"type": "reply", "text": reply})
            self._speak_reply(reply, generation)
            self._end_call("user")
            return

        if self.agent is None:
            self._send_json({"type": "error",
                             "error": "Der Agent ist nicht verfügbar."})
            return
        # Warten, falls ein unterbrochener Durchlauf noch beschaeftigt ist.
        wait_until = time.monotonic() + self.AGENT_TIMEOUT_S
        while self._is_current(generation) and getattr(self.agent, "is_busy", False):
            if time.monotonic() > wait_until:
                self._send_json({"type": "error",
                                 "error": "Jarvis ist noch beschaeftigt. Bitte kurz warten."})
                return
            time.sleep(0.1)
        if not self._is_current(generation):
            return
        with self._reply_lock:
            self._reply_text = ""
            self._reply_error = ""
        self._reply_event.clear()
        try:
            self._submit_turn(text, origin="call-stt")
        except Exception as exc:
            self._log("warning", "Anruf-Agent-Fehler: %s", exc)
            if self._is_current(generation):
                self._send_json({"type": "error",
                                 "error": f"Anfrage fehlgeschlagen: {exc}"})
                self._send_json({"type": "state", "state": "listening"})
            return
        reply = ""
        error = ""
        deadline = time.monotonic() + self.AGENT_TIMEOUT_S
        while self._is_current(generation):
            if self._reply_event.wait(0.1):
                with self._reply_lock:
                    reply = self._reply_text.strip()
                    error = self._reply_error.strip()
                break
            if time.monotonic() > deadline:
                error = "Jarvis hat nicht rechtzeitig geantwortet."
                break
        if not self._is_current(generation):
            return
        if not reply:
            self._send_json({"type": "error",
                             "error": error or "Jarvis hat keine Antwort geliefert."})
            self._send_json({"type": "state", "state": "listening"})
            return
        self._send_json({"type": "reply", "text": reply})
        self._speak_reply(reply, generation)
        if self._hangup_requested.is_set() and self._is_current(generation):
            # Tool call_control(action='hangup') wurde waehrend der Antwort
            # ausgefuehrt: Antwort noch vorlesen, dann sauber auflegen.
            self._end_call("jarvis")

    def _speak_reply(self, reply: str, generation: int) -> bool:
        """Synthetisiert die Antwort und sendet sie als WAV-Chunks."""
        wav = self._synthesize(reply, generation)
        if not self._is_current(generation):
            return False
        if not wav:
            if self._is_current(generation):
                self._send_json({"type": "error",
                                 "error": "Sprachausgabe fehlgeschlagen. Die Antwort steht als Text bereit."})
                self._send_json({"type": "state", "state": "listening"})
            return False
        duration = self._wav_duration(wav)
        now = time.monotonic()
        with self._state_lock:
            self._speaking_until = now + max(0.4, duration) + 0.2
            self._recent_tts_text = (
                (self._recent_tts_text + " " + str(reply or "")).strip()[-800:]
            )
            self._recent_tts_until = max(
                self._recent_tts_until, now + duration + 3.0)
        self._send_json({"type": "state", "state": "speaking"})
        self._send_json({"type": "audio_start", "mime": "audio/wav",
                         "len": len(wav), "turn": generation})
        chunk_size = 8192
        for offset in range(0, len(wav), chunk_size):
            if not self._is_current(generation):
                self._send_json({"type": "audio_stop"})
                return False
            if not self._send_bytes(wav[offset:offset + chunk_size]):
                return False
        if self._is_current(generation):
            self._send_json({"type": "audio_end", "turn": generation})
            self._send_json({"type": "state", "state": "listening"})
            return True
        return False

    def _synthesize(self, text: str, generation: int) -> Optional[bytes]:
        if not bool(getattr(self.settings, "tts_enabled", True)):
            return None
        clean = (text or "").strip()[:1500]
        if not clean:
            return None
        fd, path = tempfile.mkstemp(suffix=".wav", prefix="jarvis_call_tts_")
        os.close(fd)
        try:
            ok = False
            synth = self._tts_synth_override
            if synth is not None:
                ok = bool(synth(clean, path))
            else:
                if self.tts is None:
                    return None
                try:
                    from jarvis.bridge.web_bridge import WebBridge

                    ok = bool(WebBridge._synthesize_via_subprocess(
                        clean, path, self.tts))
                except Exception:
                    ok = False
            if not self._is_current(generation):
                return None
            if ok and os.path.isfile(path) and os.path.getsize(path) > 100:
                with open(path, "rb") as fh:
                    return fh.read()
            return None
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    @staticmethod
    def _wav_duration(data: bytes) -> float:
        try:
            with wave.open(io.BytesIO(data), "rb") as wav:
                rate = wav.getframerate() or SAMPLE_RATE
                frames = wav.getnframes()
                if rate > 0 and frames > 0:
                    return frames / float(rate)
        except Exception:
            pass
        # Grobe Schaetzung, falls der Header ungewoehnlich ist.
        return max(0.5, len(data) / float(SAMPLE_RATE * SAMPLE_WIDTH))
