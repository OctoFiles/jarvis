"""Satelliten-Server: macht den Laptop zum Remote-Mikrofon und -Lautsprecher.

Architektur
-----------
Der **Haupt-PC** (dieser Prozess) rechnet alles: Whisper-Transkription, LLM,
Tool-Ausfuehrung und TTS-Synthese. Der **Laptop** ist nur Ein-/Ausgabestation:

    Laptop-Mikrofon --WAV/Base64--> Haupt-PC
                                    |-- faster-whisper (STT)
                                    |-- LM Studio (streaming)
                                    |-- Tool-System
                                    '-- Piper/SAPI (TTS)
    Laptop-Lautsprecher <--Text-Chunks + WAV--' 

Transport ist ein WebSocket (FastAPI/uvicorn). Der Server laeuft in einem
eigenen Thread mit eigenem asyncio-Loop und blockiert die PySide6-GUI nie.

Aktivierung in ``%APPDATA%/Jarvis/data/config.json`` (bzw. JarvisData/data):

    "satellite_enabled": true,
    "satellite_port": 8542,
    "satellite_token": "geheim",     // optional, nur privates Netz!
    "satellite_tts": true

oder Start mit ``python main.py --satellite``.
"""
from __future__ import annotations

import asyncio
import os
import queue
import re
import tempfile
import threading
import uuid
from typing import Dict, Optional

from PySide6.QtCore import Qt

from jarvis.net import protocol as proto
from jarvis.utils.logger import log


class SatelliteServer:
    """Verbindet WebSocket-Clients mit dem laufenden Jarvis-Agenten."""

    def __init__(self, settings, window) -> None:
        self.settings = settings
        self.window = window
        self.agent = window.agent
        self.host = str(getattr(settings, "satellite_host", "0.0.0.0") or "0.0.0.0")
        self.port = int(getattr(settings, "satellite_port", 8542))
        self.token = str(getattr(settings, "satellite_token", "") or "")
        self.tts_enabled = bool(getattr(settings, "satellite_tts", True))

        self._app = None
        self._server = None
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._loop_ready = threading.Event()
        self._started = False

        self._clients: Dict[str, object] = {}   # client_id -> WebSocket
        self._client_lock = threading.Lock()
        self._active: Optional[str] = None      # Client, der die Antwort erwartet
        self._active_lock = threading.Lock()
        self._pending_confirm = None

        # TTS-Reihenfolge: Saetze werden waehrend der Generierung synthetisiert
        # und muessen in EXAKTER Reihenfolge beim Client ankommen. Ein einzelner
        # Worker-Thread mit Queue garantiert das (keine parallelen WAVs).
        self._tts_queue: "queue.Queue" = queue.Queue()
        self._tts_thread: Optional[threading.Thread] = None
        self._tts_buf = ""
        self._tts_spoke = False
        self._tts_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._started:
            return
        try:
            import fastapi  # noqa: F401
            import uvicorn  # noqa: F401
        except ImportError as exc:
            log.error(
                "Satelliten-Server nicht gestartet: fastapi/uvicorn fehlen (%s). "
                "Bitte 'pip install fastapi uvicorn websockets' ausfuehren.", exc,
            )
            return
        try:
            self._build_app()
        except ImportError as exc:
            log.error(
                "Satelliten-Server: WebSocket-Unterstuetzung fehlt (%s). "
                "Bitte 'pip install websockets' ausfuehren.", exc,
            )
            return
        self._started = True
        self.agent.add_confirmation_provider(self._confirmation_provider)
        self.agent.reply_stream.connect(self._on_reply_stream, Qt.DirectConnection)
        self.agent.reply_ready.connect(self._on_reply_ready, Qt.DirectConnection)
        self.agent.thought_ready.connect(self._on_thought, Qt.DirectConnection)
        self.agent.status_message.connect(self._on_status, Qt.DirectConnection)
        self.agent.tool_finished.connect(self._on_tool, Qt.DirectConnection)
        self.agent.error_occurred.connect(self._on_error, Qt.DirectConnection)
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="jarvis-satellite",
        )
        self._thread.start()
        self._tts_thread = threading.Thread(
            target=self._tts_worker, daemon=True, name="jarvis-satellite-tts",
        )
        self._tts_thread.start()
        log.info("Satelliten-Server gestartet auf %s:%s", self.host, self.port)

    def shutdown(self) -> None:
        if not self._started:
            return
        self._started = False
        for signal, slot in (
            (self.agent.reply_stream, self._on_reply_stream),
            (self.agent.reply_ready, self._on_reply_ready),
            (self.agent.thought_ready, self._on_thought),
            (self.agent.status_message, self._on_status),
            (self.agent.tool_finished, self._on_tool),
            (self.agent.error_occurred, self._on_error),
        ):
            try:
                signal.disconnect(slot)
            except Exception:
                pass
        self._remove_confirmation_provider()
        server = self._server
        loop = self._loop
        if server is not None and loop is not None:
            try:
                loop.call_soon_threadsafe(setattr, server, "should_exit", True)
            except Exception:
                pass
        try:
            self._tts_queue.put(None)
        except Exception:
            pass
        log.info("Satelliten-Server gestoppt")

    def _remove_confirmation_provider(self) -> None:
        providers = getattr(self.agent, "confirmation_provider", None)
        if providers is None:
            return
        if isinstance(providers, (list, tuple)):
            rest = [p for p in providers if p != self._confirmation_provider]
            self.agent.confirmation_provider = rest or None
        elif providers == self._confirmation_provider:
            self.agent.confirmation_provider = None

    def _run(self) -> None:
        import uvicorn

        try:
            config = uvicorn.Config(
                self._app, host=self.host, port=self.port,
                log_level="warning", access_log=False,
                ws_max_size=64 * 1024 * 1024,
            )
            server = uvicorn.Server(config)
            self._server = server
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            self._loop_ready.set()
            loop.run_until_complete(server.serve())
        except Exception:
            log.exception("Satelliten-Server abgestuerzt")
        finally:
            self._loop_ready.set()

    # ------------------------------------------------------------------
    # FastAPI-App
    # ------------------------------------------------------------------
    def _build_app(self) -> None:
        from fastapi import FastAPI, WebSocket

        app = FastAPI(title="Jarvis Satellite", docs_url=None, redoc_url=None)

        @app.get("/health")
        async def health():
            return {
                "ok": True,
                "clients": len(self._clients),
                "model": getattr(self.settings, "model_name", ""),
                "busy": self.agent.is_busy,
            }

        @app.websocket(proto.WS_PATH)
        async def ws_endpoint(websocket: WebSocket):
            await self._handle_ws(websocket)

        self._app = app

    # ------------------------------------------------------------------
    # WebSocket-Handling (laufen im uvicorn-Event-Loop)
    # ------------------------------------------------------------------
    async def _handle_ws(self, websocket) -> None:
        from fastapi import WebSocketDisconnect

        await websocket.accept()
        if self.token:
            provided = str(websocket.query_params.get("token", ""))
            if provided != self.token:
                try:
                    await websocket.send_json({
                        "type": proto.S_ERROR,
                        "text": "Token ungueltig.",
                    })
                except Exception:
                    pass
                await websocket.close(code=4401)
                return

        client_id = uuid.uuid4().hex
        with self._client_lock:
            self._clients[client_id] = websocket
        log.info("Satellit-Client verbunden (%s), %d aktiv",
                 client_id[:6], len(self._clients))
        await self._direct(client_id, {
            "type": proto.S_READY,
            "client_id": client_id,
            "model": getattr(self.settings, "model_name", ""),
        })
        try:
            while True:
                raw = await websocket.receive_text()
                await self._on_message(client_id, raw)
        except WebSocketDisconnect:
            pass
        except Exception:
            log.warning("Satellit-Client-Verbindung beendet", exc_info=True)
        finally:
            with self._client_lock:
                self._clients.pop(client_id, None)
            with self._active_lock:
                if self._active == client_id:
                    self._active = None
            log.info("Satellit-Client getrennt (%s)", client_id[:6])

    async def _on_message(self, client_id: str, raw: str) -> None:
        msg = proto.decode(raw)
        mtype = str(msg.get("type", ""))

        if mtype == proto.C_PING:
            await self._direct(client_id, {"type": proto.S_PONG})
            return

        if mtype == proto.C_TEXT:
            text = str(msg.get("text", "")).strip()[:4000]
            if text:
                self._set_active(client_id)
                await self._direct(client_id, {"type": proto.S_USER, "text": text})
                self._submit(text)
            return

        if mtype == proto.C_AUDIO:
            data = proto.decode_audio(msg)
            if data:
                self._set_active(client_id)
                threading.Thread(
                    target=self._transcribe_and_submit,
                    args=(client_id, data),
                    daemon=True, name="jarvis-satellite-stt",
                ).start()
            return

        if mtype == proto.C_CANCEL:
            self.agent.request_cancel()
            self._reset_tts_turn()
            return

        if mtype == proto.C_CONFIRM:
            self._resolve_confirm(msg)
            return

    # ------------------------------------------------------------------
    # Anfragen an den Agenten
    # ------------------------------------------------------------------
    def _submit(self, text: str) -> None:
        try:
            self._reset_tts_turn()
            self.agent.submit(text, source="satellite", origin="satellite-stt")
        except Exception:
            log.exception("Satelliten-Anfrage konnte nicht uebergeben werden")

    def _reset_tts_turn(self) -> None:
        """Verwirft noch nicht gesprochene Saetze der vorherigen Antwort."""
        with self._tts_lock:
            self._tts_buf = ""
            self._tts_spoke = False
        while True:
            try:
                self._tts_queue.get_nowait()
            except queue.Empty:
                break

    def _transcribe_and_submit(self, client_id: str, data: bytes) -> None:
        path = None
        try:
            transcriber = getattr(self.window, "transcriber", None)
            if transcriber is None:
                self._send(client_id, {
                    "type": proto.S_ERROR,
                    "text": "Spracherkennung ist nicht verfuegbar.",
                })
                return
            fd, path = tempfile.mkstemp(suffix=".wav", prefix="jarvis_sat_")
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            language = getattr(self.settings, "stt_language", "de")
            text = transcriber.transcribe_file(path, language=language)
            text = (text or "").strip()
            if not text:
                self._send(client_id, {
                    "type": proto.S_ERROR,
                    "text": "Keine Sprache erkannt - bitte noch einmal.",
                })
                return
            self._send(client_id, {"type": proto.S_TRANSCRIPT, "text": text})
            self._set_active(client_id)
            self._submit(text)
        except Exception as exc:
            log.exception("Satelliten-Transkription fehlgeschlagen")
            self._send(client_id, {
                "type": proto.S_ERROR,
                "text": f"Spracherkennung fehlgeschlagen: {exc}",
            })
        finally:
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Agent -> Client (werden im Agenten-Thread aufgerufen)
    # ------------------------------------------------------------------
    def _on_reply_stream(self, chunk: str) -> None:
        client_id = self._active_id()
        if not client_id or not chunk:
            return
        self._send(client_id, {"type": proto.S_CHUNK, "text": chunk})
        if not self.tts_enabled:
            return
        # Saetze schon waehrend der Generierung synthetisieren -> der Laptop
        # beginnt zu sprechen, bevor das Modell fertig ist.
        sentences = []
        with self._tts_lock:
            self._tts_buf += chunk
            while True:
                match = re.search(r"[.!?…](\s|$)", self._tts_buf)
                if not match:
                    break
                sentence = self._tts_buf[:match.end()].strip()
                self._tts_buf = self._tts_buf[match.end():]
                if len(sentence) >= 2:
                    sentences.append(sentence)
            if sentences:
                self._tts_spoke = True
        for sentence in sentences:
            self._tts_queue.put((client_id, sentence))

    def _on_reply_ready(self, text: str) -> None:
        client_id = self._active_id()
        if not client_id:
            return
        text = (text or "").strip()
        if not text:
            return
        self._send(client_id, {"type": proto.S_ANSWER, "text": text})
        if not self.tts_enabled:
            return
        with self._tts_lock:
            rest = self._tts_buf.strip()
            self._tts_buf = ""
            spoke = self._tts_spoke
            self._tts_spoke = False
        if rest:
            self._tts_queue.put((client_id, rest))
        elif not spoke:
            # Kein Streaming aktiv -> komplette Antwort synthetisieren.
            self._tts_queue.put((client_id, text))

    def _on_thought(self, text: str) -> None:
        client_id = self._active_id()
        if client_id and text:
            self._send(client_id, {"type": proto.S_THOUGHT, "text": text})

    def _on_status(self, text: str) -> None:
        client_id = self._active_id()
        if client_id and text:
            self._send(client_id, {"type": proto.S_STATUS, "text": text})

    def _on_tool(self, name: str, ok: bool, detail: str) -> None:
        client_id = self._active_id()
        if client_id:
            self._send(client_id, {
                "type": proto.S_TOOL, "name": name, "ok": bool(ok),
            })

    def _on_error(self, text: str) -> None:
        client_id = self._active_id()
        if client_id and text:
            self._send(client_id, {"type": proto.S_ERROR, "text": text})

    def _tts_worker(self) -> None:
        """Synthetisiert Saetze strikt nacheinander und sendet sie in Reihenfolge."""
        while True:
            item = self._tts_queue.get()
            if item is None:
                return
            try:
                client_id, text = item
                self._synthesize_and_send(client_id, text)
            except Exception:
                log.exception("Satelliten-TTS fehlgeschlagen")

    def _synthesize_and_send(self, client_id: str, text: str) -> None:
        """Synthetisiert die Antwort auf dem Haupt-PC und schickt WAV-Bytes."""
        path = None
        try:
            tts = getattr(self.window, "tts", None)
            if tts is None:
                return
            fd, path = tempfile.mkstemp(suffix=".wav", prefix="jarvis_sat_tts_")
            os.close(fd)
            ok = tts.synthesize_to_file(text, path)
            if not ok or not os.path.isfile(path):
                return
            with open(path, "rb") as fh:
                data = fh.read()
            if len(data) < 100:
                return
            self._send(client_id, proto.encode_audio(data, "wav"))
        except Exception:
            log.exception("Satelliten-TTS fehlgeschlagen")
        finally:
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Bestaetigungen (riskante Tools)
    # ------------------------------------------------------------------
    def _confirmation_provider(self, tool_name: str, message: str, args):
        """Fragt den aktiven Laptop-Client; ohne Client -> GUI-Dialog am PC.

        Job 4.2: Quellen-Gebundenheit - der Laptop darf Bestaetigungen nur
        liefern, wenn die Anfrage von der GUI DES PC oder vom Satelliten
        selbst kommt. Web-/Telegram-Bestätigungen gehen nie an den Laptop.
        """
        src = (getattr(self.agent, "_current_source", "gui") or "gui")
        if src not in ("gui", "satellite"):
            return None
        client_id = self._active_id()
        if not client_id:
            return None
        key = uuid.uuid4().hex
        event = threading.Event()
        result = {"value": False}
        self._pending_confirm = (key, event, result)
        self._send(client_id, {
            "type": proto.S_CONFIRM,
            "key": key,
            "title": f"Aktion bestaetigen: {tool_name}",
            "text": message,
        })
        timeout = float(getattr(self.settings, "confirm_timeout", 90))
        answered = event.wait(timeout=timeout)
        self._pending_confirm = None
        return bool(result["value"]) if answered else False

    def _resolve_confirm(self, msg: Dict) -> None:
        pending = self._pending_confirm
        if pending is None:
            return
        key, event, result = pending
        if str(msg.get("key", "")) != key:
            return
        result["value"] = bool(msg.get("approve"))
        event.set()

    # ------------------------------------------------------------------
    # Helfer
    # ------------------------------------------------------------------
    def _set_active(self, client_id: str) -> None:
        with self._active_lock:
            self._active = client_id

    def _active_id(self) -> Optional[str]:
        """Client, der die aktuelle Antwort bekommen soll.

        Nur wenn die laufende Anfrage wirklich vom Satelliten kam, werden
        Antwort-Ereignisse weitergeleitet - sonst wuerde ein verbundener
        Laptop auch GUI-/Web-Antworten doppelt vorgelesen bekommen.
        """
        with self._active_lock:
            client_id = self._active
        if not client_id:
            return None
        if getattr(self.agent, "last_source", "") != "satellite":
            return None
        return client_id

    def _send(self, client_id: str, msg: Dict) -> None:
        """Thread-sicher aus beliebigen Threads an einen Client senden."""
        loop = self._loop
        with self._client_lock:
            websocket = self._clients.get(client_id)
        if loop is None or websocket is None or loop.is_closed():
            return
        try:
            asyncio.run_coroutine_threadsafe(
                self._safe_send(websocket, msg), loop,
            )
        except Exception:
            log.debug("Satellit-Send fehlgeschlagen", exc_info=True)

    async def _direct(self, client_id: str, msg: Dict) -> None:
        """Senden aus dem Event-Loop heraus."""
        with self._client_lock:
            websocket = self._clients.get(client_id)
        if websocket is not None:
            await self._safe_send(websocket, msg)

    @staticmethod
    async def _safe_send(websocket, msg: Dict) -> None:
        try:
            await websocket.send_json(msg)
        except Exception:
            pass
