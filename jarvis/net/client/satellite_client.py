"""Schlanker Jarvis-Satellit fuer den Laptop.

Der Laptop nimmt Sprache auf, schickt sie an den Jarvis-Haupt-PC und gibt die
Antwort lokal aus (gestreamter Text + TTS-Audio). Die schwere Arbeit
(Whisper, LLM, Tools, TTS-Synthese) macht ausschliesslich der Haupt-PC.

Voraussetzungen (nur diese drei Pakete, KEIN PySide6/Whisper):
    pip install websockets sounddevice numpy

Start:
    python satellite_client.py --host 192.168.1.50 --port 8542
    python satellite_client.py --host 192.168.1.50 --token geheim

Bedienung:
    Enter (leer)  Aufnahme starten / stoppen
    Text + Enter  Textbefehl senden
    /rec          Aufnahme umschalten
    /cancel       Laufende Antwort abbrechen
    /quit         Beenden

Die Datei ist absichtlich eigenstaendig (keine Jarvis-Imports), damit sie
allein auf den Laptop kopiert werden kann.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import queue
import sys
import threading
import time
import wave
from io import BytesIO
from typing import Optional

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover
    sd = None

try:
    import websockets
except ImportError:  # pragma: no cover
    websockets = None

SAMPLE_RATE = 16000
BLOCK_SIZE = 1024
SPEECH_THRESHOLD = 0.012
SILENCE_SECONDS = 1.2
MAX_RECORD_SECONDS = 20.0
MAX_WS_BYTES = 64 * 1024 * 1024


# ---------------------------------------------------------------------------
# Audio-Helfer
# ---------------------------------------------------------------------------
def to_wav(audio) -> bytes:
    """Wandelt Mono-Float32 (-1..1) in 16-bit-PCM-WAV-Bytes."""
    pcm = np.clip(audio, -1.0, 1.0)
    pcm = (pcm * 32767.0).astype(np.int16)
    buffer = BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(SAMPLE_RATE)
        wav_file.writeframes(pcm.tobytes())
    return buffer.getvalue()


def from_wav(data: bytes):
    """Liest WAV-Bytes und liefert (float32-Audio, samplerate)."""
    with wave.open(BytesIO(data), "rb") as wav_file:
        sample_rate = wav_file.getframerate()
        channels = wav_file.getnchannels()
        width = wav_file.getsampwidth()
        raw = wav_file.readframes(wav_file.getnframes())
    if width != 2:
        raise ValueError(f"unerwartete Sample-Breite: {width}")
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio.reshape(-1, channels).mean(axis=1)
    return audio, sample_rate


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------
class SatelliteClient:
    def __init__(self, websocket, once_text: str = "") -> None:
        self.ws = websocket
        self.loop = asyncio.get_running_loop()
        self._inbox: "asyncio.Queue[str]" = asyncio.Queue()
        self._recording = False
        self._rec_stop = threading.Event()
        self._chunk_open = False
        self._pending_confirm: Optional[dict] = None
        self._once_text = once_text
        self._answer_event = asyncio.Event()
        self._play_queue: "queue.Queue" = queue.Queue()
        self._connected = True

    # -- Start / Hauptschleifen ----------------------------------------
    async def run(self) -> None:
        self._start_input_reader()
        threading.Thread(target=self._playback_worker, daemon=True,
                         name="satellite-playback").start()
        recv_task = asyncio.create_task(self._recv_loop())
        if self._once_text:
            await self._send_json({"type": "text", "text": self._once_text})
            try:
                await asyncio.wait_for(self._answer_event.wait(), timeout=180)
            except asyncio.TimeoutError:
                print("[Zeitueberschreitung - keine Antwort erhalten]")
            recv_task.cancel()
            try:
                await recv_task
            except (asyncio.CancelledError, Exception):
                pass
            return
        print("\nBereit. Enter = Aufnahme, Text + Enter = Befehl, /quit = beenden.\n")
        try:
            await self._input_loop()
        finally:
            recv_task.cancel()
            try:
                await recv_task
            except (asyncio.CancelledError, Exception):
                pass

    def _start_input_reader(self) -> None:
        def _reader() -> None:
            while True:
                try:
                    line = sys.stdin.readline()
                except Exception:
                    break
                if line == "":
                    self.loop.call_soon_threadsafe(self._inbox.put_nowait, "/quit")
                    break
                self.loop.call_soon_threadsafe(
                    self._inbox.put_nowait, line.rstrip("\r\n"))

        threading.Thread(target=_reader, daemon=True,
                         name="satellite-input").start()

    async def _input_loop(self) -> None:
        while True:
            line = await self._inbox.get()
            text = (line or "").strip()

            # Offene Bestaetigung hat Vorrang: naechste Eingabe ist j/n.
            if self._pending_confirm is not None:
                await self._answer_confirm(text)
                continue

            if text in ("/quit", "/exit", "/q"):
                return
            if text in ("/cancel", "/stop"):
                await self._send_json({"type": "cancel"})
                self._stop_playback()
                print("[abgebrochen]")
                continue
            if text in ("/rec", "/record"):
                self._toggle_recording()
                continue
            if text == "":
                self._toggle_recording()
                continue
            await self._send_json({"type": "text", "text": text})

    # -- Empfangen ------------------------------------------------------
    async def _recv_loop(self) -> None:
        try:
            async for raw in self.ws:
                try:
                    msg = json.loads(raw)
                except Exception:
                    continue
                await self._dispatch(msg)
        except Exception as exc:
            if self._connected:
                print(f"\n[Verbindung beendet: {exc}]")
            self._connected = False

    async def _dispatch(self, msg: dict) -> None:
        mtype = str(msg.get("type", ""))
        if mtype == "ready":
            model = msg.get("model") or "Jarvis"
            print(f"Verbunden mit {model}.")
        elif mtype == "user":
            print(f"Du: {msg.get('text', '')}")
        elif mtype == "transcript":
            print(f"Du (erkannt): {msg.get('text', '')}")
        elif mtype == "chunk":
            sys.stdout.write(str(msg.get("text", "")))
            sys.stdout.flush()
            self._chunk_open = True
        elif mtype == "answer":
            if self._chunk_open:
                sys.stdout.write("\n")
                sys.stdout.flush()
                self._chunk_open = False
            else:
                print(f"Jarvis: {msg.get('text', '')}")
            self._answer_event.set()
        elif mtype == "tts":
            try:
                data = base64.b64decode(str(msg.get("data", "")))
                if data:
                    self._play_queue.put(data)
            except Exception as exc:
                print(f"[TTS-Audio ungueltig: {exc}]")
        elif mtype == "confirm":
            self._pending_confirm = msg
            print(f"\n*** {msg.get('title', 'Bestaetigung')} ***")
            print(msg.get("text", ""))
            print("Bestaetigen? [j/n] ", end="", flush=True)
        elif mtype == "tool":
            state = "ok" if msg.get("ok") else "Fehler"
            print(f"[Tool {msg.get('name', '?')}: {state}]")
        elif mtype == "status":
            text = str(msg.get("text", ""))
            if text:
                print(f"... {text}")
        elif mtype == "error":
            print(f"\n[Fehler: {msg.get('text', '')}]")
            self._answer_event.set()
        elif mtype == "pong":
            pass

    async def _answer_confirm(self, text: str) -> None:
        pending = self._pending_confirm or {}
        self._pending_confirm = None
        approve = text.strip().lower() in ("j", "ja", "y", "yes", "1", "ok")
        await self._send_json({
            "type": "confirm_result",
            "key": pending.get("key", ""),
            "approve": approve,
        })
        print("[bestaetigt]" if approve else "[abgelehnt]")

    async def _send_json(self, msg: dict) -> None:
        try:
            await self.ws.send(json.dumps(msg, ensure_ascii=False))
        except Exception as exc:
            print(f"[Senden fehlgeschlagen: {exc}]")

    # -- Aufnahme -------------------------------------------------------
    def _toggle_recording(self) -> None:
        if self._recording:
            self._rec_stop.set()
            return
        if sd is None or np is None:
            print("[sounddevice/numpy fehlt: pip install sounddevice numpy]")
            return
        self._recording = True
        self._rec_stop = threading.Event()
        threading.Thread(target=self._record_worker, args=(self._rec_stop,),
                         daemon=True, name="satellite-record").start()

    def _record_worker(self, stop: threading.Event) -> None:
        frames = []
        lock = threading.Lock()

        def callback(indata, _frames, _time_info, status) -> None:
            with lock:
                frames.append(indata.copy())

        print("[rec] Aufnahme laeuft - sprechen (Stille beendet automatisch).")
        stream = None
        try:
            stream = sd.InputStream(
                samplerate=SAMPLE_RATE, channels=1, dtype="float32",
                blocksize=BLOCK_SIZE, callback=callback,
            )
            stream.start()
            speech_started = False
            silence_since = None
            started = time.monotonic()
            while not stop.is_set() and (time.monotonic() - started) < MAX_RECORD_SECONDS:
                time.sleep(0.08)
                with lock:
                    recent = frames[-5:]
                if not recent:
                    continue
                level = float(np.sqrt(np.mean(np.concatenate(recent) ** 2)) + 1e-9)
                if level > SPEECH_THRESHOLD:
                    speech_started = True
                    silence_since = None
                elif speech_started:
                    if silence_since is None:
                        silence_since = time.monotonic()
                    elif time.monotonic() - silence_since >= SILENCE_SECONDS:
                        break
        except Exception as exc:
            print(f"[Aufnahme fehlgeschlagen: {exc}]")
            return
        finally:
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass
            self._recording = False

        with lock:
            if not frames:
                print("[keine Audiodaten]")
                return
            audio = np.concatenate(frames).reshape(-1).astype(np.float32)
        peak = float(np.max(np.abs(audio))) if audio.size else 0.0
        if peak < 0.001:
            print("[Aufnahme zu leise - bitte naeher ans Mikrofon]")
            return
        wav = to_wav(audio)
        payload = {
            "type": "audio",
            "format": "wav",
            "data": base64.b64encode(wav).decode("ascii"),
        }
        try:
            asyncio.run_coroutine_threadsafe(
                self._send_json(payload), self.loop)
        except Exception as exc:
            print(f"[Senden fehlgeschlagen: {exc}]")

    # -- Wiedergabe -----------------------------------------------------
    def _playback_worker(self) -> None:
        while True:
            data = self._play_queue.get()
            if data is None:
                return
            if sd is None or np is None:
                continue
            try:
                audio, sample_rate = from_wav(data)
                sd.play(audio, sample_rate)
                sd.wait()
            except Exception as exc:
                print(f"[Wiedergabe fehlgeschlagen: {exc}]")

    def _stop_playback(self) -> None:
        while True:
            try:
                self._play_queue.get_nowait()
            except queue.Empty:
                break
        if sd is not None:
            try:
                sd.stop()
            except Exception:
                pass


async def amain(args) -> int:
    if websockets is None:
        print("Fehler: 'websockets' fehlt. Bitte ausfuehren: pip install websockets")
        return 1
    if sd is None or np is None:
        print("Warnung: 'sounddevice'/'numpy' fehlen - nur Textbetrieb moeglich.")
    url = f"ws://{args.host}:{args.port}/ws"
    if args.token:
        url += f"?token={args.token}"
    print(f"Verbinde mit {url} ...")
    try:
        async with websockets.connect(url, max_size=MAX_WS_BYTES) as websocket:
            await SatelliteClient(websocket, once_text=args.text).run()
    except Exception as exc:
        print(f"Verbindung fehlgeschlagen: {exc}")
        return 1
    return 0


def main() -> int:
    # Konsole (Windows, oft cp1252): Sonderzeichen duerfen nie einen
    # UnicodeEncodeError ausloesen.
    for _name in ("stdout", "stderr"):
        stream = getattr(sys, _name, None)
        if stream is not None:
            try:
                stream.reconfigure(errors="backslashreplace")
            except Exception:
                pass

    parser = argparse.ArgumentParser(description="Jarvis-Satellit (Laptop-Client)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="IP oder Hostname des Jarvis-Haupt-PCs")
    parser.add_argument("--port", type=int, default=8542,
                        help="Satelliten-Port (Standard: 8542)")
    parser.add_argument("--token", default="",
                        help="Token aus config.json (satellite_token)")
    parser.add_argument("--text", default="",
                        help="Nur einen Textbefehl senden und Antwort ausgeben")
    args = parser.parse_args()
    try:
        return asyncio.run(amain(args))
    except KeyboardInterrupt:
        print("\nBeendet.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
