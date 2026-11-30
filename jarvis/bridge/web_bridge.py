"""Web-Chat-Bridge fuer Jarvis.

Stellt eine mobile Chat-Seite bereit, ueber die Jarvis von ueberall gesteuert
werden kann (z.b. ueber Tailscale/WLAN). Gleiche Anbindung wie die GUI: Die
Nachrichten gehen an denselben Agent (inkl. Busy-Queue), Antworten kommen als
Ereignisse zurueck. Riskante Aktionen werden im Browser bestaetigt.

config.json:
  "web_enabled": true,
  "web_port": 8537,
  "web_password": "geheim"   # leer = kein Login
"""
from __future__ import annotations

import asyncio
import base64
import datetime
import faulthandler
import hashlib
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from flask import Flask, jsonify, request, send_file, send_from_directory
from PySide6.QtCore import Qt

from jarvis.utils.logger import log
from jarvis.config.settings import data_dir, logs_dir

# 'preset <name>' im Chat-Text (fuer den Schnellpfad ohne LLM).
_PRESET_RUN_WEB_RE = re.compile(
    r"\bpresets?\s+(?P<name>[a-z\u00e4\u00f6\u00fc0-9][a-z\u00e4\u00f6\u00fc0-9 _-]{1,23}?)\b",
    re.IGNORECASE)
_ERSTELLE_PRESET_RE = re.compile(
    r"\b(erstelle|erstellt|neu|anlegen|anlege|legen|create)\b", re.IGNORECASE)

# Serialisiert Eingaben ueber die Website (pyautogui ist nicht thread-sicher).
_INPUT_LOCK = threading.Lock()

_SYNTH_LOCK = threading.Lock()

# ---------------------------------------------------------------------------
# WebRTC (aiortc) fuer den Echtzeit-Bildschirm (H.264/VP8, <100 ms Latenz).
# Optionales Feature: Faellt der Import aus, bleibt der MJPEG-Stream aktiv.
# ---------------------------------------------------------------------------
_RTC_LOOP = None
_RTC_LOOP_LOCK = threading.Lock()


def _rtc_running_loop() -> asyncio.AbstractEventLoop:
    global _RTC_LOOP
    if _RTC_LOOP is None or _RTC_LOOP.is_closed():
        with _RTC_LOOP_LOCK:
            if _RTC_LOOP is None or _RTC_LOOP.is_closed():
                _RTC_LOOP = asyncio.new_event_loop()
                threading.Thread(
                    target=_RTC_LOOP.run_forever, daemon=True, name="jarvis-rtc"
                ).start()
    return _RTC_LOOP


def _rtc_run(coro, timeout: float = 30.0):
    fut = asyncio.run_coroutine_threadsafe(coro, _rtc_running_loop())
    return fut.result(timeout)


async def _rtc_answer(peer, offer_sdp: str) -> str:
    """Setzt das Angebot, erzeugt die Antwort und wartet auf ICE-Gathering."""
    from aiortc import RTCSessionDescription

    await peer.setRemoteDescription(RTCSessionDescription(offer_sdp, "offer"))
    answer = await peer.createAnswer()
    await peer.setLocalDescription(answer)
    for _ in range(100):  # max. 5 s auf die LAN-Candidates warten
        if peer.iceGatheringState == "complete":
            break
        await asyncio.sleep(0.05)
    return peer.localDescription.sdp

# Unbehandelte Ausnahmen (auch in Threads) ins Log schreiben, damit Crashes
# der Web-Bridge sichtbar werden, statt den Server still zu beenden.
import sys as _sys
import threading as _threading

_prev_excepthook = _sys.excepthook
_prev_thread_excepthook = _threading.excepthook


def _log_uncaught(tp, val, tb) -> None:
    try:
        import traceback as _tb

        log.critical(
            "UNCAUGHT %s: %s\n%s",
            getattr(tp, "__name__", tp),
            val,
            "".join(_tb.format_tb(tb)),
        )
    except Exception:
        pass
    try:
        _prev_excepthook(tp, val, tb)
    except Exception:
        pass


_sys.excepthook = _log_uncaught


def _log_thread_exc(args) -> None:
    try:
        import traceback as _tb

        tp = getattr(args, "exc_type", None)
        val = getattr(args, "exc_value", args)
        tb = getattr(args, "exc_traceback", None)
        log.critical(
            "THREAD-UNCAUGHT %s: %s\n%s",
            getattr(tp, "__name__", tp),
            val,
            "".join(_tb.format_tb(tb)) if tb is not None else "",
        )
    except Exception:
        pass
    try:
        _prev_thread_excepthook(args)
    except Exception:
        pass


_threading.excepthook = _log_thread_exc

# Faulthandler aktivieren, damit native Crashes (z.B. in TTS-Bibliotheken)
# mit einem Traceback in der Log-Datei landen statt still zu sterben.
try:
    _crash_path = os.path.join(logs_dir(), "web_crash.log")
    try:
        if os.path.getsize(_crash_path) > 1_000_000:
            os.replace(_crash_path, _crash_path + ".old")
    except OSError:
        pass
    _crash_fd = open(_crash_path, "a")
    faulthandler.enable(_crash_fd)
except Exception:
    faulthandler.enable()

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

# Zweite Hilfe: Dateien aus <JarvisData>/static_override haben Vorrang vor dem
# Paket. Jarvis kann seine Web-App damit selbst reparieren (write_own_source),
# ohne dass die EXE neu gebaut werden muss - ein Neuladen der Seite genuegt.
OVERRIDE_DIR = os.path.join(data_dir(), "static_override")


def _static_path(filename: str) -> str:
    """Datei der Web-App: eigener Override-Ordner zuerst, sonst das Paket."""
    rel = str(filename or "").replace("\\", "/").lstrip("/")
    if rel and ".." not in rel.split("/"):
        candidate = os.path.join(OVERRIDE_DIR, rel)
        if os.path.isfile(candidate):
            return candidate
    return os.path.join(STATIC_DIR, rel)


def _pending_need():
    """Offene Zugriffsanfrage fuer die Oberflaeche (oder None)."""
    try:
        from jarvis import secrets_store
        return secrets_store.pending()
    except Exception:
        return None


EVENT_TTL = 600  # max. Ereignisse pro Typ im Speicher

MAX_CONTENT_LENGTH = 20 * 1024 * 1024
UPLOAD_TTL = 3600 * 24


def _upload_size(file_storage) -> int:
    try:
        length = int(getattr(file_storage, "content_length", 0) or 0)
    except (TypeError, ValueError):
        length = 0
    if length:
        return length
    try:
        stream = file_storage.stream
        stream.seek(0, os.SEEK_END)
        size = int(stream.tell())
        stream.seek(0)
        return size
    except Exception:
        return 0


class WebBridge:
    """Kapselt den Flask-Server und verbindet ihn mit dem Jarvis-Agenten."""

    def __init__(self, settings, window) -> None:
        self.settings = settings
        self.window = window
        self.agent = window.agent
        self.port = int(getattr(settings, "web_port", 8537))
        # JARVIS_WEB_HOST=127.0.0.1 haelt die Seite auf diesem Rechner
        # (Tauri-Fenster); ohne die Variable ist sie im Netz erreichbar.
        self.host = os.environ.get("JARVIS_WEB_HOST", "").strip() or "0.0.0.0"
        self.password = str(getattr(settings, "web_password", "") or "")
        self.use_https = bool(getattr(settings, "web_https", False))
        self._ssl = None
        self._app = Flask(
            "jarvis-web", static_folder=None, static_url_path=None
        )
        self._app.config["MAX_CONTENT_LENGTH"] = MAX_CONTENT_LENGTH
        self._thread = None
        self._started = False
        self._events: List[Dict[str, Any]] = []
        self._next_id = 0
        self._events_lock = threading.Lock()
        self._sessions: Dict[str, float] = {}  # token -> expiry
        self._login_fails: Dict[str, List[float]] = {}
        self._login_lock = threading.Lock()  # schuetzt _login_fails/_sessions
        self._pending_confirm = None  # (key, threading.Event, dict result)
        self._uploads: Dict[str, Tuple[str, float]] = {}  # token -> Bilddatei-Pfad (fuer Chat-Anzeige)
        self._web_pending = False  # Merker: naechste Antwort soll vorgelesen werden (Web-Quelle)
        self._web_tts_enabled = bool(getattr(settings, "web_tts", True))  # Sprachausgabe im Web an/aus
        # Bildschirm-Freigabe (PC -> Handy) und Handy-Kamera (-> PC)
        self._screen_running = False
        self._screen_jpeg = None
        self._screen_lock = threading.Lock()
        self._screen_thread = None
        self._cam_jpeg = None
        self._cam_ts = 0.0
        self._ws_port = None
        self._ws_thread = None
        self._last_remote_at = 0.0  # Zeitpunkt der letzten Maus-/Tastatur-Aktion

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self) -> None:
        if self._started:
            return
        if self._thread is not None and self._thread.is_alive():
            log.warning("Web-Bridge laeuft noch - Neustart uebersprungen")
            return
        self._started = True
        self._remove_confirmation_provider()
        self.agent.add_confirmation_provider(self._confirmation_provider)
        try:
            from jarvis.tools import ask as ask_tools
            ask_tools.add_provider(self._question_channel)
        except Exception:
            log.debug("Rueckfrage-Kanal konnte nicht eingetragen werden")
        self.agent.reply_ready.connect(self._on_reply_ready, Qt.DirectConnection)
        self.agent.error_occurred.connect(self._on_error)
        self.agent.tool_finished.connect(self._on_tool_finished)
        # Denkprozess (CoT) an die Weboberflaeche weiterreichen. Der Agent
        # sendet ihn aus einem Worker-Thread - _emit ist thread-sicher.
        self.agent.thought_ready.connect(self._on_thought, Qt.DirectConnection)
        if self.use_https:
            try:
                cert_dir = os.path.join(data_dir(), "certs")
                os.makedirs(cert_dir, exist_ok=True)
                cert_path = os.path.join(cert_dir, "jarvis.crt")
                key_path = os.path.join(cert_dir, "jarvis.key")
                self._ensure_cert(cert_path, key_path)
                self._ssl = (cert_path, key_path)
                log.info("Web-Bridge HTTPS aktiv (Zertifikat %s)", cert_path)
            except Exception as exc:
                log.exception("HTTPS-Zertifikat konnte nicht erstellt werden")
                self.use_https = False
        self._register_routes()
        # Schnellen Bildschirm-Capture warmhalten (kein Kaltstart beim Oeffnen).
        threading.Thread(
            target=self._warm_capture_thread, daemon=True, name="jarvis-capture-warm"
        ).start()
        self._thread = threading.Thread(target=self._run, daemon=True, name="web-bridge")
        self._thread.start()
        scheme = "https" if (self.use_https and self._ssl) else "http"
        extra = ""
        if self.use_https and self._ssl:
            extra = f" (HTTP-Fallback auf Port {self.port + 1}). Zertifikat unter /api/cert."
        self._emit("system", text=(
            f"Web-Chat gestartet ({scheme}://) auf Port {self.port}.{extra} "
            + ("Passwort-Login aktiv." if self.password else "Ohne Passwort (nur im privaten Netz nutzen!)")
        ))
        log.info("Web-Bridge gestartet auf Port %s", self.port)

    def shutdown(self) -> None:
        self._started = False
        for signal, slot in ((self.agent.reply_ready, self._on_reply_ready),
                             (self.agent.error_occurred, self._on_error),
                             (self.agent.thought_ready, self._on_thought),
                             (self.agent.tool_finished, self._on_tool_finished)):
            try:
                signal.disconnect(slot)
            except Exception as exc:
                log.warning("Web-Signal konnte nicht getrennt werden: %s", exc)
        self._remove_confirmation_provider()

    def _remove_confirmation_provider(self) -> None:
        providers = getattr(self.agent, "confirmation_provider", None)
        if providers is None:
            return
        if isinstance(providers, (list, tuple)):
            rest = [p for p in providers if p != self._confirmation_provider]
            self.agent.confirmation_provider = rest or None
        elif providers == self._confirmation_provider:
            self.agent.confirmation_provider = None

    # ------------------------------------------------------------------
    # TLS (fuer Mikrofon-Aufnahme im Browser -> secure context noetig)
    # ------------------------------------------------------------------
    @staticmethod
    def _local_ips() -> List[str]:
        ips = ["127.0.0.1"]
        try:
            import re
            import subprocess

            out = subprocess.run(
                ["ipconfig"], capture_output=True, text=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
            for m in re.finditer(r"IPv4[- .A-Za-z]*:\s*([0-9.]+)", out):
                ip = m.group(1)
                if not ip.startswith("127.") and not ip.startswith("169.254"):
                    ips.append(ip)
        except Exception:
            try:
                for info in socket.getaddrinfo(socket.gethostname(), None):
                    ip = info[4][0]
                    if ":" not in ip and not ip.startswith("169.254"):
                        ips.append(ip)
            except Exception:
                pass
        # dedupe
        return list(dict.fromkeys(ips))

    def _cert_covers_ips(self, cert_path: str) -> bool:
        try:
            from cryptography import x509

            with open(cert_path, "rb") as fh:
                cert = x509.load_pem_x509_certificate(fh.read())
            ext = cert.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value
            have_ips = {str(ip) for ip in ext.get_values_for_type(x509.IPAddress)}
            have_dns = set(ext.get_values_for_type(x509.DNSName))
            need_ips = set(self._local_ips()) | {"127.0.0.1"}
            need_dns = {"localhost"}
            return need_ips <= have_ips and need_dns <= have_dns
        except Exception:
            return False

    def _ensure_cert(self, cert_path: str, key_path: str) -> None:
        """Erzeugt ein selbst-signiertes Zertifikat (CN=Jarvis, SAN=alle IPs).

        Wird das Zertifikat den aktuellen Interface-IPs nicht mehr gerecht
        (z.B. neue Tailscale/IPv4-Adresse), wird es automatisch neu erzeugt.
        """
        if os.path.isfile(cert_path) and os.path.isfile(key_path):
            if self._cert_covers_ips(cert_path):
                return
            try:
                os.remove(cert_path)
            except OSError:
                pass
            try:
                os.remove(key_path)
            except OSError:
                pass
        from cryptography import x509
        from cryptography.x509.oid import NameOID
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Jarvis")])
        san: List[Any] = [x509.DNSName("localhost")] + [
            x509.IPAddress(ipaddress.ip_address(ip)) for ip in self._local_ips()
        ]
        for extra in (getattr(self.settings, "web_cert_san", "") or "").split(","):
            extra = extra.strip()
            if not extra:
                continue
            try:
                # IP-Adresse oder Hostname?
                san.append(x509.IPAddress(ipaddress.ip_address(extra)))
            except ValueError:
                san.append(x509.DNSName(extra))
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.datetime.utcnow() - datetime.timedelta(days=1))
            .not_valid_after(datetime.datetime.utcnow() + datetime.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .sign(key, hashes.SHA256())
        )
        with open(key_path, "wb") as fh:
            fh.write(key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.TraditionalOpenSSL,
                serialization.NoEncryption(),
            ))
        with open(cert_path, "wb") as fh:
            fh.write(cert.public_bytes(serialization.Encoding.PEM))

    def _safe_run_app(self, port: int, ssl) -> None:
        try:
            self._app.run(
                host=self.host,
                port=port,
                threaded=True,
                debug=False,
                use_reloader=False,
                ssl_context=ssl,
            )
        except Exception:
            log.exception("Web-Server (Port %s) fehlgeschlagen", port)

    # ------------------------------------------------------------------
    # Bildschirm-Freigabe: PC-Bildschirm -> Handy (Stream) und Handy-Kamera -> PC
    # ------------------------------------------------------------------
    def _capture_screen_jpeg(self, fast: bool = False, max_width=None, quality=None) -> bytes:
        """Greift den Bildschirm ab und liefert ein JPEG.

        Nutzt den schnellen mss-Grab (mit Mauszeiger). fast=True verwenden
        waehrend aktiver Maus-Steuerung: kleiner/schneller kodiert, damit der
        Cursor auf dem Handy fluessiger folgt.
        """
        max_w = int(max_width) if max_width else (540 if fast else 720)
        max_w = max(320, min(max_w, 2560))
        q = int(quality) if quality is not None else (40 if fast else 50)
        q = max(20, min(q, 85))
        try:
            from jarvis.bridge.rtc_screen import fast_snapshot_rgb

            img = fast_snapshot_rgb(max_width=max_w, draw_cursor=True)
        except Exception:
            # Fallback, falls mss/rtc_screen nicht verfuegbar ist.
            from PIL import Image, ImageGrab

            img = ImageGrab.grab()
            if img.mode in ("RGBA", "P", "LA"):
                img = img.convert("RGB")
            if img.width > max_w:
                ratio = max_w / img.width
                img = img.resize((max_w, int(img.height * ratio)), Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=q)
        return buf.getvalue()

    def _remote_active(self) -> bool:
        """True, wenn gerade (innerhalb der letzten 2 s) gesteuert wird."""
        return (time.time() - getattr(self, "_last_remote_at", 0.0)) < 2.0

    def _on_rtc_channel(self, channel) -> None:
        """Empfängt Steuerbefehle (Maus/Tastatur) ueber den WebRTC-Datachannel.

        Das ist der schnellste Weg: die Eingaben laufen direkt über UDP, ohne
        HTTP-Roundtrip pro Bewegung.
        """
        if getattr(channel, "label", "") != "input":
            return
        log.info("RTC-Datachannel 'input' offen")

        def on_msg(message):
            try:
                data = json.loads(str(message))
                action = str(data.get("action", ""))
                if not action:
                    return
                self._last_remote_at = time.time()
                _rtc_running_loop().create_task(
                    asyncio.to_thread(self._exec_remote_input, action, data)
                )
            except Exception as exc:
                log.warning("RTC-Input fehlerhaft: %s", exc)

        channel.on("message", on_msg)

    def _exec_remote_input(self, action: str, data: dict) -> None:
        try:
            self._remote_input(action, data)
        except Exception as exc:
            log.warning("RTC-Input fehlgeschlagen: %s", exc)

    @staticmethod
    def _virtual_metrics() -> tuple | None:
        """(x, y, Breite, Hoehe) des virtuellen Bildschirms oder None.

        Der virtuelle Bildschirm muss NICHT bei (0, 0) anfangen: steht ein
        Monitor links oder ueber dem Hauptmonitor, ist der Ursprung negativ.
        """
        try:
            import ctypes

            user32 = ctypes.windll.user32
            x = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
            y = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
            w = int(user32.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
            h = int(user32.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
            if w > 0 and h > 0:
                return x, y, w, h
        except Exception:
            pass
        return None

    def _remote_screen_size(self) -> tuple:
        """Groesse des virtuellen Bildschirms (alle Monitore) OHNE Screenshot."""
        metrics = self._virtual_metrics()
        if metrics:
            return metrics[2], metrics[3]
        try:
            import mss

            with mss.mss() as sct:
                mon = sct.monitors[0]
                return int(mon["width"]), int(mon["height"])
        except Exception:
            pass
        from PIL import ImageGrab
        width, height = ImageGrab.grab().size
        return int(width), int(height)

    def _remote_screen_origin(self) -> tuple:
        """Linke obere Ecke des virtuellen Bildschirms (kann negativ sein).

        Die Bildschirmbilder zeigen ALLE Monitore von dieser Ecke aus. Ohne
        diesen Versatz landen Klicks auf einem Monitor, der links vom
        Hauptmonitor steht, immer auf dem Hauptmonitor.
        """
        metrics = self._virtual_metrics()
        if metrics:
            return metrics[0], metrics[1]
        try:
            import mss

            with mss.mss() as sct:
                mon = sct.monitors[0]
                return int(mon["left"]), int(mon["top"])
        except Exception:
            return 0, 0

    def _remote_input(self, action: str, payload: dict) -> tuple:
        """Fuehrt eine Maus-/Tastatur-Aktion vom Handy aus (Live-Steuerung)."""
        self._last_remote_at = time.time()
        from jarvis.tools import input_control

        pyautogui = input_control.pyautogui

        def clamp(value, maximum):
            try:
                return max(0, min(int(round(float(value))), maximum))
            except (TypeError, ValueError):
                return None

        with _INPUT_LOCK:
            if action == "type":
                return input_control.type_text(str(payload.get("text", ""))[:input_control.MAX_TEXT_LEN])
            if action == "key":
                return input_control.press_key(str(payload.get("combo", "")))
            if action == "scroll":
                return input_control.scroll(str(payload.get("amount", 0)))

            ox, oy = self._remote_screen_origin()

            if action == "move":
                x, y = payload.get("x"), payload.get("y")
                width, height = self._remote_screen_size()
                cx, cy = clamp(x, width - 1), clamp(y, height - 1)
                if cx is None or cy is None:
                    return False, "Ungueltige Koordinaten."
                pyautogui.moveTo(ox + cx, oy + cy, duration=0.02)
                return True, f"Maus wurde nach ({cx}, {cy}) bewegt."

            if action == "movedelta":
                dx, dy = payload.get("dx"), payload.get("dy")
                width, height = self._remote_screen_size()
                try:
                    ddx, ddy = int(round(float(dx))), int(round(float(dy)))
                except (TypeError, ValueError):
                    return False, "Ungueltiges Delta."
                cur = pyautogui.position()
                nx = max(ox, min(cur[0] + ddx, ox + width - 1))
                ny = max(oy, min(cur[1] + ddy, oy + height - 1))
                pyautogui.moveTo(nx, ny, duration=0.01)
                return True, f"Maus um ({ddx}, {ddy}) bewegt -> ({nx}, {ny})."

            if action == "click":
                button = str(payload.get("button", "left")).lower()
                if button not in input_control.VALID_BUTTONS:
                    button = "left"
                try:
                    clicks = max(1, min(int(payload.get("clicks", 1)), 3))
                except (TypeError, ValueError):
                    clicks = 1
                label = {"left": "Linksklick", "right": "Rechtsklick", "middle": "Mittelklick"}[button]
                x, y = payload.get("x"), payload.get("y")
                if x is None or y is None:
                    pyautogui.click(clicks=clicks, button=button)
                    return True, f"{label} an der aktuellen Position."
                width, height = self._remote_screen_size()
                cx, cy = clamp(x, width - 1), clamp(y, height - 1)
                if cx is None or cy is None:
                    return False, "Ungueltige Koordinaten."
                pyautogui.click(x=ox + cx, y=oy + cy, clicks=clicks, button=button)
                return True, f"{label} bei ({cx}, {cy})."

            return False, f"Unbekannte Aktion: {action}"

    def _on_camframe(self, data: bytes) -> None:
        self._cam_jpeg = data
        self._cam_ts = time.monotonic()
        try:
            win = getattr(self, "window", None)
            if win and hasattr(win, "on_webcam_frame"):
                win.on_webcam_frame(data)
        except Exception as exc:
            log.warning("Weitergabe Handy-Kamera fehlgeschlagen: %s", exc)

    @staticmethod
    def _is_loopback() -> bool:
        """PC-eigene Anfragen (Tauri-WebView) brauchen keinen PIN."""
        addr = (request.remote_addr or "").strip().lower()
        if addr.startswith("::ffff:"):
            addr = addr[7:]
        return addr.startswith("127.") or addr in ("::1", "localhost")

    def _valid_token(self, token: str) -> bool:
        if not self.password or self._is_loopback():
            return True
        if token and token in self._sessions and self._sessions.get(token, 0) > time.time():
            return True
        return False

    def _send_wol(self, mac: str, port: int = 9) -> bool:
        """Sendet ein Wake-on-LAN Magic Packet als UDP-Broadcast."""
        try:
            clean = "".join(c for c in mac if c in "0123456789abcdefABCDEF")
            if len(clean) != 12:
                return False
            data = bytes.fromhex("FF" * 6 + clean * 16)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.sendto(data, ("255.255.255.255", port))
            return True
        except Exception:
            return False

    def _run(self) -> None:
        try:
            # threaded=True, damit Photo-Analysen (blocking) andere Requests nicht blockieren.
            if self.use_https and self._ssl:
                # HTTPS auf Hauptport; daneben ein plain-HTTP-Fallback auf Port+1,
                # damit die Chat-Seite (Text + Sprachmemo-Anhang) auch ohne
                # Zertifikat-Trust erreichbar bleibt.
                fallback_port = self.port + 1
                threading.Thread(
                    target=self._safe_run_app,
                    args=(fallback_port, None),
                    daemon=True, name="web-bridge-http",
                ).start()
                log.info("Web-Bridge HTTPS auf Port %s, HTTP-Fallback auf %s",
                         self.port, fallback_port)
                self._safe_run_app(self.port, self._ssl)
            else:
                self._safe_run_app(self.port, None)
        except Exception:
            log.exception("Web-Server fehlgeschlagen")

    # ------------------------------------------------------------------
    # Ereignis-Stream (Polling)
    # ------------------------------------------------------------------
    def _emit(self, etype: str, **fields) -> None:
        with self._events_lock:
            if len(self._events) >= EVENT_TTL:
                self._events = self._events[-(EVENT_TTL // 2):]
            self._next_id += 1
            ev = {"id": self._next_id, "type": etype}
            ev.update(fields)
            self._events.append(ev)

    # ------------------------------------------------------------------
    # Session / Login
    # ------------------------------------------------------------------
    def _check_auth(self) -> bool:
        if not self.password or self._is_loopback():
            return True
        token = request.cookies.get("jarvis_web")
        if token and token in self._sessions:
            if self._sessions[token] > time.time():
                return True
            self._sessions.pop(token, None)
        return False

    def _password_ok(self, candidate: str) -> bool:
        # Timing-sicherer Vergleich, damit Passwörter nicht über Timing leaken.
        want = self.password.encode("utf-8", "replace")
        got = (candidate or "").encode("utf-8", "replace")
        return secrets.compare_digest(want, got)

    # Brute-Force-Schutz fuer /api/login (pro Client-IP).
    _LOGIN_MAX_FAILS = 5
    _LOGIN_WINDOW = 60.0     # Zeitfenster in Sekunden
    _LOGIN_LOCKOUT = 60.0    # Sperre danach

    @classmethod
    def _client_ip(cls) -> str:
        remote = (request.remote_addr or "?").strip() or "?"
        trusted = (os.environ.get("JARVIS_TRUSTED_PROXY") or "").strip()
        if trusted:
            peers = [p.strip() for p in trusted.split(",") if p.strip()]
            if remote in peers:
                fwd = request.headers.get("X-Forwarded-For", "")
                ip = (fwd.split(",")[0].strip() if fwd else "")
                if ip:
                    return ip
        return remote

    def _login_blocked(self, ip: str) -> int:
        """Gibt 0 zurueck, wenn erlaubt, sonst Rest-Sekunden der Sperre."""
        now = time.time()
        with self._login_lock:
            fails = [t for t in self._login_fails.get(ip, [])
                     if now - t < self._LOGIN_WINDOW]
            if fails:
                self._login_fails[ip] = fails
            elif ip in self._login_fails:
                del self._login_fails[ip]
            if len(fails) >= self._LOGIN_MAX_FAILS:
                rest = self._LOGIN_WINDOW - (now - fails[0])
                return max(1, int(rest) + 1)
            if len(self._login_fails) > 2000:
                # Alte IPs wegwerfen, damit die Dict nicht wuchert.
                self._login_fails = {
                    k: v for k, v in self._login_fails.items()
                    if any(now - t < self._LOGIN_WINDOW for t in v)
                }
        return 0

    def _note_login_fail(self, ip: str) -> None:
        with self._login_lock:
            fails = [t for t in self._login_fails.get(ip, [])
                     if time.time() - t < self._LOGIN_WINDOW]
            fails.append(time.time())
            self._login_fails[ip] = fails

    def _prune_sessions(self) -> None:
        now = time.time()
        with self._login_lock:
            for tok in [t for t, exp in self._sessions.items() if exp <= now]:
                self._sessions.pop(tok, None)

    def _prune_uploads(self) -> None:
        now = time.time()
        with self._login_lock:
            stale = [(t, p) for t, (p, exp) in list(self._uploads.items())
                     if exp <= now]
            for tok, _path in stale:
                self._uploads.pop(tok, None)
        for _tok, path in stale:
            try:
                os.remove(path)
            except OSError:
                pass

    def _add_upload(self, path: str) -> str:
        self._prune_uploads()
        token = secrets.token_urlsafe(12)
        with self._login_lock:
            self._uploads[token] = (path, time.time() + UPLOAD_TTL)
        return token

    def _upload_path(self, token: str) -> str:
        with self._login_lock:
            entry = self._uploads.get(token)
        return entry[0] if entry else ""

    # ------------------------------------------------------------------
    # Agent-Signale -> Ereignisse
    # ------------------------------------------------------------------
    def _extract_preset(self, text: str):
        """'preset <name>' -> kanonischer Name, Listen-Anfrage -> '!', sonst None."""
        from jarvis.tools import presets as preset_store

        t = str(text or "").strip()
        if not t:
            return None
        n = re.sub(r"\s+", " ", t.lower())
        # Erstellen darf NICHT in den Schnellpfad (dann soll das Modell erstellen).
        if _ERSTELLE_PRESET_RE.search(n):
            return None
        namen = preset_store.preset_names()
        # Frage nach Preset-Inhalten ('was macht preset kino') -> Modell (show_preset),
        # NIE gleich ein Preset AUSFUEHREN. Reine Listen-Fragen -> '!' (nur Namen).
        frage = re.match(r"^\s*(?:wie|warum|was|wer|wo|wann|welche[rns]?|wozu)\b", n)
        if frage:
            if (re.search(r"\b(alle|welche)\b.*\bpresets?\b|\bpresets?\b.*\b(alle|welche)\b", n)
                    or re.fullmatch(r"(?:zeig(?:e)?(?:\s+mir)?|liste|list)\s+presets?\s*[.!]?",
                                    n)
                    or re.search(r"\bwas\s+sind\s+(?:meine\s+)?presets?\b", n)):
                return "!"
            return None
        # 1) 'preset <bekannter Name>' ('preset kino', 'wende preset stromsparmodus an') -> ausfuehren
        m = _PRESET_RUN_WEB_RE.search(t)
        if m:
            nm = re.sub(r"\s+", " ", m.group("name").strip().lower())
            if nm in [x.lower() for x in namen] or nm in preset_store.alias_keys():
                return preset_store.lookup_key(nm)
        # 2) Satz dreht sich um Presets, aber ohne konkreten Namen -> nur Liste (Namen)
        if re.search(r"\bpresets?\b|\bmakros?\b", n):
            for cand in list(namen) + preset_store.alias_keys():
                if re.search(rf"\b{re.escape(cand.lower())}\b", n):
                    return preset_store.lookup_key(cand)
            return "!"
        return None

    def _handle_preset_fastpath(self, preset: str) -> None:
        """Fuehrt ein Preset/List-Anfrage direkt aus (ohne LLM), Ansage wie normal."""
        threading.Thread(
            target=self._do_preset_fastpath, args=(preset,), daemon=True,
        ).start()

    def _do_preset_fastpath(self, preset: str) -> None:
        from jarvis.tools import presets as preset_store

        if preset == "!":
            msg = preset_store.preset_names_message()
            self._emit("reply", text=msg)
            self._speak(msg)
            return
        name = preset_store.lookup_key(preset)
        steps = preset_store.get_steps(name)
        alle = [x.lower() for x in preset_store.preset_names()]
        if name.lower() not in alle:
            bekannt = ", ".join(preset_store.preset_names()) or "noch keine"
            msg = f"Preset '{preset}' kenne ich nicht. Vorhanden: {bekannt}."
        elif not steps:
            msg = f"Preset '{name}' ist noch leer."
        else:
            ergebnis = []
            ok_all = True
            for i, schritt in enumerate(steps, 1):
                tool = str(schritt.get("tool", ""))
                ok, detail = self.agent.registry.execute(
                    tool, dict(schritt.get("args", {}) or {}), source="web")
                ergebnis.append(f"{i}. {tool}: " + ("ok" if ok else f"FEHLER: {detail}"))
                ok_all = ok_all and ok
            status = "angewendet" if ok_all else "teilweise fehlgeschlagen"
            msg = f"Preset '{name}' {status}: " + " | ".join(ergebnis)
        self._emit("reply", text=msg)
        self._speak(msg)

    def _on_reply_ready(self, text: str) -> None:
        source = getattr(self.agent, "_current_source", "")
        text = (text or "").strip()
        if not text:
            return
        self._emit("reply", text=text)
        if source == "web" and self._web_pending:
            self._web_pending = False
            self._speak(text)

    def _on_error(self, message: str) -> None:
        self._emit("error", text=str(message))

    def _on_tool_finished(self, name: str, ok: bool, detail: str) -> None:
        self._emit("tool", tool=name, ok=bool(ok), detail=(detail or "")[:120])

    def _on_thought(self, text: str) -> None:
        """Denkprozess (CoT) als eigenes Event - wird nie vorgelesen."""
        text = (text or "").strip()
        if not text:
            return
        # Sehr lange Gedankengaenge (mehrere Tausend Zeichen) kosten auf dem
        # Handy nur Renderzeit. Der Anfang reicht fuer die Anzeige.
        self._emit("thought", text=text[:6000])

    # ------------------------------------------------------------------
    # Bestaetigung (risky Aktionen) via Web-Ui
    # ------------------------------------------------------------------
    def _question_channel(self, frage: str, optionen: str = "") -> None:
        """Rueckfrage im Web-Log anzeigen - und vorlesen, wenn sie per
        Sprache/GUI kam (headless gibt es kein Qt-Fenster, das sie zeigt)."""
        self._emit("question", text=frage, options=optionen)
        if getattr(self.agent, "_current_source", "gui") == "web":
            return
        try:
            tts = getattr(self.window, "tts", None)
            if tts is not None:
                tts.speak(str(frage or ""))
        except Exception:
            log.debug("Rueckfrage konnte nicht vorgelesen werden")

    def _confirmation_provider(self, tool_name: str, message: str, args) -> Optional[bool]:
        if getattr(self.agent, "_current_source", "gui") != "web":
            return None  # GUI-Anfrage -> GUI-Dialog behalten
        key = secrets.token_hex(8)
        evt = threading.Event()
        result: Dict[str, Any] = {"val": False}
        self._pending_confirm = (key, evt, result)
        self._emit("confirm", key=key, tool=tool_name, message=message)
        timeout = int(getattr(self.settings, "confirm_timeout", 300))
        evt.wait(timeout=timeout)
        if self._pending_confirm and self._pending_confirm[0] == key:
            self._pending_confirm = None
        return bool(result.get("val", False))

    # ------------------------------------------------------------------
    # Routen
    # ------------------------------------------------------------------
    def _warm_capture_thread(self) -> None:
        try:
            from jarvis.bridge.rtc_screen import warm_capture

            warm_capture()
        except Exception as exc:
            log.warning("Capture-Warmstart fehlgeschlagen: %s", exc)

    def _register_routes(self) -> None:
        app = self._app

        @app.after_request
        def _no_cache(response):
            # Vermeidet, dass der Browser app.js/index.html cached und
            # Client-Aenderungen erst nach manuellem Hard-Refresh wirksam werden.
            response.headers["Cache-Control"] = "no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
            return response

        @app.route("/")
        def index():
            # Die App-Shell muss auch ohne Session laden koennen: app.js zeigt
            # dann die Login-Maske. Wuerde "/" selbst 401 liefern, saehe der
            # Browser nur JSON statt der Login-Seite. Alle /api-Routen bleiben
            # weiterhin durch _check_auth geschuetzt.
            # Wer die Web-Oberflaeche oeffnet, will gleich fragen: lokales
            # Modell (falls aktiv) im Hintergrund vorladen.
            prewarm = getattr(self.window, "_prewarm_local", None)
            if callable(prewarm):
                try:
                    prewarm("Webseite")
                except Exception:
                    pass
            return send_file(_static_path("index.html"))

        @app.route("/static/<path:filename>")
        def static_files(filename):
            # App-Shell, JS, CSS und PWA-Manifest sind oeffentlich; sie
            # enthalten keine Daten. Der Schutz liegt auf allen /api-Routen.
            return send_file(_static_path(filename))

        @app.route("/api/health")
        def health():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            # Aktives Modell anzeigen: im lokalen Betrieb ist das der Name der
            # GGUF-Datei, nicht der Cloud-Name aus den Einstellungen.
            model = getattr(self.settings, "model_name", "")
            client = getattr(self.window, "client", None)
            if client is not None and getattr(client, "model", ""):
                model = client.model
            return jsonify({"ok": True, "model": model,
                            "mode": "local" if getattr(self.settings, "is_local_mode", False)
                            else "api",
                            "busy": self.agent.is_busy, "https": self.use_https})

        @app.route("/api/desktop/state")
        def desktop_state():
            """Zustand und Hardwarewerte fuer die Tauri-Desktopansicht."""
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            client = getattr(self.window, "client", None)
            model = (getattr(client, "model", "") or
                     getattr(self.settings, "model_name", ""))
            stats = {}
            try:
                import psutil
                stats["cpu"] = round(float(psutil.cpu_percent(interval=None)), 0)
                stats["ram"] = round(float(psutil.virtual_memory().percent), 0)
            except Exception:
                stats["cpu"] = stats["ram"] = None
            try:
                from jarvis.tools import hardware
                cards = hardware.gpus()
                if cards:
                    card = cards[0]
                    stats["gpu"] = card.util
                    stats["gpu_temp"] = card.temp_c
                    stats["vram_used_mb"] = card.mem_used_mb
                    stats["vram_total_mb"] = card.mem_total_mb
                free = sum(free for _d, _u, free, _t in hardware.drives())
                stats["disk_free_gb"] = round(float(free), 1)
            except Exception:
                pass
            started = (getattr(self.window, "_started", None)
                       or getattr(getattr(self.window, "stage", None), "_started", None))
            stats["uptime_s"] = int(time.time() - started) if started else 0
            # Live-Pegel aus dem Wake-Gate: so sieht man sofort, ob gerade
            # Ton am Mikrofon ankommt - nicht nur den Zustand vom Oeffnen.
            voice = getattr(self.window, "voice", None)
            gate = getattr(voice, "_gate", None)
            mic_state = {
                "label": (getattr(voice, "_mic_label", "") or
                          getattr(gate, "device_label", "")),
                "signal_ok": bool(getattr(voice, "_mic_signal_ok", False)),
                "device": getattr(voice, "_active_mic", None),
                "peak": 0,
            }
            if gate is not None:
                mic_state["peak"] = int(getattr(gate, "_peak", 0) or 0)
                mic_state["label"] = (getattr(gate, "device_label", "") or
                                      mic_state["label"])
                mic_state["device"] = getattr(gate, "active_device",
                                              mic_state["device"])
                if bool(getattr(gate, "has_stream", lambda: False)()):
                    # Offener Stream = Mikrofon bereit. Frueher kippte die
                    # Anzeige nach 6 s ohne Ton auf "kein Signal" und beim
                    # naechsten Wort zurueck - das flackerte sichtbar.
                    mic_state["signal_ok"] = True
            return jsonify({
                "ok": True,
                "mode": "local" if getattr(self.settings, "is_local_mode", False)
                else "api",
                "model": model,
                "tts_enabled": bool(getattr(self.settings, "tts_enabled", True)),
                "voice_active": bool(getattr(
                    getattr(self.window, "voice", None), "is_listening", lambda: False)()),
                "voice_state": getattr(self.window, "_voice_state", "off"),
                "mic": mic_state,
                "busy": self.agent.is_busy,
                "stats": stats,
            })

        @app.route("/api/desktop/mode", methods=["POST"])
        def desktop_mode():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            data = request.get_json(silent=True) or {}
            mode = str(data.get("mode", "")).strip().lower()
            if mode not in ("api", "local"):
                return jsonify({"ok": False, "error": "ungueltiger Modus"}), 400
            command = getattr(self.window, "desktop_command", None)
            if command is None:
                return jsonify({"ok": False, "error": "Desktop-Bruecke fehlt"}), 503
            command.emit("set_mode", mode)
            return jsonify({"ok": True, "mode": mode})

        @app.route("/api/desktop/settings", methods=["GET", "POST"])
        def desktop_settings():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            if request.method == "GET":
                from dataclasses import fields
                hidden = {"web_password", "telegram_bot_token", "satellite_token"}
                values = {}
                for field in fields(type(self.settings)):
                    if field.name in hidden:
                        continue
                    value = getattr(self.settings, field.name, None)
                    if isinstance(value, (str, int, float, bool)) or value is None:
                        values[field.name] = value
                values["api_key"] = ""
                values["api_key_set"] = bool(
                    (getattr(self.settings, "api_key", "") or "").strip())
                return jsonify({"ok": True, "settings": values})

            data = request.get_json(silent=True) or {}
            values = data.get("settings", data)
            if not isinstance(values, dict):
                return jsonify({"ok": False, "error": "ungueltige Einstellungen"}), 400
            command = getattr(self.window, "desktop_command", None)
            if command is None:
                return jsonify({"ok": False, "error": "Desktop-Bruecke fehlt"}), 503
            command.emit("apply_settings", values)
            return jsonify({"ok": True})

        @app.route("/api/desktop/voice", methods=["GET", "POST"])
        def desktop_voice():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            command = getattr(self.window, "desktop_command", None)
            if command is None:
                return jsonify({"ok": False, "error": "Desktop-Bruecke fehlt"}), 503
            if request.method == "GET":
                active = bool(getattr(
                    getattr(self.window, "voice", None), "is_listening", lambda: False)())
                return jsonify({"ok": True, "enabled": active,
                                "state": getattr(self.window, "_voice_state", "off")})
            data = request.get_json(silent=True) or {}
            command.emit("set_voice", bool(data.get("enabled")))
            return jsonify({"ok": True, "enabled": bool(data.get("enabled"))})

        @app.route("/api/desktop/level")
        def desktop_level():
            """Live-Mikrofonpegel fuer das Pulsieren des Kerns."""
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            voice = getattr(self.window, "voice", None)
            state = getattr(self.window, "_voice_state", "off")
            # Im Standby ist das Mikrofon nur fuer das Wake-Word offen.
            # Ein eingefrorener Pegel der letzten Aufnahme liess den Kern
            # dauerhaft pulsieren ("er hoert noch zu"). Nur echte
            # Aufnahmen duerfen den Pegel treiben.
            level = float(getattr(voice, "_level", 0.0) or 0.0)
            if state != "listening":
                level = 0.0
            gate = getattr(voice, "_gate", None)
            signal_ok = bool(getattr(voice, "_mic_signal_ok", False))
            if gate is not None and bool(
                    getattr(gate, "has_stream", lambda: False)()):
                signal_ok = True
            # Dieser Endpunkt wird im 120-ms-Takt abgefragt. Darum liefert er
            # den Sprachzustand gleich mit: die Statuszeile oben schaltet so
            # beim Wake-Word sofort um statt erst beim naechsten 3-s-Poll.
            return jsonify({
                "ok": True, "level": level, "state": state,
                "voice_active": bool(getattr(
                    voice, "is_listening", lambda: False)()),
                "mic_signal_ok": signal_ok,
                "busy": bool(self.agent.is_busy),
                # Bau-Modus: Fortschritt fuer den Balken in der Statuszeile.
                "task": bool(getattr(self.agent, "task_active", False)),
                "progress": int(getattr(self.agent, "task_progress", 0) or 0),
                "progress_text": str(getattr(self.agent, "task_text", "") or ""),
                # Offene Zugriffsanfrage (request_secret): die Seite zeigt
                # dann ein Eingabefeld dafuer.
                "need": _pending_need(),
            })

        @app.route("/api/desktop/mic", methods=["GET"])
        def desktop_mic():
            """Eingabegeraete auflisten und auf Wunsch den Pegel messen."""
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            from jarvis.voice import mic_select
            measure = str(request.args.get("measure", "")).lower() in (
                "1", "true", "yes")
            if measure:
                devices = mic_select.rank(seconds=0.6,
                                          exclude_loopback=False)
            else:
                devices = mic_select.input_devices(exclude_loopback=False)
            active = getattr(getattr(self.window, "voice", None),
                             "_mic_label", "")
            return jsonify({
                "ok": True,
                "devices": devices,
                "active": active,
                "silence_peak": mic_select.SILENCE_PEAK,
            })

        @app.route("/api/desktop/clear", methods=["POST"])
        def desktop_clear():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            command = getattr(self.window, "desktop_command", None)
            if command is None:
                return jsonify({"ok": False, "error": "Desktop-Bruecke fehlt"}), 503
            command.emit("clear_history", None)
            with self._events_lock:
                self._events = []
            return jsonify({"ok": True})

        @app.route("/api/desktop/stop", methods=["POST"])
        def desktop_stop():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            command = getattr(self.window, "desktop_command", None)
            if command is None:
                return jsonify({"ok": False, "error": "Desktop-Bruecke fehlt"}), 503
            command.emit("stop", None)
            return jsonify({"ok": True})

        @app.route("/api/cert")
        def cert_download():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            if not self._ssl:
                return jsonify({"ok": False, "error": "HTTPS nicht aktiv"}), 404
            return send_file(self._ssl[0], mimetype="application/x-x509-ca-cert",
                             as_attachment=True, download_name="jarvis.crt")

        @app.route("/api/screen")
        def screen():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            try:
                max_w = int(request.args.get("w", 720))
            except (TypeError, ValueError):
                max_w = 720
            try:
                quality = int(request.args.get("q", 50))
            except (TypeError, ValueError):
                quality = 50
            try:
                data = self._capture_screen_jpeg(max_width=max_w, quality=quality)
            except Exception as exc:
                log.warning("Screen-Capture fehlgeschlagen: %s", exc)
                return jsonify({"ok": False, "error": f"Bildschirm nicht verfuegbar: {exc}"}), 503
            return send_file(io.BytesIO(data), mimetype="image/jpeg")

        @app.route("/api/remote/meta")
        def remote_meta():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            try:
                width, height = self._remote_screen_size()
            except Exception as exc:
                return jsonify({"ok": False, "error": str(exc)}), 503
            return jsonify({"ok": True, "width": width, "height": height})

        @app.route("/api/remote", methods=["POST"])
        def remote():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            data = request.get_json(silent=True) or {}
            action = str(data.get("action", "")).strip().lower()
            try:
                ok, msg = self._remote_input(action, data)
            except Exception as exc:
                log.warning("Remote-Eingabe fehlgeschlagen: %s", exc)
                return jsonify({"ok": False, "error": f"Eingabe fehlgeschlagen: {exc}"}), 500
            return jsonify({"ok": ok, "msg": msg})

        @app.route("/api/camframe", methods=["POST"])
        def camframe():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            f = request.files.get("frame")
            if not f:
                return jsonify({"ok": False, "error": "kein Bild"}), 400
            data = f.read(MAX_CONTENT_LENGTH + 1)
            if len(data) > MAX_CONTENT_LENGTH:
                return jsonify({"ok": False, "error": "Datei zu gross"}), 413
            if not data:
                return jsonify({"ok": False, "error": "leer"}), 400
            self._on_camframe(data)
            return jsonify({"ok": True})

        @app.route("/api/camera/frame.jpg", methods=["GET"])
        def camera_frame():
            """Letztes Handy-Kamerabild fuer die Desktop-Oberflaeche.

            Die Frames kommen per WebSocket oder POST herein. Im Headless-/
            Tauri-Modus gibt es kein sichtbares Qt-Fenster, deshalb holt sich
            die Web-Oberflaeche das Bild hier ab.
            """
            if not self._check_auth():
                return ("", 401)
            if not self._cam_jpeg or time.monotonic() - self._cam_ts > 5.0:
                return ("", 204)
            return (self._cam_jpeg, 200, {
                "Content-Type": "image/jpeg",
                "Cache-Control": "no-store, max-age=0",
            })

        @app.route("/api/camera/stream.mjpg")
        def camera_stream():
            """MJPEG-Livestream der Handy-Kamera.

            Ein einzelner HTTP-Stream statt Einzelbild-Polling: jeder neue
            Frame geht sofort raus. Das nimmt die Wartezeit des 300-ms-Polls
            und das Ruckeln durch Objekt-URLs heraus.
            """
            if not self._check_auth():
                return ("", 401)

            def generate():
                last_ts = -1.0
                idle_since = time.monotonic()
                while True:
                    data = self._cam_jpeg
                    ts = self._cam_ts
                    if data and ts != last_ts:
                        last_ts = ts
                        idle_since = time.monotonic()
                        yield (b"--frame\r\nContent-Type: image/jpeg\r\n"
                               b"Content-Length: " + str(len(data)).encode()
                               + b"\r\n\r\n" + data + b"\r\n")
                    elif time.monotonic() - idle_since > 8.0:
                        # Kamera aus: Stream beenden, die UI fragt neu an.
                        break
                    time.sleep(0.01)

            return app.response_class(
                generate(),
                mimetype="multipart/x-mixed-replace; boundary=frame",
                headers={"Cache-Control": "no-store"},
            )

        @app.route("/api/login", methods=["POST"])
        def login():
            ip = self._client_ip()
            wait = self._login_blocked(ip)
            if wait:
                return jsonify({
                    "ok": False,
                    "error": f"Zu viele Versuche - bitte {wait} Sekunden warten.",
                }), 429
            data = request.get_json(silent=True) or {}
            pw = str(data.get("password", ""))
            if self._password_ok(pw):
                self._prune_sessions()
                token = secrets.token_urlsafe(24)
                with self._login_lock:
                    self._sessions[token] = time.time() + 3600 * 24 * 30
                    self._login_fails.pop(ip, None)
                resp = jsonify({"ok": True})
                resp.set_cookie("jarvis_web", token, httponly=True, samesite="Lax",
                                secure=bool(self.use_https) and request.is_secure,
                                max_age=3600 * 24 * 30)
                return resp
            self._note_login_fail(ip)
            return jsonify({"ok": False, "error": "Falsches Passwort"}), 401

        @app.route("/api/events")
        def events():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            try:
                since = int(request.args.get("since", "-1"))
            except ValueError:
                since = -1
            with self._events_lock:
                if since < 0:
                    items = self._events[-50:]
                else:
                    items = [e for e in self._events if e["id"] > since]
            return jsonify({"ok": True, "events": items,
                            "last_id": self._events[-1]["id"] if self._events else 0})

        @app.route("/api/send", methods=["POST"])
        def send():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            data = request.get_json(silent=True) or {}
            text = str(data.get("text", "")).strip()[:4000]
            if not text:
                return jsonify({"ok": False, "error": "leere Nachricht"}), 400
            self._log_web_message("DU", text)
            preset = self._extract_preset(text)
            if preset is not None:
                self._emit("user", text=text)
                self._handle_preset_fastpath(preset)
                return jsonify({"ok": True})
            self._emit("user", text=text)
            self._web_pending = True
            self.agent.submit(text, source="web")
            return jsonify({"ok": True})

        @app.route("/api/confirm", methods=["POST"])
        def confirm():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            data = request.get_json(silent=True) or {}
            key = str(data.get("key", ""))
            approve = bool(data.get("approve"))
            pending = self._pending_confirm
            if pending is not None and pending[0] == key:
                evt, result = pending[1], pending[2]
                result["val"] = approve
                evt.set()
                self._pending_confirm = None
                return jsonify({"ok": True, "approved": approve})
            return jsonify({"ok": False, "error": "Keine offene Bestaetigung"}), 404

        @app.route("/api/secret", methods=["GET", "POST"])
        def secret_entry():
            """Zugangsdaten: anzeigen, eintragen, Anfrage abbrechen.

            Der eingetragene Wert geht NIE an das Modell - er wird nur lokal
            gespeichert und ist fuer Werkzeuge lesbar. Antworten enthalten
            ausschliesslich Namen und maskierte Werte.
            """
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            from jarvis import secrets_store

            if request.method == "GET":
                return jsonify({
                    "ok": True,
                    "entries": [
                        {"name": k, "masked": secrets_store.masked(k)}
                        for k in secrets_store.names()
                    ],
                    "need": secrets_store.pending(),
                })
            data = request.get_json(silent=True) or {}
            name = str(data.get("name", "")).strip()
            if data.get("cancel"):
                secrets_store.cancel(name)
                return jsonify({"ok": True, "cancelled": True})
            value = str(data.get("value", "")).strip()
            if not secrets_store.valid_name(name):
                return jsonify({"ok": False, "error": "Name ungueltig"}), 400
            if not value:
                return jsonify({"ok": False, "error": "Wert ist leer"}), 400
            if not secrets_store.set_value(name, value):
                return jsonify({"ok": False, "error": "Speichern fehlgeschlagen"}), 500
            return jsonify({"ok": True, "name": name,
                            "masked": secrets_store.masked(name)})

        @app.route("/api/presets")
        def presets():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            try:
                from jarvis.tools.presets import preset_names
                return jsonify({"ok": True, "presets": sorted(preset_names())})
            except Exception as exc:
                return jsonify({"ok": False, "error": str(exc)}), 500

        @app.route("/api/history")
        def history():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            return jsonify({"ok": True, "entries": self._read_chat_log()})

        @app.route("/api/photo", methods=["POST"])
        def photo():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            f = request.files.get("photo")
            if f is None:
                return jsonify({"ok": False, "error": "kein Bild"}), 400
            if _upload_size(f) > MAX_CONTENT_LENGTH:
                return jsonify({"ok": False, "error": "Datei zu gross"}), 413
            prompt = str(request.form.get("prompt", "")).strip()[:800] or "Was ist auf diesem Bild zu sehen?"
            try:
                fd, path = tempfile.mkstemp(suffix=".jpg", prefix="jarvis_web_photo_")
                os.close(fd)
                f.save(path)
                # Bild normalisieren: einheitliches JPEG, max. 1280 px. Verhindert,
                # dass der Browser ein riesiges/originales (ggf. HEIC-)Bild dekodieren
                # muss und dabei abstuerzt.
                try:
                    self._normalize_image(path, max_side=1280)
                    # Kleine Anzeige-Kopie fuer den Browser erzeugen: verhindert,
                    # dass der Renderer ein riesiges Original decodieren muss und
                    # dabei abstuerzt (Decoder-OOM auf dem Handy).
                    fd2, disp = tempfile.mkstemp(suffix=".jpg", prefix="jarvis_web_thumb_")
                    os.close(fd2)
                    self._normalize_image(path, disp, max_side=720)
                    log.info("Foto empfangen & normalisiert: %s (anzeige %s)", path, disp)
                except Exception as exc:
                    log.warning("Bild-Normalisierung fehlgeschlagen: %s", exc)
                    # Original NIEMALS servieren (koennte Browser beim Dekodieren
                    # crashen, z.B. HEIC). Lieber Fehler retournieren.
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                    return jsonify(
                        {"ok": False, "error": "Bildformat wird nicht unterstuetzt."}
                    ), 415
            except Exception as exc:
                return jsonify({"ok": False, "error": f"Speichern fehlgeschlagen: {exc}"}), 500
            token = self._add_upload(disp)
            self._emit("user", text="[Foto]", photo=f"/api/uploads/{token}")
            threading.Thread(
                target=self._analyze_in_thread, args=(path, prompt), daemon=True
            ).start()
            return jsonify({"ok": True, "photo": f"/api/uploads/{token}"})

        @app.route("/api/voice", methods=["POST"])
        def voice():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            f = request.files.get("audio")
            if f is None:
                return jsonify({"ok": False, "error": "keine Audiodatei"}), 400
            if _upload_size(f) > MAX_CONTENT_LENGTH:
                return jsonify({"ok": False, "error": "Datei zu gross"}), 413
            filename = f.filename or "voice.webm"
            suffix = os.path.splitext(filename)[1][:8] or ".webm"
            try:
                fd, path = tempfile.mkstemp(suffix=suffix, prefix="jarvis_web_voice_")
                os.close(fd)
                f.save(path)
            except Exception as exc:
                return jsonify({"ok": False, "error": f"Speichern fehlgeschlagen: {exc}"}), 500
            # Kein Platzhalter-Event: die erkannte Nachricht wird gleich
            # als einziges "user"-Event gesendet. Sonst stand jede
            # Sprachnachricht doppelt im Chat.
            threading.Thread(
                target=self._voice_in_thread, args=(path,), daemon=True
            ).start()
            return jsonify({"ok": True})

        @app.route("/api/set_tts", methods=["POST"])
        def set_tts():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            data = request.get_json(silent=True) or {}
            self._web_tts_enabled = bool(data.get("enabled", self._web_tts_enabled))
            try:
                self.settings.web_tts = self._web_tts_enabled
                self.settings.save()
            except Exception:
                pass
            return jsonify({"ok": True, "enabled": self._web_tts_enabled})

        @app.route("/api/tts/voice")
        def tts_voice():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            from jarvis.config.settings import piper_dir
            from jarvis.tts.edge_tts import EDGE_VOICES
            from jarvis.tts.kokoro_tts import KOKORO_VOICES
            import glob as _glob
            import os as _os

            piper_installed = []
            try:
                for f in sorted(_glob.glob(_os.path.join(piper_dir(), "*.onnx"))):
                    piper_installed.append(_os.path.splitext(_os.path.basename(f))[0])
            except Exception:
                pass
            return jsonify({
                "ok": True,
                "enabled": self._web_tts_enabled,
                "engine": getattr(self.settings, "tts_engine", "edge"),
                "pitch": getattr(self.settings, "tts_pitch", 0),
                "warmth": getattr(self.settings, "tts_warmth", 0),
                "rate": getattr(self.settings, "tts_rate", 185),
                "volume": getattr(self.settings, "tts_volume", 0.9),
                "edge_voice": getattr(self.settings, "tts_edge_voice", ""),
                "piper_voice": getattr(self.settings, "piper_voice", ""),
                "kokoro_voice": getattr(self.settings, "kokoro_voice", ""),
                "edge_voices": [{"id": vid, "label": label} for vid, label in EDGE_VOICES],
                "kokoro_voices": [
                    {"id": vid, "label": label} for vid, label in KOKORO_VOICES
                ],
                "piper_voices": piper_installed,
            })

        @app.route("/api/tts/voice", methods=["POST"])
        def tts_voice_set():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            data = request.get_json(silent=True) or {}
            engine = str(data.get("engine", "")).strip().lower()
            edge_voice = str(data.get("edge_voice", "")).strip()
            piper_voice = str(data.get("piper_voice", "")).strip()
            kokoro_voice = str(data.get("kokoro_voice", "")).strip()
            tts = getattr(self.window, "tts", None)
            try:
                if engine in ("edge", "piper", "sapi", "kokoro"):
                    self.settings.tts_engine = engine
                    if tts is not None and hasattr(tts, "set_engine"):
                        tts.set_engine(engine)
                if edge_voice:
                    self.settings.tts_edge_voice = edge_voice
                    if tts is not None and hasattr(tts, "set_edge_voice"):
                        tts.set_edge_voice(edge_voice)
                if piper_voice:
                    self.settings.piper_voice = piper_voice
                    if tts is not None and hasattr(tts, "set_piper_voice"):
                        tts.set_piper_voice(piper_voice)
                if kokoro_voice:
                    self.settings.kokoro_voice = kokoro_voice
                    if tts is not None and hasattr(tts, "set_kokoro_voice"):
                        tts.set_kokoro_voice(kokoro_voice)
                if data.get("pitch") is not None:
                    try:
                        pitch = max(-6, min(6, int(data.get("pitch"))))
                    except (TypeError, ValueError):
                        pitch = int(getattr(self.settings, "tts_pitch", 0) or 0)
                    self.settings.tts_pitch = pitch
                    if tts is not None and hasattr(tts, "set_pitch"):
                        tts.set_pitch(pitch)
                if data.get("warmth") is not None:
                    try:
                        warmth = max(0, min(100, int(data.get("warmth"))))
                    except (TypeError, ValueError):
                        warmth = int(getattr(self.settings, "tts_warmth", 0) or 0)
                    self.settings.tts_warmth = warmth
                    if tts is not None and hasattr(tts, "set_warmth"):
                        tts.set_warmth(warmth)
                if data.get("rate") is not None:
                    try:
                        rate = max(120, min(260, int(data.get("rate"))))
                    except (TypeError, ValueError):
                        rate = int(getattr(self.settings, "tts_rate", 185) or 185)
                    self.settings.tts_rate = rate
                    if tts is not None and hasattr(tts, "set_rate"):
                        tts.set_rate(rate)
                if data.get("volume") is not None:
                    try:
                        volume = max(0.1, min(1.0, float(data.get("volume"))))
                    except (TypeError, ValueError):
                        volume = float(getattr(self.settings, "tts_volume", 0.9) or 0.9)
                    self.settings.tts_volume = volume
                    if tts is not None and hasattr(tts, "set_volume"):
                        tts.set_volume(volume)
                self.settings.save()
            except Exception as exc:
                log.warning("TTS-Stimme konnte nicht gespeichert werden: %s", exc)
                return jsonify({"ok": False, "error": str(exc)}), 500
            return jsonify({"ok": True,
                            "engine": self.settings.tts_engine,
                            "edge_voice": self.settings.tts_edge_voice,
                            "kokoro_voice": getattr(self.settings, "kokoro_voice", ""),
                            "piper_voice": self.settings.piper_voice})

        @app.route("/api/tts/test", methods=["POST"])
        def tts_test():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            data = request.get_json(silent=True) or {}
            text = str(data.get("text", "Hallo, ich bin Jarvis."))[:500]
            tts = getattr(self.window, "tts", None)
            if tts is None:
                return jsonify({"ok": False, "error": "Stimme nicht verfuegbar"}), 503
            try:
                fd, apath = tempfile.mkstemp(suffix=".wav", prefix="jarvis_web_ttstest_")
                os.close(fd)
                if not self._synthesize_via_subprocess(text, apath, tts):
                    try:
                        os.remove(apath)
                    except OSError:
                        pass
                    return jsonify(
                        {"ok": False,
                         "error": "Synthese fehlgeschlagen - Piper/Edge aktiv?"}), 502
                token = self._add_upload(apath)
                return jsonify({"ok": True, "url": f"/api/tts/{token}"})
            except Exception as exc:
                log.warning("TTS-Test fehlgeschlagen: %s", exc)
                return jsonify({"ok": False, "error": str(exc)}), 500

        @app.route("/api/wol", methods=["POST"])
        def wol():
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            hosts = getattr(self.settings, "web_wol_hosts", "") or ""
            entries = []
            for item in hosts.split(","):
                item = item.strip()
                if not item:
                    continue
                name, sep, mac = item.partition("=")
                if not mac:
                    mac, name = name, "Ziel"
                ok = self._send_wol(mac.strip())
                entries.append({"name": name.strip() or "Ziel", "mac": mac.strip(), "sent": ok})
            if not entries:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "error": "Keine Wake-on-Lan-Ziele konfiguriert (web_wol_hosts in config.json)",
                        }
                    ),
                    400,
                )
            return jsonify({"ok": True, "hosts": entries})

        @app.route("/api/uploads/<token>")
        def upload(token):
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            path = self._upload_path(token)
            if not path or not os.path.isfile(path):
                return jsonify({"ok": False, "error": "nicht gefunden"}), 404
            return send_file(path, mimetype="image/jpeg")

        @app.route("/api/tts/<token>")
        def tts_audio(token):
            if not self._check_auth():
                return jsonify({"ok": False, "error": "nicht angemeldet"}), 401
            path = self._upload_path(token)
            if not path or not os.path.isfile(path):
                return jsonify({"ok": False, "error": "nicht gefunden"}), 404
            return send_file(path, mimetype="audio/wav")

        # Kamera-Stream ueber WebSocket auf demselben Port (wiederverwendet das
        # bereits akzeptierte Zertifikat). Faellt der Client auf HTTP-POST zurueck.
        try:
            from flask_sock import Sock

            self._sock = Sock(app)

            @self._sock.route("/ws/cam")
            def cam_ws(ws):
                from flask import request as _req

                token = _req.cookies.get("jarvis_web", "")
                if not self._valid_token(str(token)):
                    return
                log.info("Kamera-WebSocket verbunden")
                try:
                    while True:
                        msg = ws.receive()
                        if msg is None:
                            break
                        if isinstance(msg, bytes):
                            self._on_camframe(msg)
                except Exception:
                    log.warning("Kamera-WebSocket beendet", exc_info=True)

            @self._sock.route("/ws/rtc")
            def rtc_ws(ws):
                import asyncio as _asyncio

                from flask import request as _req

                token = _req.cookies.get("jarvis_web", "")
                if not self._valid_token(str(token)):
                    return
                # Worker-Thread braucht ein Event-Loop (RTCRtpSender ruft
                # asyncio.get_event_loop() auf), sonst bricht die Verbindung
                # sofort ab.
                _asyncio.set_event_loop(_rtc_running_loop())
                try:
                    from aiortc import RTCPeerConnection

                    from jarvis.bridge.rtc_screen import ScreenVideoTrack
                except Exception as exc:
                    log.warning("WebRTC nicht verfuegbar: %s", exc)
                    try:
                        ws.send("")
                    except Exception:
                        pass
                    return
                log.info("RTC-WebSocket verbunden")
                peer = None
                track = None
                try:
                    while True:
                        msg = ws.receive()
                        if msg is None:
                            break
                        if isinstance(msg, bytes):
                            continue
                        try:
                            data = json.loads(str(msg))
                        except Exception:
                            continue
                        typ = data.get("type")
                        if typ == "offer" and peer is None:
                            try:
                                rtc_fps = int(data.get("fps", 24))
                            except (TypeError, ValueError):
                                rtc_fps = 24
                            try:
                                rtc_w = int(data.get("maxWidth", 1280))
                            except (TypeError, ValueError):
                                rtc_w = 1280
                            rtc_w = max(320, min(rtc_w, 2560))
                            peer = RTCPeerConnection()
                            track = ScreenVideoTrack(fps=rtc_fps, max_width=rtc_w)
                            peer.addTrack(track)

                            def state(note=[]):
                                try:
                                    log.info("RTC-Zustand: %s", peer.connectionState)
                                except Exception:
                                    pass

                            peer.on("connectionstatechange", state)
                            peer.on("datachannel", self._on_rtc_channel)
                            sdp = _rtc_run(_rtc_answer(peer, data.get("sdp", "")))
                            ws.send(json.dumps({"type": "answer", "sdp": sdp}))
                except Exception as exc:
                    log.warning("RTC-Verbindung beendet: %s", exc)
                finally:
                    if peer is not None:
                        try:
                            _rtc_run(peer.close(), timeout=5)
                        except Exception:
                            pass
                    if track is not None:
                        try:
                            track.stop()
                        except Exception:
                            pass

            @self._sock.route("/ws/screen")
            def scr_ws(ws):
                from flask import request as _req

                token = _req.cookies.get("jarvis_web", "")
                if not self._valid_token(str(token)):
                    return
                log.info("Screen-WebSocket verbunden")
                # Aufloesung/FPS kommen vom Handy (Stream-Einstellungen).
                try:
                    max_w = int(_req.args.get("w", 720))
                except (TypeError, ValueError):
                    max_w = 720
                max_w = max(320, min(max_w, 2560))
                try:
                    fps = float(_req.args.get("fps", 8))
                except (TypeError, ValueError):
                    fps = 8.0
                fps = max(1.0, min(fps, 30.0))
                try:
                    quality = int(_req.args.get("q", 50))
                except (TypeError, ValueError):
                    quality = 50
                try:
                    while True:
                        try:
                            aktiv = self._remote_active()
                            data = self._capture_screen_jpeg(
                                fast=aktiv, max_width=max_w, quality=quality
                            )
                        except Exception as exc:
                            log.warning("Screen-Capture fehlgeschlagen: %s", exc)
                            break
                        try:
                            ws.send(data)
                        except Exception:
                            break
                        # Gewaehlte Bildrate; waehrend der Steuerung etwas
                        # schneller, damit der Cursor fluessig folgt.
                        delay = 1.0 / fps
                        if aktiv:
                            delay = min(delay, 0.12)
                        time.sleep(max(0.02, delay))
                except Exception:
                    log.warning("Screen-WebSocket beendet", exc_info=True)
            @self._sock.route("/ws/remote")
            def remote_ws(ws):
                from flask import request as _req

                token = _req.cookies.get("jarvis_web", "")
                if not self._valid_token(str(token)):
                    return
                log.info("Remote-WebSocket verbunden")
                try:
                    while True:
                        msg = ws.receive()
                        if msg is None:
                            break
                        if isinstance(msg, bytes):
                            continue
                        try:
                            data = json.loads(str(msg))
                        except Exception:
                            continue
                        action = str(data.get("action", "")).strip().lower()
                        self._remote_input(action, data)
                except Exception:
                    log.warning("Remote-WebSocket beendet", exc_info=True)
        except Exception as exc:
            log.warning("WebSocket-Route (Kamera) nicht verfuegbar: %s", exc)

    def _speak(self, text: str) -> None:
        """Synthetisiert Antwort zu WAV und stoesst eine Audio-Wiedergabe im Handy an.

        Die Synthese laeuft in einem eigenen Subprozess, damit ein Absturz der
        nativen TTS-Bibliothek (Piper/ONNX, SAPI) Jarvis nicht beendet.
        """
        threading.Thread(
            target=self._speak_blocking, args=(text,), daemon=True,
            name="jarvis-web-tts",
        ).start()

    def stop_audio(self) -> None:
        """Stoppt die Sprachausgabe im Browser sofort (Barge-In/Stopp).

        Die Web-Oberflaeche spielt Antworten selbst ab; ohne dieses Signal
        laeuft dort ein bereits gestartetes Audio bis zum Ende weiter, auch
        wenn das lokale TTS schon gestoppt ist.
        """
        try:
            self._emit("audio_stop")
        except Exception:
            log.debug("Audio-Stopp an die Weboberflaeche fehlgeschlagen",
                      exc_info=True)

    def _speak_blocking(self, text: str) -> None:
        if not self._web_tts_enabled:
            return
        tts = getattr(self.window, "tts", None)
        if tts is None:
            return
        try:
            fd, apath = tempfile.mkstemp(suffix=".wav", prefix="jarvis_web_tts_")
            os.close(fd)
            if not self._synthesize_via_subprocess(text, apath, tts):
                try:
                    os.remove(apath)
                except OSError:
                    pass
                return
            token = self._add_upload(apath)
            self._emit("audio", url=f"/api/tts/{token}")
        except Exception as exc:
            log.warning("Web-TTS fehlgeschlagen: %s", exc)

    @staticmethod
    def _synthesize_via_subprocess(text: str, out_path: str, tts) -> bool:
        """Laesst eine externe Hilfsdatei die Sprache erzeugen (isoliert)."""
        helper = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "tts", "_web_synth.py"
        )
        helper = os.path.abspath(helper)
        if not os.path.isfile(helper):
            log.warning("Web-TTS-Hilfsskript fehlt: %s", helper)
            return False
        if getattr(sys, "frozen", False):
            return WebBridge._synthesize_inline(text, out_path, tts, helper)
        # Text ueber Temporärdatei uebergeben (argv-Encoding vermeiden).
        tfd, txt_path = tempfile.mkstemp(suffix=".txt", prefix="jarvis_web_tts_")
        try:
            with os.fdopen(tfd, "w", encoding="utf-8") as fh:
                fh.write((text or "")[:1500])
            piper = getattr(tts, "_piper", None)
            model_dir = getattr(piper, "model_dir", "") or ""
            voice = getattr(piper, "voice_name", "") or ""
            edge_voice = getattr(tts, "_edge_voice", "") or ""
            engine = getattr(tts, "_engine_name", "") or ""
            kokoro = getattr(tts, "_kokoro", None)
            kokoro_dir = getattr(kokoro, "model_dir", "") or ""
            kokoro_voice = getattr(kokoro, "voice_name", "") or ""
            pitch = str(getattr(tts, "_pitch", 0) or 0)
            warmth = str(getattr(tts, "_warmth", 0) or 0)
            proc = subprocess.run(
                [sys.executable, helper, txt_path, out_path, model_dir, voice,
                 edge_voice, engine, kokoro_dir, kokoro_voice, pitch, warmth],
                timeout=120,
                capture_output=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 100:
                return True
            log.warning(
                "Web-TTS Subprozess fehlgeschlagen (rc=%s): %s",
                proc.returncode,
                proc.stderr.decode("utf-8", "replace")[:400],
            )
            return False
        except subprocess.TimeoutExpired:
            log.warning("Web-TTS Subprozess Zeitueberschreitung")
            return False
        except Exception as exc:
            log.warning("Web-TTS Subprozess-Aufruf fehlgeschlagen: %s", exc)
            return False
        finally:
            try:
                os.remove(txt_path)
            except OSError:
                pass

    @staticmethod
    def _synthesize_inline(text: str, out_path: str, tts, helper: str) -> bool:
        import importlib.util

        tfd, txt_path = tempfile.mkstemp(suffix=".txt", prefix="jarvis_web_tts_")
        try:
            with os.fdopen(tfd, "w", encoding="utf-8") as fh:
                fh.write((text or "")[:1500])
            spec = importlib.util.spec_from_file_location("_jarvis_web_synth", helper)
            if spec is None or spec.loader is None:
                log.warning("Web-TTS-Hilfsskript konnte nicht geladen werden: %s", helper)
                return False
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            piper = getattr(tts, "_piper", None)
            kokoro = getattr(tts, "_kokoro", None)
            argv = [
                helper, txt_path, out_path,
                getattr(piper, "model_dir", "") or "",
                getattr(piper, "voice_name", "") or "",
                getattr(tts, "_edge_voice", "") or "",
                getattr(tts, "_engine_name", "") or "",
                getattr(kokoro, "model_dir", "") or "",
                getattr(kokoro, "voice_name", "") or "",
                str(getattr(tts, "_pitch", 0) or 0),
                str(getattr(tts, "_warmth", 0) or 0),
            ]
            with _SYNTH_LOCK:
                old_argv = sys.argv
                sys.argv = argv
                try:
                    rc = module.main()
                finally:
                    sys.argv = old_argv
            if rc == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 100:
                return True
            log.warning("Web-TTS-Synthese fehlgeschlagen (rc=%s)", rc)
            return False
        except Exception as exc:
            log.warning("Web-TTS-Synthese fehlgeschlagen: %s", exc)
            return False
        finally:
            try:
                os.remove(txt_path)
            except OSError:
                pass

    def _analyze_in_thread(self, path: str, prompt: str) -> None:
        """Gibt das Foto wirklich an den Agenten weiter, damit das (Vision-)Modell
        es als Kontext 'sieht' und spaetere Fragen dazu beantworten kann.
        Die Antwort kommt ueber agent.reply_ready -> _on_reply_ready (mit Sprachausgabe).
        """
        try:
            self._web_pending = True
            self.window.agent.submit_image(path, prompt, source="web")
        except Exception as exc:
            self._web_pending = False
            log.exception("Web-Vision fehlgeschlagen")
            self._emit("error", text=f"Bildanalyse fehlgeschlagen: {exc}")
        # Bildpfad wird NICHT geloescht, damit es im Chat angezeigt bleibt.

    @staticmethod
    def _normalize_image(src: str, dst: str | None = None, max_side: int = 1280) -> None:
        """Liest *src*, konvertiert zu RGB, skaliert auf max. *max_side* px und
        schreibt als JPEG nach *dst* (oder *src*, wenn None).

        HEIC/PNG/etc. werden so zu einheitlichen, browserfreundlichen JPEGs.
        """
        from PIL import Image, ImageOps

        try:
            import pillow_heif  # HEIC/HEIF-Unterstuetzung (iPhone-Fotos)
            pillow_heif.register_heif_opener()
        except Exception:
            pass

        if dst is None:
            dst = src
        with Image.open(src) as img:
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            img = img.convert("RGB")
            if max(img.size) > max_side:
                ratio = max_side / max(img.size)
                img = img.resize(
                    (int(img.size[0] * ratio), int(img.size[1] * ratio)),
                    Image.LANCZOS,
                )
            img.save(dst, format="JPEG", quality=85)

    @staticmethod
    def _image_to_data_url(path: str) -> str:
        """Liest ein Bild, verkleinert es (max. 1024 px) und liefert ein JPEG-Data-URL.

        Groeße Handy-Fotos ueberschreiten sonst das LM-Studio-Limit (Fehler 400).
        """
        try:
            from PIL import Image
            import io
            with Image.open(path) as img:
                img = img.convert("RGB")
                max_side = 1024
                if max(img.size) > max_side:
                    ratio = max_side / max(img.size)
                    img = img.resize(
                        (int(img.size[0] * ratio), int(img.size[1] * ratio)),
                        Image.LANCZOS,
                    )
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=82)
                return base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception as exc:
            log.warning("Bild-Verkleinerung fehlgeschlagen, nutze Original: %s", exc)
        with open(path, "rb") as fh:
            return base64.b64encode(fh.read()).decode("ascii")

    def _voice_in_thread(self, path: str) -> None:
        try:
            transcriber = getattr(self.window, "transcriber", None)
            if transcriber is None:
                raise RuntimeError("Spracherkennung ist nicht verfügbar")
            lang = getattr(self.settings, "stt_language", "de")
            text = transcriber.transcribe_file(path, language=lang)
            text = (text or "").strip()
            if not text:
                self._emit("error", text="Keine Sprache erkannt – bitte noch einmal.")
                return
            self._log_web_message("DU", text)
            self._emit("user", text=text)
            self._web_pending = True
            self.agent.submit(text, source="web")
        except Exception as exc:
            log.exception("Web-Spracherkennung fehlgeschlagen")
            self._emit("error", text=f"Spracherkennung fehlgeschlagen: {exc}")
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    # ------------------------------------------------------------------
    # Chat-Verlauf fuer Erstladung
    # ------------------------------------------------------------------
    @staticmethod
    def _log_web_message(who: str, text: str) -> None:
        """Schreibt Web-Nachrichten in dasselbe Tagesprotokoll wie die GUI.

        Ohne das fehlten beim Neuladen alle vom Handy gesendeten Fragen und
        nur die Jarvis-Antworten blieben stehen - das sah wie doppelte oder
        verwaiste Nachrichten aus.
        """
        clean = (text or "").strip()
        if not clean:
            return
        try:
            from jarvis.config.settings import data_dir
            import datetime

            now = datetime.datetime.now()
            folder = os.path.join(data_dir(), "chat_verlauf")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"{now:%Y-%m-%d}.txt")
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(f"[{now:%H:%M:%S}] {who}: {clean}\n")
        except Exception as exc:
            log.warning("Web-Chat-Protokoll nicht schreibbar: %s", exc)

    def _read_chat_log(self) -> List[str]:
        try:
            from jarvis.config.settings import data_dir
            import datetime
            date_str = datetime.date.today().isoformat()
            path = os.path.join(data_dir(), "chat_verlauf", f"{date_str}.txt")
            if not os.path.isfile(path):
                return []
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read().splitlines()[-80:]
        except Exception as exc:
            log.warning("Chat-Verlauf nicht lesbar: %s", exc)
            return []