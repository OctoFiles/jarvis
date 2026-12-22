"""Hauptfenster von Jarvis."""
from __future__ import annotations

import os
import re
import threading
import time

from PySide6.QtCore import Qt, QTimer, Signal, QObject, QEvent, QThread
from PySide6.QtGui import QPixmap, QIcon, QAction, QActionGroup, QCursor, QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QStyle,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from jarvis.ai.agent import Agent
from jarvis.ai.local_server import get_local_server, stop_local_server
from jarvis.ai.lm_studio_client import LMStudioClient
from jarvis.config.settings import Settings, piper_dir, kokoro_dir
from jarvis.gui import icons
from jarvis.gui.chat_widget import ChatWidget

from jarvis.gui.theme import (
    C_ACCENT_BRIGHT,
    C_ERR,
    C_LINE_STRONG,
    C_OK,
    C_TEXT_DIM,
    C_TEXT_MUTED,
    C_WARN,
    DARK_STYLESHEET,
    GAP_LG,
    GAP_MD,
    GAP_SM,
    HEADER_HEIGHT,
    RADIUS_MD,
    SIDEBAR_WIDTH,
)
from jarvis.ocr.reader import OCRReader
from jarvis.tools.registry import ToolRegistry
from jarvis.tts.engine import TTSEngine
from jarvis.tts.piper_voice import PiperTTS
from jarvis.utils.helpers import project_root, set_autostart
from jarvis.utils.logger import log
from jarvis.utils.sound import SoundPlayer, set_player
from jarvis.audio.cues import CuePlayer
from jarvis.voice.controller import VoiceController
from jarvis.voice.stt import Transcriber

MSG_NOT_FOUND = "Kein Modell-Dienst erreichbar. Pruefe Cloud-API-URL und -Key in den Einstellungen."

_GEMINI_STT_HOST = "generativelanguage.googleapis.com"


def _cloud_stt_active(settings) -> bool:
    """True, wenn normale Sprachbefehle ueber Gemini laufen sollen.

    Spiegelt die Auswahl in ``Transcriber._cloud_enabled``: im lokalen
    Modus, ohne API-Key oder bei explizit lokalem Whisper bleibt die
    Cloud-Erkennung aus. Nur dann darf das lokale Whisper-Modell fuer
    Barge-In und Offline-Fallback bei Bedarf geladen werden.
    """
    if bool(getattr(settings, "is_local_mode", False)):
        return False
    if not str(getattr(settings, "api_key", "") or "").strip():
        return False
    engine = str(getattr(settings, "stt_engine", "auto") or "auto").strip().lower()
    if engine in ("local", "whisper", "off"):
        return False
    if engine == "gemini":
        return True
    base_url = str(getattr(settings, "api_base_url", "") or "")
    return _GEMINI_STT_HOST in base_url

_DIALOG_SETTING_FIELDS = (
    "server_host", "server_port", "model_name", "api_base_url", "api_key",
    "llm_mode", "local_models_dir", "local_model_file", "local_runtime_dir",
    "local_port", "local_ctx", "local_gpu_layers", "local_idle_minutes",
    "vision_model", "temperature", "max_tokens",
    "whisper_model", "whisper_device", "whisper_compute", "stt_language",
    "silence_after_speech", "barge_in_enabled", "mic_device_index", "tts_enabled", "tts_engine", "tts_volume", "tts_rate",
    "tts_pitch", "tts_warmth", "tts_voice_id", "piper_voice", "tts_edge_voice", "kokoro_voice", "ocr_language",
    "wake_word_enabled", "wake_word", "wake_threshold", "ack_sound_path",
    "require_confirmation", "permission_max_tier", "autostart", "auto_listen_on_start",
    "allow_downloads", "language", "idle_animation", "hud_enabled",
    "widget_mode", "dynamic_bar_enabled", "dynamic_bar_hide_when_idle",
    "resource_watch_enabled", "ram_warn_percent",
    "gpu_warn_temp", "resource_watch_interval",
    "confirm_timeout", "history_limit", "max_tool_steps", "shutdown_delay_min",
)


def _make_chip(title: str, value: str) -> QFrame:
    """Kleiner Info-Baustein: feines Label + Wert, z.B. 'LM STUDIO verbunden'."""
    chip = QFrame()
    chip.setObjectName("chip")
    layout = QHBoxLayout(chip)
    layout.setContentsMargins(11, 5, 11, 5)
    layout.setSpacing(7)
    title_label = QLabel(title)
    value_label = QLabel(value)
    value_label.setObjectName("chipValue")
    # Der Modellname kann lang werden: gekuerzt in der Kopfzeile,
    # vollstaendig als Tooltip. Eine feste Obergrenze statt Ignored -
    # Ignored wuerde das Label auf Breite 0 kollabieren lassen.
    value_label.setMaximumWidth(190)
    value_label.setToolTip(value)
    layout.addWidget(title_label)
    layout.addWidget(value_label)
    chip.value_label = value_label  # type: ignore[attr-defined]
    return chip


class _ConnCheckWorker(QObject):
    finished = Signal(bool, str, list)

    def __init__(self, client: LMStudioClient) -> None:
        super().__init__()
        self._client = client

    def run(self) -> None:
        ok, message = self._client.check_connection()
        models = []
        if ok:
            try:
                models = self._client.list_models()
            except Exception:
                models = []
        self.finished.emit(ok, message, models)


class MainWindow(QMainWindow):
    webcam_frame = Signal(bytes)
    webcam_start = Signal()
    webcam_stop = Signal()
    # Chat-Ausgaben aus Hintergrund-Threads: Qt-Widgets duerfen NUR im
    # GUI-Thread angefasst werden - Signale marshalen dorthin.
    chat_system = Signal(str, bool)   # text, error
    chat_jarvis = Signal(str)
    runtime_setting = Signal(str, object)
    # Desktop-Befehle aus der Tauri/Web-Schicht werden im GUI-Thread ausgefuehrt.
    desktop_command = Signal(str, object)
    fastpath_done = Signal()
    # Wird von Worker-Threads emittiert (via ``_finish_fastpath``), wenn der
    # Fastpath-Watchdog im GUI-Thread starten muss. Verbunden mit einem
    # gebundenen GUI-Slot -> Qt marshalled die Ausfuehrung dorthin.
    _fp_watch_request = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.webcam_frame.connect(self._show_webcam_frame)
        self.webcam_start.connect(self._webcam_stream_start)
        self.webcam_stop.connect(self._webcam_stream_stop)
        self._webcam_latest = None
        self._webcam_last_ts = 0.0
        self._webcam_timer = None
        self.settings = Settings.load()
        # Im Tray-Betrieb gibt es kein sichtbares Qt-Fenster. Dialoge und das
        # Qt-Tray wuerden dort unsichtbar blockieren.
        self._headless = os.environ.get("JARVIS_HEADLESS") == "1"
        # Einzige Wahrheit fuer die Sprache: an/aus/Einzelaufnahme. Der
        # Schalter darf nicht mehr durch einen beendeten Thread "aus"
        # werden, waehrend der Nutzer ihn eingeschaltet hat.
        self._voice_wanted = False
        self._voice_restart_attempts = 0
        self._voice_restart_timer = None

        self.client = self._make_client()
        self.ocr_reader = OCRReader(self.settings.ocr_language)
        self.registry = ToolRegistry(self.settings, self.ocr_reader)
        self.agent = Agent(self.client, self.registry, self.settings, self)
        self.piper = PiperTTS(
            piper_dir(),
            voice_name=self.settings.piper_voice,
            allow_downloads=self.settings.allow_downloads,
        )
        # Kokoro nur laden, wenn die Stimme wirklich aktiv ist. Der Import
        # zieht numpy/requests/onnx-Vorbereitung und kostet beim Start
        # spuerbar Zeit, obwohl die meisten Profile Piper oder Edge nutzen.
        self.kokoro = None
        if (self.settings.tts_engine or "").strip().lower() == "kokoro":
            from jarvis.tts.kokoro_tts import KokoroTTS

            self.kokoro = KokoroTTS(
                kokoro_dir(),
                voice_name=self.settings.kokoro_voice,
                allow_downloads=self.settings.allow_downloads,
            )
        self.tts = TTSEngine(
            volume=self.settings.tts_volume,
            rate=self.settings.tts_rate,
            voice_id=self.settings.tts_voice_id,
            piper=self.piper,
            engine=self.settings.tts_engine,
            edge_voice=self.settings.tts_edge_voice,
            kokoro=self.kokoro,
            kokoro_voice=self.settings.kokoro_voice,
            pitch=self.settings.tts_pitch,
            warmth=self.settings.tts_warmth,
            parent=self,
        )
        # Piper-Modell schon beim Start laden, damit das erste Sprechen
        # nicht blockt (sonst ~1-3 s Latenz beim "neuronalen Stimm"-Start).
        # Start erfolgt unten sequenziell ueber _run_warmups().
        self.transcriber = Transcriber(
            model_size=self.settings.whisper_model,
            device=self.settings.whisper_device,
            compute_type=self.settings.whisper_compute,
            allow_downloads=self.settings.allow_downloads,
            # 4 statt 6 Threads: die GPU rechnet, die Kerne bleiben fuer GUI,
            # Piper-Stimme und Discord frei.
            cpu_threads=4,
            **self._stt_cloud_kwargs(),
        )
        self.voice = VoiceController(self.settings, self.transcriber, self)
        self._install_cloud_stt_preload_guard()

        # Telegram-Bridge (optional): Jarvis vom Handy steuern.
        try:
            if getattr(self.settings, "telegram_enabled", False) and (
                self.settings.telegram_bot_token or ""
            ).strip():
                from jarvis.bridge.telegram_bot import TelegramBridge
                self.tgbridge = TelegramBridge(self.settings, self)
                self.tgbridge.start()
        except Exception as exc:
            log.exception("Telegram-Bridge konnte nicht gestartet werden: %s", exc)

        # Web-Chat-Bridge (optional): mobile Chat-Seite via Tailscale/WLAN.
        # ACHTUNG: start() nicht im GUI-Thread. Bei HTTPS erzeugt es ein
        # RSA-2048-Zertifikat und ruft "ipconfig" auf - beides dauert
        # mehrere hundert ms bis Sekunden und friert das Fenster ein.
        try:
            # Headless (Tauri-Fenster) ist die Web-Seite die einzige
            # Oberflaeche - sie muss also auch ohne web_enabled starten.
            _headless = os.environ.get("JARVIS_HEADLESS") == "1"
            if getattr(self.settings, "web_enabled", False) or _headless:
                if _headless and not getattr(self.settings, "web_enabled", False):
                    # Nur der eigene Rechner: ohne web_enabled bleibt der
                    # Zugriff aus dem Netz aus.
                    os.environ.setdefault("JARVIS_WEB_HOST", "127.0.0.1")
                threading.Thread(
                    target=self._start_web_bridge, daemon=True,
                    name="jarvis-web-bridge-start",
                ).start()
        except Exception as exc:
            log.exception("Web-Bridge konnte nicht gestartet werden: %s", exc)

        # Satelliten-Server (optional): Laptop als Remote-Mikrofon/Lautsprecher.
        # Ebenfalls im Worker-Thread starten (uvicorn erzeugt einen eigenen
        # Event-Loop; darf den GUI-Thread nicht blockieren).
        try:
            if (getattr(self.settings, "satellite_enabled", False)
                    or os.environ.get("JARVIS_SATELLITE") == "1"):
                threading.Thread(
                    target=self._start_satellite_server, daemon=True,
                    name="jarvis-satellite-start",
                ).start()
        except Exception as exc:
            log.exception("Satelliten-Server konnte nicht gestartet werden: %s", exc)
        # Whisper ebenfalls vorladen: Sonst wartet der ERSTE Sprachbefehl
        # 10-20 s auf den Modell-Load (GPU). Startet jetzt, _warmup_stt
        # startet danach automatisch den Piper-Warmup (siehe _run_warmups).
        threading.Thread(target=self._run_warmups, daemon=True,
                         name="jarvis-warmup").start()
        self._answer_pending = False
        self._last_barge_in_ts = 0.0
        self._pending_voice_text = ""
        self._pending_voice_deadline = 0.0
        self._pending_voice_timer = None
        self._fastpath_busy = False
        self._closing = False
        self._pending_whisper_change = False
        self._webcam_user_closed = False
        # Whisper-Modell nach Leerlauf entladen, um RAM/VRAM freizugeben.
        # Im Hotword-Standby wird STT nicht benoetigt; nach 5 Minuten ohne
        # Sprachaktivitaet wird das Modell freigegeben und beim naechsten
        # Befehl automatisch neu geladen.
        # 5 min waren zu kurz: Nach einer Pause lud Whisper 6-10 s nach, der
        # erste Befehl wartete. 20 min halten das Modell bereit (1,6 GB RAM).
        self._stt_idle_unload_ms = 1_200_000
        self._stt_idle_timer = QTimer(self)
        self._stt_idle_timer.setSingleShot(True)
        self._stt_idle_timer.timeout.connect(self._unload_stt_if_idle)
        # Token-Streaming: Live-Blase + Satz-Streaming-TTS.
        self._stream_label = None
        self._stream_text = ""
        self._stream_spoke = False
        self._stream_speak_buf = ""
        # Alle Saetze, die in DIESER Runde schon vorgelesen wurden. Damit wird
        # eine Antwort nie zweimal gesprochen, wenn die Live-Blase vor dem
        # fertigen Text verworfen wird.
        self._turn_spoken = ""
        # Status fuer _finish_fastpath/_poll_fp_watch (QTimer wird dort
        # beim ersten Bedarf erzeugt).
        self._fp_watch_timer = None
        self._fp_watch_deadline = 0.0
        self._fp_watch_waited = 0.0
        self._last_viewer_kind = "reaktor"

        # Live-Anwendung von Einstellungen, die Jarvis ueber das set_setting-Tool
        # selbst aendert. Ueber QueuedConnection sicher im GUI-Thread ausfuehren.
        from jarvis.tools import settings_tools
        self.runtime_setting.connect(self._apply_runtime_setting, Qt.QueuedConnection)
        self.desktop_command.connect(self._on_desktop_command, Qt.QueuedConnection)
        self._live_hook_keys = (
            "tts_volume", "tts_rate", "tts_voice_id", "tts_enabled",
            "piper_voice", "tts_engine", "tts_edge_voice", "kokoro_voice",
            "tts_pitch", "tts_warmth",
        )
        for _k in self._live_hook_keys:
            settings_tools.register_live_hook(_k, lambda v, k=_k: self.runtime_setting.emit(k, v))

        self._conn_worker = None
        self._conn_retry_failed = False
        # Solange "offline" angezeigt wird, regelmaessig neu pruefen. Sonst
        # bleibt der Status haengen, wenn Jarvis vor der Internetverbindung
        # gestartet wurde (haeufigster Grund fuer dauerhaftes "offline").
        self._conn_retry = QTimer(self)
        self._conn_retry.setInterval(15000)
        self._conn_retry.timeout.connect(self.run_connection_check)
        self._tts_warned = False
        # Klar sagen, was zu tun ist. "Bereit" war beim Sprechen verwirrend.
        self._base_status = "Sag \u201eHey Jarvis\u201c"
        self._voice_state = "off"
        self._orb_flags = {"listening": False, "thinking": False, "speaking": False}
        # Der Ruhemodus blendet Spalten aus. Der echte Sichtbarkeitszustand
        # wird hier festgehalten, weil nach einem Tray-Show die Spalten sonst
        # im falschen Zustand zurueckkommen.
        self._zen_active = False

        default_sound = os.path.join(project_root(), "sounds", "ja_sir.mp3")
        if not self.settings.ack_sound_path and os.path.isfile(default_sound):
            self.settings.ack_sound_path = default_sound
            self.settings.save()
        self.sound_player = SoundPlayer(self)
        set_player(self.sound_player)

        self.setWindowTitle("Jarvis \u2013 Lokaler KI-Assistent")
        self.setMinimumSize(960, 700)
        self.resize(1180, 820)
        # Das Stylesheet wird bereits global in jarvis/main.py gesetzt
        # (app.setStyleSheet). Hier noch einmal zu setzen liess den
        # QSS-Parser ein zweites Mal ueber den kompletten Widget-Baum laufen.

        self._build_ui()
        self._apply_window_opacity(
            int(getattr(self.settings, "window_opacity", 100)), save=False)
        self._connect_signals()
        self._setup_tray()
        self._startup()

    def _start_web_bridge(self) -> None:
        """Startet die Web-Bridge im Worker-Thread (nicht im GUI-Thread)."""
        try:
            from jarvis.bridge.web_bridge import WebBridge
            self.webbridge = WebBridge(self.settings, self)
            self.webbridge.start()
        except Exception as exc:
            log.exception("Web-Bridge konnte nicht gestartet werden: %s", exc)

    def _start_satellite_server(self) -> None:
        """Startet den Satelliten-Server (Laptop-Ein-/Ausgabe) im Worker-Thread."""
        try:
            from jarvis.net.satellite_server import SatelliteServer
            self.satellite = SatelliteServer(self.settings, self)
            self.satellite.start()
        except Exception as exc:
            log.exception("Satelliten-Server konnte nicht gestartet werden: %s", exc)

    # ------------------------------------------------------------------
    def _stt_cloud_kwargs(self) -> dict:
        """Argumente fuer die Gemini-Spracherkennung des Transcriber.

        Ohne API-Key oder bei lokalem Modell bleibt es bei Whisper; sonst hoert
        Gemini direkt auf das Audio (auch Gesang) statt des kleinen
        Whisper-Modells.
        """
        local = bool(getattr(self.settings, "is_local_mode", False))
        return dict(
            cloud_api_key="" if local else (self.settings.api_key or ""),
            stt_engine=getattr(self.settings, "stt_engine", "auto"),
            cloud_model=getattr(self.settings, "stt_model", "gemini-3.5-flash-lite"),
            cloud_base_url="" if local else (self.settings.api_base_url or ""),
        )

    def _cloud_stt_active(self) -> bool:
        return _cloud_stt_active(self.settings)

    def _apply_stt_cloud_config(self) -> None:
        """Aktualisiert die Cloud-STT-Parameter des laufenden Transcribers.

        Ohne das wuerde ein Moduswechsel lokal <-> API den Transcriber mit
        den alten Werten weiterlaufen lassen (z.B. Cloud-Key im Lokalmodus
        oder fehlender Key nach dem Wechsel auf API).
        """
        transcriber = getattr(self, "transcriber", None)
        if transcriber is None:
            return
        kwargs = self._stt_cloud_kwargs()
        for attr, default in (
            ("cloud_api_key", ""),
            ("cloud_base_url", ""),
            ("cloud_model", "gemini-3.5-flash-lite"),
            ("stt_engine", "auto"),
        ):
            if hasattr(transcriber, attr):
                try:
                    setattr(transcriber, attr, kwargs.get(attr, default))
                except Exception:
                    log.debug("STT-Parameter %s nicht aktualisierbar", attr,
                              exc_info=True)

    def _install_cloud_stt_preload_guard(self) -> None:
        """Verhindert lokales Whisper-Vorladen fuer die Wake-Pruefung bei Cloud-STT.

        ``VoiceController`` startet im Hotword-Standby einen Thread, der
        ``_warm_verify_model`` aufruft und damit das lokale Whisper-Modell
        laedt - auch wenn die Spracherkennung ueber Gemini laeuft. Das kostet
        RAM/CPU/VRAM, obwohl Whisper dann nur fuer Barge-In und als
        Offline-Fallback gebraucht wird. Die Pruefung bleibt dynamisch, damit
        ein Moduswechsel lokal <-> API weiterhin funktioniert.
        """
        voice = getattr(self, "voice", None)
        warm = getattr(voice, "_warm_verify_model", None)
        if not callable(warm) or getattr(warm, "_jarvis_cloud_guard", False):
            return
        original = warm

        def _guarded() -> None:
            try:
                if self._cloud_stt_active():
                    log.info(
                        "Whisper-Vorladen uebersprungen (Cloud-STT aktiv, "
                        "lokales Modell nur bei Bedarf)."
                    )
                    return
            except Exception:
                log.debug("Cloud-STT-Pruefung fehlgeschlagen", exc_info=True)
            original()

        _guarded._jarvis_cloud_guard = True  # type: ignore[attr-defined]
        try:
            voice._warm_verify_model = _guarded
        except Exception:
            log.debug("Cloud-STT-Preload-Schutz nicht setzbar", exc_info=True)

    def _make_client(self) -> LMStudioClient:
        """LLM-Client fuer die gewaehlte Betriebsart bauen.

        Cloud/API: api_base_url + Key wie eingestellt.
        Lokal: 127.0.0.1 mit dem llama.cpp-Server; der Client startet den
        Server vor der ersten Anfrage selbst und Jarvis beendet ihn nach
        der Ruhezeit wieder (Strom sparen).
        """
        local = bool(getattr(self.settings, "is_local_mode", False))
        server = get_local_server(self.settings) if local else None
        # effective_model: bei Gemini ohne eingetragenen Namen ein Modell,
        # das dort auch existiert (statt eines 404 auf "local-model").
        model = (self.settings.effective_model
                 if not local else self.settings.model_name)
        vision = getattr(self.settings, "vision_model", "")
        if server is not None:
            # Das lokale Modell meldet sich unter seinem Dateinamen; das
            # Vision-Modell bringt seinen Projektor selbst mit.
            model = server.model_id() or model
            vision = ""
        return LMStudioClient(
            self.settings.base_url,
            model,
            temperature=self.settings.temperature,
            max_tokens=self.settings.max_tokens,
            timeout=self.settings.request_timeout,
            api_key="" if local else self.settings.api_key,
            model_fallbacks="" if local else getattr(self.settings, "model_fallbacks", ""),
            vision_model=vision,
            reasoning_effort="" if local else getattr(self.settings, "reasoning_effort", ""),
            ensure_server=server.ensure_ready if server is not None else None,
            keepalive=server.touch if server is not None else None,
        )

    def _apply_new_client(self) -> None:
        """Client nach einem Modus-/Einstellungswechsel aktivieren."""
        self.client = self._make_client()
        self.agent.client = self.client
        # Abbruch-Flag neu verknuepfen ("stopp" muss weiter wirken).
        setter = getattr(self.client, "set_cancel_event", None)
        if callable(setter) and getattr(self.agent, "_cancel", None) is not None:
            setter(self.agent._cancel)

    def _set_llm_mode(self, mode: str, announce: bool = True) -> None:
        """Zwischen Cloud (API) und lokalem Modell umschalten."""
        mode = (mode or "").strip().lower()
        if mode not in ("api", "local"):
            return
        if mode == self.settings.llm_mode:
            return
        self.settings.llm_mode = mode
        self.settings.save()
        self._apply_stt_cloud_config()
        self._apply_new_client()
        self._sync_mode_actions()
        if mode == "local":
            server = get_local_server(self.settings)
            name = server.model_id() or "?"
            if announce:
                self.chat.add_system_message(
                    f"Lokales Modell aktiv: {name}. Der Server startet beim "
                    "ersten Satz und schaltet sich nach der Ruhezeit ab.")
            # bewusster Wechsel -> im Hintergrund vorladen, damit die erste
            # Frage nicht auf das Laden wartet.
            self._prewarm_local("Moduswechsel")
        else:
            # Cloud-Modus: lokalen Server sofort beenden (kein Stromverbrauch).
            stop_local_server()
            # Ein spaeterer Rueckwechsel soll wieder vorladen duerfen.
            self._prewarm_ts = 0.0
            if announce:
                self.chat.add_system_message(
                    "Cloud-Modus aktiv (API). Der lokale Server ist beendet.")
        try:
            self.run_connection_check()
        except Exception:
            log.debug("Verbindungsanzeige nach Moduswechsel fehlgeschlagen",
                      exc_info=True)

    def _toggle_llm_mode(self) -> None:
        """Ein Klick im Schnellmenue: Cloud <-> Lokal."""
        self._set_llm_mode(
            "api" if bool(getattr(self.settings, "is_local_mode", False))
            else "local")

    def _update_mode_button(self) -> None:
        button = getattr(self, "mode_btn", None)
        if button is None:
            return
        local = bool(getattr(self.settings, "is_local_mode", False))
        button.setText("LOKAL" if local else "API")
        server = get_local_server(self.settings) if local else None
        detail = f"\nModell: {server.model_id()}" if server is not None else ""
        button.setToolTip(
            "Betriebsart: "
            + ("Lokal (dieser PC) - Klick fuer Cloud/API" if local
               else "Cloud/API - Klick fuer lokales Modell")
            + detail)

    def _sync_mode_actions(self) -> None:
        for action in getattr(self, "_mode_actions", []):
            try:
                action.setChecked(action.data() == self.settings.llm_mode)
            except Exception:
                pass
        self._update_mode_button()

    # ------------------------------------------------------------------
    def _setup_tray(self) -> None:
        """System-Tray-Icon: Jarvis minimiert ins Tray statt in die Taskleiste."""
        if getattr(self, "_headless", False):
            # Tauri zeichnet das sichtbare Tray. Ein zweites Qt-Tray waere
            # unsichtbar und seine Aktionen nicht erreichbar.
            return
        try:
            icon_path = os.path.join(project_root(), "jarvis.ico")
            if os.path.isfile(icon_path):
                self.tray_icon = QIcon(icon_path)
            else:
                self.tray_icon = QIcon()
            if self.tray_icon.isNull():
                self.tray_icon = self.windowIcon()
            if self.tray_icon.isNull():
                self.tray_icon = self.style().standardIcon(QStyle.SP_ComputerIcon)
            self.tray = QSystemTrayIcon(self.tray_icon, self)
            self.tray.setToolTip("Jarvis \u2013 Lokaler KI-Assistent")
            menu = QMenu()
            act_show = QAction(icons.icon("open", 16), "Jarvis \u00f6ffnen", self)
            act_show.triggered.connect(self._restore_from_tray)
            act_hud = QAction("Mini-Widget", self)
            act_hud.triggered.connect(self._toggle_quick_hud)
            # Sprachsteuerung auch ohne offenes Fenster bedienbar.
            self._tray_voice_action = QAction("Sprachsteuerung", self)
            self._tray_voice_action.setCheckable(True)
            self._tray_voice_action.setChecked(self._voice_wanted)
            self._tray_voice_action.triggered.connect(
                lambda checked=False: self.voice_toggle.setChecked(bool(checked)))
            act_quit = QAction(icons.icon("close", 16), "Beenden", self)
            act_quit.triggered.connect(self._quit_app)
            menu.addAction(act_show)
            menu.addAction(act_hud)
            menu.addAction(self._tray_voice_action)
            # Schnell umschalten: Cloud (API) <-> lokales Modell.
            menu_model = menu.addMenu("Modell")
            self._mode_group = QActionGroup(self)
            self._mode_group.setExclusive(True)
            self._mode_actions = []
            for value, label in (("api", "Cloud (API)"),
                                 ("local", "Lokal (dieser PC)")):
                act = QAction(label, self)
                act.setCheckable(True)
                act.setData(value)
                act.setChecked(getattr(self.settings, "llm_mode", "api") == value)
                act.triggered.connect(
                    lambda _checked=False, v=value: self._set_llm_mode(v))
                self._mode_group.addAction(act)
                menu_model.addAction(act)
                self._mode_actions.append(act)
            menu_opacity = menu.addMenu("Transparenz")
            self._opacity_group = QActionGroup(self)
            self._opacity_group.setExclusive(True)
            self._opacity_actions = []
            current_opacity = int(getattr(self.settings, "window_opacity", 100))
            for pct in (100, 90, 80, 70, 60, 50, 40):
                label = "100 % (aus)" if pct == 100 else f"{pct} %"
                act = QAction(label, self)
                act.setCheckable(True)
                act.setChecked(pct == current_opacity)
                act.triggered.connect(
                    lambda _checked=False, p=pct: self._apply_window_opacity(p))
                self._opacity_group.addAction(act)
                menu_opacity.addAction(act)
                self._opacity_actions.append((pct, act))
            menu.addSeparator()
            menu.addAction(act_quit)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(self._on_tray_activated)
            self.tray.show()
            # Status-Punkt statt starrem Icon: reagiert auf Hoeren/Denken/Sprechen.
            from jarvis.gui.tray_status import TrayIndicator
            self.tray_indicator = TrayIndicator(self.tray, self)
        except Exception as exc:
            log.warning("Tray-Icon konnte nicht erstellt werden: %s", exc)

    def _apply_window_opacity(self, percent: int, save: bool = True) -> None:
        """Fenster-Deckkraft setzen (25..100 %) und im Tray abhaken."""
        value = max(25, min(int(percent), 100))
        self.setWindowOpacity(value / 100.0)
        self.settings.window_opacity = value
        if save:
            self.settings.save()
        for pct, action in getattr(self, "_opacity_actions", []):
            action.setChecked(pct == value)

    def _on_tray_activated(self, reason) -> None:
        if reason != QSystemTrayIcon.Trigger:
            return
        # Im Widget-Modus oeffnet der Klick das kleine HUD (Status +
        # Spracheingabe), nicht das ganze Fenster.
        if getattr(self.settings, "widget_mode", True):
            self._toggle_quick_hud()
        else:
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _should_minimize_to_tray(self) -> bool:
        """X nur ins Tray, wenn Widget-Modus aktiv und ein Tray da ist.

        Ausnahme (widget_mode = false): Das X beendet Jarvis wirklich. Ohne
        Tray gibt es nichts zu minimieren - dann wird ebenfalls beendet.
        """
        tray = getattr(self, "tray", None)
        tray_icon = getattr(self, "tray_icon", None)
        return bool(
            getattr(self.settings, "widget_mode", True)
            and tray is not None
            and QSystemTrayIcon.isSystemTrayAvailable()
            and tray_icon is not None
            and not tray_icon.isNull()
        )

    # ------------------------------------------------------------------
    # Mini-Widget (Taskleiste)
    def _ensure_quick_hud(self):
        """Erzeugt das Mini-HUD beim ersten Bedarf."""
        hud = getattr(self, "_quick_hud", None)
        if hud is not None:
            return hud
        from jarvis.gui.quick_hud import QuickHud
        hud = QuickHud()
        hud.listen_toggled.connect(self._on_hud_listen)
        hud.text_submitted.connect(self.submit_user_text)
        hud.open_main_requested.connect(self._open_main_from_hud)
        self._quick_hud = hud
        return hud

    def _toggle_quick_hud(self) -> None:
        try:
            hud = self._ensure_quick_hud()
        except Exception as exc:
            log.warning("Mini-Widget konnte nicht erzeugt werden: %s", exc)
            self._restore_from_tray()
            return
        if hud.isVisible():
            hud.hide()
            return
        # Vom Nutzer geoeffnet: bleibt offen, bis er es schliesst.
        self._hud_auto = False
        timer = getattr(self, "_hud_autohide_timer", None)
        if timer is not None:
            timer.stop()
        self._position_quick_hud(hud, anchor="cursor")
        hud.set_status(self._base_status)
        hud.set_listening(self._voice_active())
        hud.show()
        hud.raise_()
        hud.activateWindow()

    _HUD_AUTOHIDE_MS = 9000

    def _popup_quick_hud(self, status: str | None = None) -> None:
        """Zeigt das Widget automatisch (Wake Word), unten an der Taskleiste."""
        if getattr(self, "_headless", False):
            return
        try:
            hud = self._ensure_quick_hud()
        except Exception as exc:
            log.warning("Mini-Widget konnte nicht erzeugt werden: %s", exc)
            return
        self._hud_auto = True
        self._position_quick_hud(hud, anchor="tray")
        if status:
            hud.set_status(status)
        hud.set_listening(self._voice_active())
        if not hud.isVisible():
            self._fade_in(hud)
        hud.show()
        hud.raise_()
        self._restart_hud_autohide()

    def _fade_in(self, hud) -> None:
        """Kurzes Einblenden, damit das Widget nicht hart erscheint."""
        try:
            from PySide6.QtCore import QEasingCurve, QPropertyAnimation

            hud.setWindowOpacity(0.0)
            anim = QPropertyAnimation(hud, b"windowOpacity", self)
            anim.setDuration(160)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.OutCubic)
            anim.finished.connect(lambda: hud.setWindowOpacity(1.0))
            anim.start(QPropertyAnimation.DeleteWhenStopped)
        except Exception:
            try:
                hud.setWindowOpacity(1.0)
            except Exception:
                pass

    def _restart_hud_autohide(self) -> None:
        """Haelt das automatisch geoeffnete Widget 9 s nach der letzten
        Statusaenderung sichtbar und blendet es dann weg."""
        if not getattr(self, "_hud_auto", False):
            return
        timer = getattr(self, "_hud_autohide_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._hide_auto_hud)
            self._hud_autohide_timer = timer
        timer.start(self._HUD_AUTOHIDE_MS)

    def _hide_auto_hud(self) -> None:
        hud = getattr(self, "_quick_hud", None)
        if hud is not None and getattr(self, "_hud_auto", False):
            hud.hide()

    def _position_quick_hud(self, hud, anchor: str = "cursor") -> None:
        """Setzt das HUD: an den Mauszeiger oder unten an die Taskleiste."""
        try:
            screen = self.screen() or QGuiApplication.primaryScreen()
            area = screen.availableGeometry()
        except Exception:
            return
        if anchor == "tray":
            # Direkt ueber dem Infobereich (verfuegbarer Bereich endet an der
            # Taskleiste) - dort, wo der Punkt auch sitzt.
            x = area.right() - hud.width() - 18
            y = area.bottom() - hud.height() - 14
        else:
            cursor = QCursor.pos()
            x = cursor.x() - hud.width() // 2
            y = cursor.y() - hud.height() - 14
        x = max(area.left() + 8, min(x, area.right() - hud.width() - 8))
        y = max(area.top() + 8, min(y, area.bottom() - hud.height() - 8))
        hud.move(x, y)

    def _open_main_from_hud(self) -> None:
        hud = getattr(self, "_quick_hud", None)
        if hud is not None:
            hud.hide()
        self._hud_auto = False
        self._restore_from_tray()

    def _on_level(self, level: float) -> None:
        """Mikrofonpegel an den Tray-Punkt weiterreichen (waechst beim Sprechen)."""
        indicator = getattr(self, "tray_indicator", None)
        if indicator is not None:
            indicator.set_level(level)

    def _on_hud_listen(self) -> None:
        """Sprechen-Knopf im Mini-Widget: eine Einzelaufnahme anfordern."""
        try:
            # request_once beendet eine laufende Einzelaufnahme beim zweiten
            # Klick selbst und laesst den Dauerbetrieb unangetastet.
            self.voice.request_once()
        except Exception as exc:
            log.warning("Sprachaufnahme aus dem Widget fehlgeschlagen: %s", exc)

    def _deregister_live_hooks(self) -> None:
        """Globale Live-Hooks abräumen.

        Die Hooks leben in einem modul-globalen Dict und würden nach dem
        Fenster-Ende auf ein zerstörtes QMainWindow zeigen.
        """
        try:
            from jarvis.tools import settings_tools
            settings_tools.unregister_live_hooks(
                getattr(self, "_live_hook_keys", ()))
        except Exception:
            pass

    def _quit_app(self) -> None:
        log.info("Jarvis wird ueber Tray beendet")
        # Shutdown-Markierung (JOB 11.14, F-02): verhindert, dass nach diesem
        # Punkt noch laufende Fastpath-Worker neue Fastpath-Timer starten.
        self._closing = True
        self._shutdown_dynamic_bar()
        try:
            manager = getattr(self, "toast_manager", None)
            if manager is not None:
                manager.close_all()
                manager.deleteLater()
        except Exception:
            pass
        hud = getattr(self, "_quick_hud", None)
        if hud is not None:
            try:
                hud.hide()
            except Exception:
                pass
        try:
            self.voice.stop_listening()
            self.voice.wait(2500)
        except Exception:
            pass
        try:
            satellite = getattr(self, "satellite", None)
            if satellite is not None:
                satellite.shutdown()
        except Exception:
            pass
        self._deregister_live_hooks()
        try:
            self.tts.shutdown()
        except Exception:
            pass
        try:
            self._set_hud_enabled(False)
        except Exception:
            pass
        try:
            from jarvis.tools.threed_viewer import close_viewer
            close_viewer()
        except Exception:
            pass
        try:
            from jarvis.tools.system_guardian import stop_guardian
            stop_guardian()
        except Exception:
            pass
        try:
            from jarvis.tools.focus_mode import get_focus_overheat_signal
            get_focus_overheat_signal().disconnect()
        except Exception:
            pass
        try:
            stop_local_server()
        except Exception:
            pass
        os._exit(0)

    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        """Baut die Plasmakern-Oberflaeche auf.

        Alle sichtbaren Teile kommen aus ``jarvis.gui.plasma``. Das
        MainWindow haelt nur noch Verweise darauf, damit die gesamte
        Anbindung (Signale, Status, Sprache, Verlauf) unveraendert bleibt.
        """
        from jarvis.gui.plasma import JarvisStage

        self.setWindowTitle("Jarvis - Lokaler KI-Assistent")

        stage = JarvisStage(self)
        self.stage = stage
        self.setCentralWidget(stage)

        # ---- Kern: API-kompatibel zum bisherigen Orb -------------------
        self.orb = stage.core
        self.orb.set_idle_animation(getattr(self.settings, "idle_animation", True))

        # ---- Alias-Verweise auf die Buehne -----------------------------
        self.chat = stage.chat
        self.input_field = stage.input_field
        self.send_button = stage.send_button
        self.mic_button = stage.mic_button
        self.input_shell = stage.input_shell
        self.chat_toggle = stage.chat_toggle
        self.data_toggle = stage.data_toggle
        self.voice_toggle = stage.voice_toggle
        self.tts_toggle = stage.tts_toggle
        self.zen_btn = stage.zen_btn
        self.thought_toggle = stage.thought_toggle
        self.thought_label = stage.thought_label
        self.thought_bar = stage.thought_bar
        self.thought_panel = stage.thought_panel
        self.hero_status = stage.hero_status
        self.zen_hint = stage.zen_hint
        self.conn_dot = stage.conn_dot
        self.conn_text = stage.conn_text
        self.chip_lm = stage.chip_lm
        self.chip_model = stage.chip_model
        self.content_widget = stage.drawer

        # Initialzustaende, die frueher im Aufbau steckten.
        self.tts_toggle.setChecked(bool(self.settings.tts_enabled))
        self.tts_toggle.setToolTip(
            "Vorlesen: An" if self.settings.tts_enabled else "Vorlesen: Aus")
        self.thought_toggle.setChecked(
            bool(getattr(self.settings, "show_reasoning", False)))
        self.thought_panel.setVisible(self.thought_toggle.isChecked())
        self.input_field.installEventFilter(self)

        # ---- Schnellmenue: Aktionen, die nur das Fenster kennt ---------
        stage.settings_requested.connect(self.open_settings)

        tts_stop = QPushButton()
        icons.apply(tts_stop, "stop", 18)
        tts_stop.setToolTip("Jarvis sofort unterbrechen (Sprechen + Verarbeitung)")
        tts_stop.clicked.connect(lambda: self._handle_stop_command("stopp"))

        clear_btn = QPushButton()
        icons.apply(clear_btn, "trash", 18)
        clear_btn.setToolTip("Verlauf loeschen")
        clear_btn.clicked.connect(self._clear_conversation)

        # Betriebsart direkt umschalten: Cloud (API) <-> Lokal (dieser PC).
        self.mode_btn = QPushButton()
        self.mode_btn.setCursor(Qt.PointingHandCursor)
        _mode_font = self.mode_btn.font()
        _mode_font.setPointSize(7)
        _mode_font.setBold(True)
        self.mode_btn.setFont(_mode_font)
        self.mode_btn.clicked.connect(self._toggle_llm_mode)
        stage.add_menu_button(self.mode_btn)
        self._update_mode_button()

        stage.add_menu_button(tts_stop)
        stage.add_menu_button(clear_btn)

        # ---- Presets: beim ersten Start Beispiele anlegen --------------
        try:
            from jarvis.tools import presets as _presets
            threading.Thread(target=_presets.ensure_seed, daemon=True).start()
        except Exception:
            pass

        self._position_zen_hint()


    # ------------------------------------------------------------------
    def _position_zen_hint(self) -> None:
        """Hinweis unten mittig platzieren - die Buehne kennt die Geometrie."""
        stage = getattr(self, "stage", None)
        if stage is not None:
            stage.position_zen_hint()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_zen_hint()

    # ------------------------------------------------------------------
    def _on_chat_system(self, text: str, error: bool = False) -> None:
        """Slot fuer ``chat_system``.

        Muss eine gebundene QObject-Methode sein, damit PySide6 die Verbindung
        automatisch in den GUI-Thread marshalled. Faellt das Fenster bereits
        aus, gibt es nichts mehr zu tun - das tritt beim Beenden auf, wenn noch
        ein Fastpath-Worker laeuft.
        """
        try:
            self.chat.add_system_message(text, error=error)
        except RuntimeError:
            # C++-Objekt schon zerstoert (Shutdown) - harmlos ignorieren.
            pass

    # ------------------------------------------------------------------
    def _connect_signals(self) -> None:
        # Chat-Ausgaben aus Hintergrund-Threads (Fastpath/Presets) -> GUI-Thread.
        # WICHTIG: als echte QObject-Methode verbinden, NICHT als Lambda.
        # Ein Lambda hat keinen Kontext-Objekt; Qt wertet solche Verbindungen
        # als DirectConnection aus - der Slot laeuft dann im Worker-Thread und
        # ruft QWidget-Methoden von dort auf (sporadische Abstuerze).
        self.chat_system.connect(self._on_chat_system)
        self.chat_jarvis.connect(self.chat.add_jarvis_message)
        self.fastpath_done.connect(self._on_fastpath_done)
        self._fp_watch_request.connect(self._start_fp_watch)

        self.send_button.clicked.connect(self._send_from_input)
        self.input_field.returnPressed.connect(self._send_from_input)
        # Erstes Tippen: lokales Modell (falls aktiv) im Hintergrund laden.
        self.input_field.textEdited.connect(self._on_typing_prewarm)
        self.mic_button.toggled.connect(self._on_mic_toggled)
        self.voice_toggle.toggled.connect(self._on_voice_toggle)
        self.tts_toggle.toggled.connect(self._on_tts_toggled)

        self.agent.thinking_changed.connect(self._on_thinking_changed)
        self.agent.thought_ready.connect(self._on_thought_ready)
        self.agent.reply_stream.connect(self._on_reply_stream)
        self.agent.reply_stream_reset.connect(self._on_reply_stream_reset)
        self.agent.reply_ready.connect(self._on_reply_ready)
        self.thought_toggle.toggled.connect(self._on_thought_toggled)
        self.agent.tool_started.connect(lambda name, args: None)
        self.agent.tool_finished.connect(self._on_tool_finished)
        self.agent.confirmation_needed.connect(self._on_confirmation_needed)
        try:
            self.agent.question_needed.connect(self._on_question_needed)
        except Exception:
            log.debug("Rueckfrage-Signal nicht verbunden")
        self.agent.error_occurred.connect(self._on_agent_error)
        self.agent.status_message.connect(self._set_status)

        # Audio-Cues: Erfolg-Chime bei Aktionen, Buzz bei Fehlern.
        self.cues = CuePlayer()
        self.agent.tool_finished.connect(self._on_tool_cue)
        self.agent.error_occurred.connect(lambda _msg: self.cues.error())

        self.voice.state_changed.connect(self._on_voice_state)
        self.voice.transcript_ready.connect(self._on_transcript)
        self.voice.info_message.connect(self._on_voice_info)
        self.voice.error_occurred.connect(self._on_voice_error)
        self.voice.level_updated.connect(self.orb.set_level)
        self.voice.level_updated.connect(self._on_level)
        self.voice.wake_detected.connect(lambda: self.cues.ack())
        self.voice.listening_stopped.connect(self._reset_listen_buttons)
        self.voice.wake_detected.connect(self._on_wake_detected)
        self.voice.interrupt_triggered.connect(self._on_barge_in)

        self.tts.speaking_changed.connect(self._on_speaking_changed)
        self.tts.error_occurred.connect(self._on_tts_error)
        self.tts.info_message.connect(self._on_voice_info)

        # ---- Erweiterte Module: Sci-Fi HUD + System-Guardian ----
        self._init_extras()

    # ------------------------------------------------------------------
    def _init_extras(self) -> None:
        """Startet HUD-Overlay und proaktiven Guardian; verdrahtet Warnungen mit TTS."""
        # Das alte Sci-Fi-HUD war ein zweites, frei schwebendes Fenster mit
        # blauen Rahmen. Der Plasmakern uebernimmt diese Rolle vollstaendig,
        # deshalb bleibt das Overlay aus (die Einstellung bleibt erhalten).
        self._set_hud_enabled(False)
        self._init_screen_edge()
        self._init_toasts()
        self._init_dynamic_bar()

        self._start_guardian_watch()

    def _init_screen_edge(self) -> None:
        """Lichtrand am oberen Rand des Hauptbildschirms (reagiert auf TTS)."""
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            # Offscreen-Tests: transparente Top-Level-Fenster lassen Qt beim
            # Prozessende abstuerzen (siehe tests/test_quick_hud.py).
            return
        try:
            from jarvis.gui.screen_edge import ScreenEdgeOverlay

            self.screen_edge = ScreenEdgeOverlay()
            self.tts.level_updated.connect(self.screen_edge.set_level)

            app = QGuiApplication.instance()
            if app is not None:
                app.primaryScreenChanged.connect(self._on_primary_screen_changed)
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                screen.geometryChanged.connect(self._on_screen_geometry_changed)
        except Exception:
            log.warning("Bildschirmrand-Overlay konnte nicht gestartet werden",
                        exc_info=True)

    def _on_primary_screen_changed(self, _screen=None) -> None:
        edge = getattr(self, "screen_edge", None)
        if edge is not None:
            edge.follow_primary_screen()
        bar = getattr(self, "dynamic_bar", None)
        if bar is not None:
            try:
                bar.follow_primary_screen()
            except Exception:
                pass

    def _on_screen_geometry_changed(self, _rect=None) -> None:
        self._on_primary_screen_changed()

    def _init_toasts(self) -> None:
        """Einheitlicher Toast-Mechanismus (Job 6.1 / AP 6.1) starten.

        Der ToastManager lebt im GUI-Thread; externe Aufrufe (Agent/Worker,
        Guardian) laufen ausschliesslich ueber das toastRequested-Signal.
        """
        try:
            from jarvis.gui.toast import ToastManager
            from jarvis.tools import system_tools

            manager = ToastManager()
            manager.toastRequested.connect(self._on_toast_requested)
            self.toast_manager = manager
            system_tools.set_toast_notifier(manager.show)
        except Exception as exc:
            log.warning("Toast-Manager konnte nicht gestartet werden: %s", exc)
            self.toast_manager = None

    def _on_toast_requested(self, title: str, text: str) -> None:
        """Toast-Einblendung: Signal liefert die Inhalte - läuft im GUI-Thread."""
        manager = getattr(self, "toast_manager", None)
        if manager is None:
            return
        try:
            manager.show(title, text)
        except Exception as exc:
            log.warning("Toast konnte nicht angezeigt werden: %s", exc)

    # ------------------------------------------------------------------
    # Dynamic Bar (animierte Statuskapsel am oberen Bildschirmrand)
    # ------------------------------------------------------------------
    def _init_dynamic_bar(self) -> None:
        """Startet die Bar und verbindet sie ausschliesslich mit echten Signalen.

        Die Bar veraendert keine Jarvis-Funktion: sie liest Agenten-, Sprach-,
        TTS- und Medien-Signale. Auf der offscreen-Testplattform wird kein
        Fenster erzeugt (transparente Top-Level-Fenster stuerzen dort beim
        Prozessende ab); der Controller bleibt fuer die Signaltests bestehen.
        """
        self.dynamic_bar = None
        self.dynamic_bar_controller = None
        if not bool(getattr(self.settings, "dynamic_bar_enabled", True)):
            return
        try:
            from jarvis.gui.dynamic_bar import DynamicBar, DynamicBarController

            bar = None
            if os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
                bar = DynamicBar(
                    hide_when_idle=bool(getattr(
                        self.settings, "dynamic_bar_hide_when_idle", True)),
                    idle_timeout_seconds=float(getattr(
                        self.settings, "dynamic_bar_idle_timeout_seconds", 10)))
            controller = DynamicBarController(
                bar=bar, settings=self.settings, parent=self)
            self.dynamic_bar = bar
            self.dynamic_bar_controller = controller

            self.agent.thinking_changed.connect(controller.set_processing)
            self.agent.tool_started.connect(controller.on_tool_started)
            self.agent.tool_finished.connect(controller.on_tool_finished)
            self.agent.error_occurred.connect(controller.on_agent_error)

            self.voice.state_changed.connect(controller.on_voice_state)
            self.voice.transcript_ready.connect(controller.on_user_transcript)
            self.voice.level_updated.connect(controller.push_input_level)
            self.tts.speaking_changed.connect(controller.set_speaking)
            self.tts.level_updated.connect(controller.push_output_level)

            player = getattr(self, "sound_player", None)
            if player is not None:
                player.track_changed.connect(controller.on_track_changed)
                player.playback_state_changed.connect(
                    controller.on_playback_state)
                player.position_changed.connect(
                    controller.on_position_changed)

            if bar is not None:
                bar.show_idle()
        except Exception:
            log.warning("Dynamic Bar konnte nicht gestartet werden",
                        exc_info=True)

    def _shutdown_dynamic_bar(self) -> None:
        """Bar schliessen und den Controller stilllegen."""
        controller = getattr(self, "dynamic_bar_controller", None)
        if controller is not None:
            try:
                controller.shutdown()
            except Exception:
                pass
            controller.deleteLater()
        self.dynamic_bar_controller = None
        self.dynamic_bar = None

    def _apply_dynamic_bar_settings(self) -> None:
        """Ein/Aus bzw. Ruhezustand nach dem Speichern der Einstellungen."""
        self._shutdown_dynamic_bar()
        if bool(getattr(self.settings, "dynamic_bar_enabled", True)):
            self._init_dynamic_bar()

    def _start_guardian_watch(self) -> None:
        """Startet Guardian (VPN/Akku/Internet) und den Ressourcen-Waechter.

        Wird auch nach dem Speichern der Einstellungen aufgerufen, damit
        geaenderte Grenzen ohne Neustart greifen. Die Verbindungen zum
        Bridge-Objekt entstehen nur einmal - sonst wuerde jede Warnung
        mehrfach vorgelesen.
        """
        try:
            from jarvis.tools.system_guardian import (
                ResourceWatch,
                start_guardian,
                get_guardian,
            )

            watch = None
            if getattr(self.settings, "resource_watch_enabled", True):
                watch = ResourceWatch(
                    ram_percent=int(getattr(self.settings, "ram_warn_percent", 90)),
                    gpu_temp=int(getattr(self.settings, "gpu_warn_temp", 83)),
                )
            start_guardian(
                resource_watch=watch,
                resource_interval=int(getattr(self.settings, "resource_watch_interval", 60)),
            )
            if not getattr(self, "_guardian_wired", False):
                from jarvis.tools.focus_mode import get_focus_overheat_signal

                g = get_guardian()
                if g is not None:
                    g.vpn_dropped.connect(lambda m: self.tts.speak(m))
                    g.battery_low.connect(lambda p: self.tts.speak(f"Akku nur noch {p} Prozent."))
                    g.resource_warning.connect(self._on_resource_warning)
                get_focus_overheat_signal().connect(lambda m: self.tts.speak(m))
                self._guardian_wired = True
        except Exception as exc:
            log.warning("Guardian/Focus-Wache konnte nicht gestartet werden: %s", exc)

    def _on_resource_warning(self, message: str) -> None:
        """RAM-/Temperatur-Warnung: Chatzeile, Tray-Hinweis, Toast und Ansage."""
        log.info("Ressourcen-Hinweis: %s", message)
        bar = getattr(self, "dynamic_bar_controller", None)
        if bar is not None:
            try:
                bar.notify("Warnung", message)
            except Exception:
                pass
        manager = getattr(self, "toast_manager", None)
        if manager is not None:
            try:
                manager.show("Warnung", message)
            except Exception:
                pass
        try:
            self.chat.add_system_message(message, error=True)
        except Exception:
            pass
        tray = getattr(self, "tray", None)
        if tray is not None:
            try:
                tray.showMessage("Jarvis", message)
            except Exception:
                pass
        try:
            if getattr(self.settings, "tts_enabled", True):
                self.tts.speak(message)
        except Exception:
            pass

    def _set_hud_enabled(self, enabled: bool) -> None:
        """Erzeugt oder entfernt das HUD-Overlay live anhand der Einstellung."""
        try:
            if enabled:
                if getattr(self, "hud", None) is None:
                    from jarvis.gui.jarvis_hud import JarvisHUD
                    self.hud = JarvisHUD()
                    self.hud.show()
            else:
                hud = getattr(self, "hud", None)
                if hud is not None:
                    try:
                        hud.close()
                    except Exception:
                        pass
                    self.hud = None
        except Exception as exc:
            self.hud = None
            log.warning("HUD konnte nicht umgeschaltet werden: %s", exc)
    def _run_warmups(self) -> None:
        """Laedt die Modelle nacheinander statt gleichzeitig.

        Vorher starteten Piper und Whisper zwei Daemon-Threads direkt hinter
        dem Konstruktor. Beide lesen grosse Dateien von der Platte und
        allozieren GPU-Speicher - der Start wirkte dadurch zaeh und die
        Oberflaeche ruckelte. Jetzt erst Whisper (wird fuer den ersten
        Sprachbefehl gebraucht), danach Piper.
        """
        self._warmup_stt()
        self._warmup_tts()

    def _ensure_kokoro(self):
        """KokoroTTS erst bei Bedarf erzeugen (spart Import/Startzeit)."""
        if self.kokoro is None:
            from jarvis.tts.kokoro_tts import KokoroTTS

            self.kokoro = KokoroTTS(
                kokoro_dir(),
                voice_name=self.settings.kokoro_voice,
                allow_downloads=self.settings.allow_downloads,
            )
            self.tts.set_kokoro(self.kokoro)
        self.kokoro.allow_downloads = bool(self.settings.allow_downloads)
        return self.kokoro

    def _warmup_tts(self) -> None:
        """Laedt die aktive Stimme im Hintergrund, damit der erste TTS nach dem
        Start nicht blockt (sonst ~1-3 s Latenz beim 'neuronalen Stimm'-Start)."""
        try:
            if self.settings.tts_engine == "kokoro":
                self._ensure_kokoro().ensure_loaded()
            elif self.piper is not None:
                self.piper.ensure_loaded()
        except Exception as exc:  # niemals den Start blockieren
            log.warning("TTS-Warmup fehlgeschlagen: %s", exc)

    def _schedule_stt_idle_unload(self) -> None:
        """Plant das Entladen des Whisper-Modells nach einer Leerlaufzeit.

        Spart RAM/VRAM, wenn laenger nicht gesprochen wird (insbesondere im
        Hotword-Standby, wo STT nicht benoetigt wird). Beim naechsten
        Sprachbefehl laedt ensure_loaded() das Modell automatisch nach.
        """
        if getattr(self, "_closing", False):
            return
        try:
            voice = getattr(self, "voice", None)
            if voice is not None and voice.is_listening():
                return
        except Exception:
            pass
        timer = getattr(self, "_stt_idle_timer", None)
        if timer is not None:
            timer.start(getattr(self, "_stt_idle_unload_ms", 300_000))

    def _cancel_stt_idle_unload(self) -> None:
        timer = getattr(self, "_stt_idle_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()

    def _unload_stt_if_idle(self) -> None:
        if getattr(self, "_closing", False):
            return
        try:
            voice = getattr(self, "voice", None)
            if voice is not None and voice.is_listening():
                return
        except Exception:
            pass
        try:
            transcriber = getattr(self, "transcriber", None)
            if transcriber is not None and transcriber.unload():
                log.info("Whisper im Leerlauf entladen (RAM gespart)")
        except Exception:
            log.debug("Whisper-Entladung fehlgeschlagen", exc_info=True)

    def _warmup_stt(self) -> None:
        """Laedt Whisper im Hintergrund vor, damit der erste Sprachbefehl
        nicht auf den Modell-Load warten muss (GPU: mehrere Sekunden).

        Im Hotword-Standby (Wake Word aktiv) wird Whisper erst nach der
        Erkennung gebraucht - das Vorladen wuerde den Speicher dauerhaft
        belegen. Dort wird das Modell bei Bedarf geladen und nach einer
        Leerlaufzeit wieder freigegeben. Bei aktiver Cloud-STT wird das
        lokale Modell gar nicht vorgeladen (nur Barge-In/Fallback nutzen es).
        """
        if self._cloud_stt_active():
            log.info(
                "STT-Warmup uebersprungen (Cloud-STT aktiv, lokales Whisper "
                "wird nur bei Bedarf geladen)"
            )
            return
        if getattr(self.settings, "wake_word_enabled", True):
            log.info(
                "STT-Warmup uebersprungen (Hotword-Modus, Modell wird bei Bedarf geladen)"
            )
            return
        try:
            self.transcriber.ensure_loaded()
            log.info("Whisper vorgeladen (%s/%s)",
                     self.transcriber.model_size, self.transcriber.device)
        except Exception as exc:  # niemals den Start blockieren
            log.warning("STT-Warmup fehlgeschlagen: %s", exc)

    def _toggle_chat(self) -> None:
        """Chat-Verlauf ein- oder ausklappen (Buehne animiert die Schublade)."""
        if self.stage.zen_active:
            return
        self.stage.set_chat_open(self.chat_toggle.isChecked())

    def _toggle_data(self) -> None:
        """Systemast der Mindmap auf- oder zuklappen."""
        if self.stage.zen_active:
            return
        self.stage.toggle_system_branch()

    def _toggle_zen(self) -> None:
        """Ruhemodus: nur der Kern, alles andere aus."""
        self._zen_active = bool(self.zen_btn.isChecked())
        self.stage.set_zen(self._zen_active)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        """Klick auf den Hintergrund beendet den Ruhemodus.

        Sonst waere die Ansicht eine Sackgasse: die Knopfleiste ist im
        Ruhemodus ausgeblendet.
        """
        if self.stage.zen_active:
            self.stage.set_zen(False)
        super().mousePressEvent(event)

    def _startup(self) -> None:
        self.chat.add_jarvis_message(
            "Jarvis ist bereit. Tippe eine Nachricht, klicke auf das Mikrofon "
            "oder starte die dauerhafte Sprachsteuerung und sag \u201eHey Jarvis\u201c.",
            log_to_history=False,
        )
        if not self.settings.effective_model:
            self.chat.add_system_message(
                "Tipp: W\u00e4hle unter \u2699 Einstellungen ein Modell aus."
            )
        # Cloud-URL gesetzt, aber kein Key: sehr haeufiger Zustand, weil
        # das Key-Feld im Dialog als Passwortfeld kaum auffaellt. Sonst
        # sieht man nur ein generisches 401/404 ohne Ursache.
        if ((self.settings.api_base_url or "").strip()
                and not (self.settings.api_key or "").strip()):
            self.chat.add_system_message(
                "Cloud-API-URL ist gesetzt, aber kein API-Key hinterlegt. "
                "Unter \u2699 Einstellungen eintragen \u2013 sonst kein Zugriff "
                "auf das Modell.", error=True)
        self.run_connection_check()
        if self.settings.auto_listen_on_start:
            # Wunsch VOR dem Schalter setzen: sonst gilt ein Stopper des
            # alten Threads als "Nutzer hat ausgeschaltet".
            self._voice_wanted = True
            self.voice_toggle.setChecked(True)

    # ------------------------------------------------------------------
    # Verbindung
    def run_connection_check(self) -> None:
        # Lokaler Betrieb: Der Server startet absichtlich erst bei der ersten
        # Frage (Strom sparen). Eine "offline"-Warnung waere hier falsch.
        if bool(getattr(self.settings, "is_local_mode", False)):
            server = get_local_server(self.settings)
            if not server.is_running():
                self._set_conn_state(
                    "online", "Lokal bereit \u00b7 startet bei der ersten Frage")
                self._set_chip_value(self.chip_lm, "bereit", C_OK)
                name = server.model_id() or "\u2013"
                self.chip_model.value_label.setText(name)
                self.stage.set_model_name(name)
                return
        if self._conn_worker is not None:
            return
        self._set_conn_state("pending", "Pr\u00fcfe Verbindung ...")
        self.chip_lm.value_label.setText("\u2026")
        self._conn_worker = _ConnCheckWorker(self.client)
        self._conn_worker.finished.connect(self._on_conn_result)
        threading.Thread(target=self._conn_worker.run, daemon=True).start()

    def _provider_name(self) -> str:
        if bool(getattr(self.settings, "is_local_mode", False)):
            return "Lokal"
        if (getattr(self.settings, "api_base_url", "") or "").strip():
            return "Cloud"
        if self.settings.server_port == 11434:
            return "Ollama"
        return "LM Studio"

    # Verbindungs-Farben aus dem Theme, damit Statusfarben nicht
    # hartkodiert bleiben.
    _CONN_COLORS = {
        "pending": C_WARN,
        "online": C_OK,
        "offline": C_ERR,
    }

    def _set_conn_state(self, state: str, text: str) -> None:
        """Setzt Verbindungspunkt + Text konsistent (pending/online/offline)."""
        self.stage.set_connection(state, text)

    def _set_chip_value(self, chip: QFrame, text: str, color: str) -> None:
        chip.value_label.setText(text)
        chip.value_label.setToolTip(text)
        chip.value_label.setStyleSheet(
            f"QLabel {{ color: {color}; font-size: 8.5pt; font-weight: 600;"
            " letter-spacing: 0.2px; background: transparent; } }"
        )

    def _on_conn_result(self, ok: bool, message: str, models: list) -> None:
        self._conn_worker = None
        prov = self._provider_name()
        if ok:
            self._conn_retry.stop()
            self._conn_retry_failed = False
            self._set_conn_state("online", f"{prov} verbunden \u00b7 {message}")
            self._set_chip_value(self.chip_lm, "verbunden", C_OK)
            shown_model = self.client.model or self.settings.model_name
            self.chip_model.value_label.setText(shown_model or "\u2013")
            self.stage.set_model_name(shown_model or "\u2013")
            if (models and not self.settings.model_name
                    and not (self.client.model or "").strip()
                    and not getattr(self.settings, "is_local_mode", False)):
                self.settings.model_name = models[0]
                self.settings.save()
                self.client.model = models[0]
                self.chip_model.value_label.setText(models[0])
                self.stage.set_model_name(models[0])
                self.chat.add_system_message(f"Modell '{models[0]}' wurde automatisch ausgew\u00e4hlt.")
        else:
            self._set_conn_state("offline", f"{prov} offline")
            self._set_chip_value(self.chip_lm, "offline", C_ERR)
            self.chip_model.value_label.setText("\u2013")
            # Nur beim ersten Fehlschlag eine Chat-Meldung - sonst spammt
            # die automatische Wiederholung alle 15 s den Verlauf voll.
            if not self._conn_retry_failed:
                self.chat.add_system_message(message or MSG_NOT_FOUND, error=True)
                self._conn_retry_failed = True
            if not self._conn_retry.isActive():
                self._conn_retry.start()

    # ------------------------------------------------------------------
    # Texteingabe / Antworten
    def _send_from_input(self) -> None:
        text = self.input_field.text().strip()
        if not text:
            return
        self.input_field.clear()
        self.submit_user_text(text)

    def submit_user_text(self, text: str) -> None:
        # Auch getipptes "stopp" muss abbrechen. Vorher ging jeder getippte
        # Stopp-Befehl als normale Frage ans Modell - dort blieb Jarvis dann
        # genau das, was man ihm gerade abhalten wollte.
        if self._is_stop_command(text) and (
                self.agent.is_busy or self._fastpath_busy
                or self.tts.is_speaking() or self._voice_active()):
            self.chat.add_user_message(text)
            self._handle_stop_command(text)
            return
        ask_open = False
        try:
            from jarvis.tools import ask as ask_tools
            ask_open = ask_tools.is_open()
        except Exception:
            pass
        if (self.agent.is_busy or self._fastpath_busy) and not ask_open:
            self.chat.add_system_message("Jarvis verarbeitet noch eine Anfrage \u2013 einen Moment.", error=False)
            return
        self.chat.add_user_message(text)
        if self._is_clip_open_followup(text):
            self._fastpath_busy = True
            self.send_button.setEnabled(False)
            self._run_instant_tool(("clip", {"action": "open"}), text)
            return
        # Passende Mindmap-Aeste oeffnen sich erst auf Intent - nicht bei
        # jeder Frage. Die Buehne prueft die Stichworte selbst.
        self.stage.reveal_for_text(text)
        self._begin_turn()
        self.agent.submit(text, source="gui", origin="gui")

    def _begin_turn(self) -> None:
        """Setzt den Zustand fuer EINE neue Antwort-Runde zurueck.

        Beide Wege (getippt und gesprochen) muessen das aufrufen. Fehlte der
        Reset, sprach Jarvis Saetze aus der vorigen Runde noch einmal vor -
        genau die gemeldete Doppel-Antwort.
        """
        self._stream_spoke = False
        self._stream_speak_buf = ""
        self._turn_spoken = ""
        self._answer_pending = True

    def _voice_active(self) -> bool:
        """Gerade Spracheingabe oder Ausgabe? Beim Stopp-Check mit used."""
        try:
            return bool(self.voice.is_listening() or self.voice.output_playing)
        except Exception:
            return False

    def _on_thought_ready(self, thought: str) -> None:
        """Zeigt den internen Denkprozess (CoT) im Panel - wird nie gesprochen."""
        thought = (thought or "").strip()
        if not thought:
            return
        # Verblassende Liste am linken Rand - die eigentliche Anzeige.
        try:
            self.stage.push_thought(thought)
        except Exception as exc:
            log.warning("Denkprozess-Liste fehlgeschlagen: %s", exc)
        try:
            self.thought_panel.setPlainText(thought)
            scrollbar = self.thought_panel.verticalScrollBar()
            if scrollbar is not None:
                scrollbar.setValue(scrollbar.maximum())
            # Automatisch sichtbar machen, sobald ein Denkprozess ankommt,
            # damit er nicht uebersehen wird.
            if not self.thought_panel.isVisible():
                self.thought_toggle.setChecked(True)
                self.thought_panel.setVisible(True)
        except Exception as exc:
            log.warning("Denkprozess-Anzeige fehlgeschlagen: %s", exc)

    def _on_thought_toggled(self, checked: bool) -> None:
        self.thought_panel.setVisible(checked)
        try:
            self.settings.show_reasoning = bool(checked)
            self.settings.save()
        except Exception as exc:
            log.warning("Denkprozess-Einstellung konnte nicht gespeichert werden: %s", exc)

    def _on_thinking_changed(self, busy: bool) -> None:
        self._orb_flags["thinking"] = bool(busy)
        self._update_orb_state()
        self.send_button.setEnabled(not busy)
        # Jede Anfrage beginnt mit einer leeren Denkprozess-Liste; nach der
        # Antwort blendet sie sich von selbst aus.
        try:
            if busy:
                self.stage.begin_thoughts()
            else:
                self.stage.end_thoughts()
        except Exception as exc:
            log.warning("Denkprozess-Liste konnte nicht umgeschaltet werden: %s", exc)
        if busy:
            # Kein Zwischen-Zuhoeren: Mikrofon stumm, solange das LLM denkt.
            if not self.tts.is_speaking():
                self.voice.suppress_input = True
            self._set_status("Denke nach ...")
        elif not self.tts.is_speaking():
            # Wichtig: Denkphase ohne anschliessende TTS darf die Sperre
            # NICHT auf ewig aktiv lassen (Bugfix: Mikrofon freigeben).
            self.voice.suppress_input = False

    def _update_orb_state(self) -> None:
        if self._orb_flags["speaking"]:
            state = "speaking"
        elif self._orb_flags["thinking"]:
            state = "thinking"
        elif self._orb_flags["listening"]:
            state = "listening"
        else:
            state = "idle"
        self.orb.set_state(state)
        self._apply_status_color(state)
        indicator = getattr(self, "tray_indicator", None)
        if indicator is not None:
            indicator.set_state(state)
        if getattr(self, "hud", None) is not None:
            self.hud.set_state(state)

    def _on_reply_ready(self, text: str) -> None:
        if not (text or "").strip():
            # Abgebrochene/unterbrochene Verarbeitung: nichts ausgeben.
            self._on_reply_stream_reset()
            QTimer.singleShot(0, self._signal_answer_done)
            return
        if self._stream_label is not None:
            # Es gab bereits eine Live-Blase -> nur noch finalen Text setzen.
            try:
                self.chat.finish_stream_bubble(self._stream_label, text)
            except Exception as exc:
                log.warning("Streaming-Abschluss fehlgeschlagen: %s", exc)
            self._stream_label = None
            self._stream_text = ""
            self._stream_speak_finish(text)
        else:
            self.chat.add_jarvis_message(text)
            self._maybe_speak(text)

    # ------------------------------------------------------------------
    # Token-Streaming (Antwort erscheint sofort, nicht erst komplett)
    # ------------------------------------------------------------------
    def _on_reply_stream(self, chunk: str) -> None:
        chunk = chunk or ""
        if not chunk:
            return
        try:
            if self._stream_label is None:
                self._stream_label = self.chat.begin_stream_bubble()
                self._stream_text = ""
            self._stream_text += chunk
            self.chat.update_stream_bubble(self._stream_label, self._stream_text)
        except Exception as exc:
            log.warning("Streaming-Anzeige fehlgeschlagen: %s", exc)
        self._stream_speak(chunk)

    def _on_reply_stream_reset(self) -> None:
        """Verwirft eine noch nicht fertige Live-Blase (Tool-Aufruf/Abbruch)."""
        try:
            if self._stream_label is not None:
                self.chat.drop_stream_bubble(self._stream_label)
        except Exception as exc:
            log.warning("Streaming-Verwerfen fehlgeschlagen: %s", exc)
        self._reset_stream_state()

    def _reset_stream_state(self) -> None:
        self._stream_label = None
        self._stream_text = ""
        self._stream_spoke = False
        self._stream_speak_buf = ""

    def _stream_speak(self, chunk: str) -> None:
        """Reiht waehrend der Generierung bereits fertige Saetze ins TTS ein.

        So beginnt Jarvis zu sprechen, waehrend das Modell den Rest erzeugt -
        die wahrgenommene Latenz sinkt deutlich. Nur aktiv, wenn Vorlesen an
        ist und die Option aktiv ist."""
        if not bool(getattr(self.settings, "tts_stream", True)):
            return
        if not self.settings.tts_enabled:
            return
        if (getattr(self.settings, "satellite_suppress_local_tts", True)
                and getattr(self.agent, "last_source", "") == "satellite"):
            # Antwort wird an den Laptop gesprochen -> Haupt-PC nicht doppelt.
            return
        if (getattr(self, "_call_active", False)
                or getattr(self.agent, "last_source", "") == "call"):
            # Live-Anruf: TTS laeuft im Anruf zur Handy-App, nicht am PC.
            return
        self._stream_speak_buf += chunk
        while True:
            match = re.search(r"[.!?…](\s|$)", self._stream_speak_buf)
            if not match:
                break
            sentence = self._stream_speak_buf[:match.end()].strip()
            self._stream_speak_buf = self._stream_speak_buf[match.end():]
            if len(sentence) < 2:
                continue
            try:
                # Neue Antwort laeuft (auch aus Web/Telegram/Satellit): sonst
                # bleibt _answer_pending False und das Folge-Fenster oeffnet
                # sich nie wieder.
                self._answer_pending = True
                self.voice.set_spoken_text(sentence)
                if self.tts.speak(sentence):
                    self._stream_spoke = True
                    self._turn_spoken = (self._turn_spoken + " " + sentence).strip()
            except Exception as exc:
                log.warning("Streaming-TTS fehlgeschlagen: %s", exc)
                break

    def _stream_speak_finish(self, text: str) -> None:
        """Spricht den Rest der gestreamten Antwort - nie das Ganze erneut.

        Waehrend des Streamings liegen schon Saetze in der TTS-Warteschlange.
        Wird die Live-Blase vorher verworfen (Tool-Aufruf, Wiederholung), stand
        hier frueher der komplette Text noch einmal - Jarvis antwortete dadurch
        doppelt (gemeldet: "er antwortet manchmal doppelt").
        """
        if (getattr(self.settings, "satellite_suppress_local_tts", True)
                and getattr(self.agent, "last_source", "") == "satellite"):
            # Antwort wird am Laptop gesprochen -> hier nicht doppelt.
            self._reset_stream_state()
            QTimer.singleShot(0, self._signal_answer_done)
            return
        if (getattr(self, "_call_active", False)
                or getattr(self.agent, "last_source", "") == "call"):
            # Live-Anruf: Antwort wird am Handy abgespielt, nicht am PC.
            self._reset_stream_state()
            QTimer.singleShot(0, self._signal_answer_done)
            return
        full = (text or "").strip()
        spoken = (self._turn_spoken or "").strip()
        self._stream_spoke = False
        self._stream_speak_buf = ""
        self._answer_pending = True
        rest = full
        if spoken and full and spoken in full:
            # Bereits gesprochenen Teil herausschneiden. Kein Anfang-Vergleich
            # mehr: zwei Antworten, die gleich beginnen ("Erledigt, Chef."),
            # wurden sonst verschluckt - Jarvis blieb still.
            rest = full.replace(spoken, " ", 1).strip()
        if rest and getattr(self.settings, "tts_enabled", False):
            try:
                self.voice.set_spoken_text(rest)
                if self.tts.speak(rest):
                    self._turn_spoken = (spoken + " " + rest).strip()
                    return
            except Exception as exc:
                log.warning("TTS-Rest konnte nicht gesprochen werden: %s", exc)
        # Nichts mehr offen: Antwort ist fertig, sobald die Ausgabe endet.
        if not self.tts.is_speaking():
            # Antwort kommt aus dem Agenten-Thread, _busy ist dort noch True.
            # Ein Event-Loop-Tick spaeter ist er sicher freigegeben.
            QTimer.singleShot(0, self._signal_answer_done)

    def on_webcam_frame(self, jpeg_bytes: bytes) -> None:
        """Wird von der Web-Bridge aufgerufen (Web-Server-Thread).

        Leitet das Bild per Signal in den GUI-Hauptthread weiter, damit keine
        Qt-Widgets aus einem Fremdthread heraus angefasst werden (sonst freeze).
        """
        self.webcam_frame.emit(jpeg_bytes)

    def on_webcam_start(self) -> None:
        """Neuer Kamera-Stream (aus dem Web-Thread): Signal in GUI-Thread."""
        self.webcam_start.emit()

    def on_webcam_stop(self) -> None:
        """Kamera am Handy aus (aus dem Web-Thread): Signal in GUI-Thread."""
        self.webcam_stop.emit()

    def _webcam_stream_start(self) -> None:
        """Neuer Kamera-Stream: ein frueheres manuelles Schliessen zuruecksetzen."""
        self._webcam_user_closed = False

    def _webcam_stream_stop(self) -> None:
        """Kamera am Handy aus: Fenster sofort verstecken und Puffer leeren."""
        self._webcam_latest = None
        self._webcam_last_ts = 0.0
        self._webcam_user_closed = False
        if getattr(self, "_webcam_timer", None) is not None:
            self._webcam_timer.stop()
        win = getattr(self, "_webcam_win", None)
        if win is not None:
            try:
                win.hide()
            except Exception:
                pass

    def _show_webcam_frame(self, jpeg_bytes: bytes) -> None:
        """Empfaengt ein Kamerabild (GUI-Thread via Signal) und puffert es nur.

        Das tatsaechliche Zeichnen laeuft getaktet in _paint_webcam, damit
        eintreffende Frames den Event-Loop nicht fluten (sonst ruckelt es).
        """
        if self._webcam_user_closed:
            return
        self._webcam_latest = jpeg_bytes
        self._webcam_last_ts = time.monotonic()
        try:
            if not hasattr(self, "_webcam_win") or self._webcam_win is None:
                from PySide6.QtWidgets import QVBoxLayout

                win = QWidget()
                win.setWindowTitle("Handy-Kamera (Web)")
                win.resize(480, 360)
                layout = QVBoxLayout(win)
                label = QLabel("Warte auf Kamerabild ...")
                label.setAlignment(Qt.AlignCenter)
                label.setMinimumSize(320, 240)
                label.setStyleSheet("background:#000;color:#888;")
                layout.addWidget(label)
                self._webcam_label = label
                self._webcam_win = win
                win.installEventFilter(self)
            if self._webcam_timer is None:
                self._webcam_timer = QTimer(self)
                self._webcam_timer.timeout.connect(self._paint_webcam)
            if not self._webcam_timer.isActive():
                self._webcam_timer.start(80)
            if not self._webcam_win.isVisible():
                self._webcam_win.show()
        except Exception as exc:
            log.warning("Anzeige Handy-Kamera fehlgeschlagen: %s", exc)

    def _paint_webcam(self) -> None:
        try:
            if self._webcam_latest is None or not hasattr(self, "_webcam_label"):
                return
            if time.monotonic() - self._webcam_last_ts > 4.0:
                self._webcam_timer.stop()
                self._webcam_latest = None
                win = getattr(self, "_webcam_win", None)
                if win is not None:
                    win.hide()
                return
            pix = QPixmap()
            if pix.loadFromData(self._webcam_latest):
                self._webcam_label.setPixmap(
                    pix.scaled(
                        self._webcam_label.size().width() or 460,
                        self._webcam_label.size().height() or 340,
                        Qt.KeepAspectRatio,
                        Qt.SmoothTransformation,
                    )
                )
        except Exception as exc:
            log.warning("Anzeige Handy-Kamera fehlgeschlagen: %s", exc)

    def _on_input_focus(self, focused: bool) -> None:
        """Setzt die Eigenschaft, auf die das QSS der Eingabeleiste schaut."""
        shell = getattr(self, "input_shell", None)
        if shell is None:
            return
        if bool(shell.property("focused")) == focused:
            return
        shell.setProperty("focused", focused)
        # QSS wird erst nach einem Style-Recalc neu ausgewertet.
        shell.style().unpolish(shell)
        shell.style().polish(shell)

    def eventFilter(self, obj, event) -> bool:
        if (obj is getattr(self, "_webcam_win", None)
                and event.type() == QEvent.Close):
            self._webcam_user_closed = True
            if self._webcam_timer is not None:
                self._webcam_timer.stop()
        elif obj is getattr(self, "input_field", None):
            if event.type() == QEvent.FocusIn:
                self._on_input_focus(True)
            elif event.type() == QEvent.FocusOut:
                self._on_input_focus(False)
        return super().eventFilter(obj, event)

    def _signal_answer_done(self) -> None:
        """Prueft, ob die Antwort (LLM + TTS) VOLLST\u00c4NDIG fertig ist.

        Solange der Agent noch generiert oder die Sprachausgabe laeuft, wird
        nicht abgeschlossen, sondern ein einzelner QTimer (60 ms) erneut
        befragt. Damit schaltet sich das Wake-Word nie mitten in einer
        gestreamten Antwort scharf - und es laufen keine Wegwerf-Threads.
        """
        if not self._answer_pending:
            timer = getattr(self, "_answer_done_timer", None)
            if timer is not None and timer.isActive():
                timer.stop()
            self._answer_done_stable = 0
            return
        try:
            speaking = self.tts.is_speaking()
        except Exception:
            speaking = False
        if getattr(self.agent, "is_busy", False) or speaking:
            self._answer_done_stable = 0
            self._start_answer_done_timer()
            return
        # Zwei ruhige Pruefungen in Folge abwarten: sonst wuerde die winzige
        # Luecke zwischen zwei gestreamten Saetzen die Antwort faelschlich
        # als fertig markieren.
        self._answer_done_stable = getattr(self, "_answer_done_stable", 0) + 1
        if self._answer_done_stable < 2:
            self._start_answer_done_timer()
            return
        self._answer_done_stable = 0
        timer = getattr(self, "_answer_done_timer", None)
        if timer is not None:
            timer.stop()
        self._answer_pending = False
        # Runde endet: Merker leeren, damit die NAECHSTE Antwort (egal von
        # welchem Weg) wieder komplett gesprochen wird.
        self._turn_spoken = ""
        if self.voice.is_listening():
            self.voice.notify_answer_finished()

    def _start_answer_done_timer(self) -> None:
        timer = getattr(self, "_answer_done_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(60)
            timer.timeout.connect(self._signal_answer_done)
            self._answer_done_timer = timer
        timer.start()

    def _on_tool_finished(self, name: str, ok: bool, detail: str) -> None:
        self.chat.add_tool_line(name, ok, detail)
        # Der passende Mindmap-Ast waechst aus dem Kern und zeigt das
        # Ergebnis am Endknoten (verschwindet nach 10 s von selbst).
        self.stage.reveal_tool(name, ok, detail)
        self._set_status(f"F\u00fchre aus: {name} ..." if ok else f"Fehler bei {name}")

    def _on_tool_cue(self, name: str, ok: bool, detail: str) -> None:
        """Audio-Cue: Erfolgs-Chime bei erledigter Aktion, Buzz bei Fehler."""
        if not ok:
            self.cues.error()
            return
        tool = self.registry.get(name)
        if tool is not None and tool.terminal:
            self.cues.success()

    def _on_confirmation_needed(self, title: str, message: str) -> None:
        log.info("Dialog: %s | %s", title, message)
        if getattr(self, "_headless", False):
            # Kein unsichtbares QMessageBox: die Bestaetigung laeuft ueber
            # Web/Tray. Kommt sie trotzdem hier an, lieber ablehnen als den
            # GUI-Thread fuer immer blockieren.
            log.warning("Bestaetigung ohne sichtbaren Dialog abgelehnt: %s",
                        title)
            self.agent.set_confirmation(False)
            return
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Question)
        box.setText(message)
        yes = box.addButton("Ausf\u00fchren", QMessageBox.YesRole)
        no = box.addButton("Abbrechen", QMessageBox.NoRole)
        box.setDefaultButton(no)
        box.exec()
        approved = box.clickedButton() is yes
        log.info("Bestaetigung '%s': %s", title, approved)
        self.agent.set_confirmation(approved)

    def _on_question_needed(self, frage: str, optionen: str = "") -> None:
        """Jarvis wartet mitten in der Aufgabe auf eine Antwort (ask_user)."""
        text = str(frage or "")
        if optionen:
            text = f"{text} (Moeglich: {optionen})"
        log.info("Rueckfrage: %s", text)
        self.chat.add_system_message(f"Jarvis fragt: {text}")
        self._set_status("Warte auf deine Antwort ...")
        try:
            self.tts.speak(text)
        except Exception:
            log.debug("Rueckfrage konnte nicht vorgelesen werden")

    def _on_agent_error(self, message: str) -> None:
        self.chat.add_system_message(message, error=True)
        self._set_status("Fehler")
        self._signal_answer_done()

    # ------------------------------------------------------------------
    # Sprachsteuerung
    def _on_mic_toggled(self, checked: bool) -> None:
        """Mikrofonknopf: eine Aufnahme, ohne den Dauerbetrieb zu stoppen."""
        if not checked:
            if not self._voice_wanted:
                self.voice.stop_listening()
            return
        try:
            self.voice.request_once()
        except Exception as exc:
            log.exception("Mikrofon konnte nicht gestartet werden")
            self._on_voice_error(str(exc))
        # Der Knopf ist eine Aktion, kein Dauerzustand. Der Zustand steht
        # im Sprachschalter und im Status.
        self.mic_button.blockSignals(True)
        self.mic_button.setChecked(False)
        self.mic_button.blockSignals(False)

    def _restart_voice(self) -> None:
        """Startet den Dauerbetrieb mit neuen Wake-/Mikrofonwerten neu."""
        if getattr(self, "_closing", False) or not self._voice_wanted:
            return
        timer = getattr(self, "_voice_restart_timer", None)
        if timer is not None:
            timer.stop()
        self._voice_restart_attempts = 0
        self.voice_toggle.blockSignals(True)
        self.voice_toggle.setChecked(True)
        self.voice_toggle.blockSignals(False)
        self.voice_toggle.setToolTip("Sprachsteuerung stoppen")
        self.voice.start_continuous()
        self._sync_tray_voice()

    def _on_voice_toggle(self, checked: bool) -> None:
        if checked:
            self._voice_wanted = True
            self._voice_restart_attempts = 0
            timer = getattr(self, "_voice_restart_timer", None)
            if timer is not None:
                timer.stop()
            if self.mic_button.isChecked():
                self.mic_button.blockSignals(True)
                self.mic_button.setChecked(False)
                self.mic_button.blockSignals(False)
            self.voice.start_continuous()
            self.voice_toggle.setToolTip("Sprachsteuerung stoppen")
        else:
            self._voice_wanted = False
            self._voice_restart_attempts = 0
            timer = getattr(self, "_voice_restart_timer", None)
            if timer is not None:
                timer.stop()
            self.voice.stop_listening()
            self.voice_toggle.setToolTip("Sprachsteuerung starten")
        self._sync_tray_voice()

    def _sync_tray_voice(self) -> None:
        action = getattr(self, "_tray_voice_action", None)
        if action is None:
            return
        action.blockSignals(True)
        action.setChecked(bool(self._voice_wanted))
        action.blockSignals(False)

    def _schedule_voice_restart(self) -> None:
        """Startet die Sprache nach einem unerwarteten Ende erneut."""
        if getattr(self, "_closing", False) or not self._voice_wanted:
            return
        delays = (1.0, 2.0, 5.0, 10.0, 30.0)
        attempt = int(getattr(self, "_voice_restart_attempts", 0) or 0)
        delay = delays[min(attempt, len(delays) - 1)]
        self._voice_restart_attempts = attempt + 1
        timer = getattr(self, "_voice_restart_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._restart_voice_if_wanted)
            self._voice_restart_timer = timer
        timer.start(int(delay * 1000))
        log.info("Sprachsteuerung startet in %.0f s neu (Versuch %d)",
                 delay, attempt + 1)

    def _restart_voice_if_wanted(self) -> None:
        if (getattr(self, "_closing", False) or not self._voice_wanted
                or self.voice.isRunning()):
            return
        self.voice_toggle.blockSignals(True)
        self.voice_toggle.setChecked(True)
        self.voice_toggle.blockSignals(False)
        self.voice_toggle.setToolTip("Sprachsteuerung stoppen")
        self.voice.start_continuous()
        self._sync_tray_voice()

    # Stopp-Erkennung bewusst streng: der Befehl muss die GANZE Eingabe
    # sein. Ein blosses Praefix-Muster faengt sonst normale Saetze mit
    # ("halte den Termin fest", "wie lautet die Antwort") und wuerde sie
    # als Abbruch verschlucken.
    # Stopp-Erkennung bewusst streng: der Befehl muss die GANZE Eingabe
    # sein. Ein blosses Praefix-Muster faengt sonst normale Saetze mit
    # ("halte den Termin fest", "wie lautet die Antwort") und wuerde sie
    # als Abbruch verschlucken.
    _STOP_EXACT = frozenset({
        "stop", "stopp", "halt", "halte an", "anhalten",
        "abbrechen", "abbruch", "schweig", "schweigen", "ruhe",
        "sei still", "seid still", "shut up", "hoer auf",
        "hör auf", "sag nichts", "nichts sagen", "genug", "das reicht",
        "lass stopp", "lass es",
    })

    _STOP_PATTERN = re.compile(
        r"^\s*(?:hey\s+jarvis[,\s]*)?"
        r"(stopp|stop|halt|abbrechen|abbruch|schweig\w*|sei still|"
        r"seid still|h[oö]r auf|hoer auf|shut up|nichts sagen|"
        r"lass stopp|das reicht|genug)\s*[.!]?\s*$",
        re.IGNORECASE,
    )

    def _is_stop_command(self, text: str) -> bool:
        """True, wenn die Eingabe ein reiner Abbruch-Befehl ist.

        Geprueft wird das ganze Argument, damit "stopp das Video" oder
        "halte den Termin fest" als normale Frage durchgehen.
        """
        cleaned = (text or "").strip().strip("!.")
        if not cleaned:
            return False
        # Wake-Word optional abschneiden ("hey jarvis, stopp").
        cleaned = re.sub(r"^\s*(?:hey\s+jarvis|jarvis)\s*[,\-]?\s*",
                         "", cleaned, flags=re.IGNORECASE).strip()
        if cleaned.lower() in self._STOP_EXACT:
            return True
        return bool(self._STOP_PATTERN.match(cleaned))

    def _handle_stop_command(self, text: str) -> None:
        """Bricht laufende Ausgabe/Verarbeitung sofort ab (Sprechbefehl).

        Reihenfolge ist wichtig: erst die Warteschlange leeren, dann die
        Quellen abbrechen. Sonst startet eine zurueckgestellte Anfrage
        direkt wieder, sobald der gerade laufende Turn endet.
        """
        # 1. Alles zurueckstellen, was noch auf Ausfuehrung wartet.
        self._clear_pending_voice()
        self.agent.request_cancel()   # verwirft auch die Pending-Queue
        self.tts.stop()               # leert die Audio-Warteschlange
        self._stop_web_audio()        # stoppt auch die Wiedergabe im Web

        # 2. Mikrofon-Blockade loesen: sonst denkt der VoiceController,
        #    es werde noch ausgegeben, und verdrängt neue Eingaben.
        try:
            self.voice.answer_done_event.set()
            self.voice.output_playing = False
            self.voice.suppress_input = False
        except Exception as exc:
            log.warning("Voice-Zustand beim Stopp nicht sauber setzbar: %s", exc)

        # 3. Lokale Zustaende zuruecksetzen, damit die Oberflaeche wieder
        #    bedienbar ist (Send-Knoepfe, Statuszeile, Orb-Zustand).
        self._answer_pending = False
        self._fastpath_busy = False
        # Laufende Streaming-Blase verwerfen (falls mitten in der Antwort).
        self._on_reply_stream_reset()
        self._orb_flags = {"listening": False, "thinking": False,
                           "speaking": False}
        self._update_orb_state()
        self._apply_status_color("idle")
        self.send_button.setEnabled(True)

        self.chat.add_system_message(
            "\u270b Gut, ich halte die Klappe.", error=False)
        self._set_status(self._base_status)

    _VIEWER_KINDS = {
        "reaktor": ("reaktor",),
        "drohne": ("drohne", "drohnen"),
        "station": ("raumstation", "station"),
        "satellit": ("satellit", "satelliten"),
        "jarvis": ("jarvis", "mein modell", "eigenes modell"),
    }
    _VIEWER_INTENT_RE = re.compile(
        r"\b(zeig\w*|oeffne|\u00f6ffne|starte|ladet?|lade|aktivier\w*|"
        r"render\w*)\b", re.IGNORECASE)
    _EXPLODE_RE = re.compile(
        r"\b(zerleg\w*|auseinander|explodier\w*|explosion)\b", re.IGNORECASE)
    _ISOLATE_RE = re.compile(
        r"\b(isolier\w*|nur\s+(?:den|die|das)\s+\w+\s*(?:anzeigen|zeigen))\b",
        re.IGNORECASE)
    _RESET_RE = re.compile(
        r"\b(zusammenbau\w*|zurueck|\u00fcck|zusammen|reset|alles anzeigen|"
        r"normale ansicht)\b", re.IGNORECASE)
    _PART_WORDS = {
        "kern": "kern", "rumpf": "rumpf", "nabe": "nabe",
        "koerper": "koerper", "koerper": "koerper",
        "kamera": "kamera", "antenne": "antenne",
        "schuessel": "schuessel", "schÃ¼ssel": "schuessel",
        "sensor": "sensor", "panel": "panel", "paneele": "panel",
        "arm": "arm", "motor": "motor", "rotor": "rotor", "led": "led",
        "pfeiler": "pfeiler", "ring": "ring", "habitat": "habitat",
        "speiche": "speiche",
    }
    _SEARCH_FAST_RE = re.compile(
        r"^\s*(?:hey\s+jarvis[,\s]*)?"
        r"(?:such(?:e|t|en)?|google|googl\w*|gugl\w*)\b",
        re.IGNORECASE)
    _LOCAL_WORDS_RE = re.compile(
        r"\b(datei\w*|ordner|notiz\w*|workspace|verzeichnis\w*|laufwerk\w*|"
        r"festplatte\w*)\b", re.IGNORECASE)
    _DISCORD_RE = re.compile(r"\bdiscord\b", re.IGNORECASE)
    _DISCORD_DEAFEN_RE = re.compile(
        r"\b(deaf\w*|taubstell\w*|taub\s+stell\w*|komplett\s+stumm)\b")
    _DISCORD_UNMUTE_RE = re.compile(
        r"\b(entmut\w*|unmute|un-mute|nicht\s+mehr\s+(?:stumm|mut\w*)|"
        r"wieder\s+(?:reden|sprechen|laut)|freigeb\w*|aufheben)\b")
    # Media-Schnellpfad: Clips/Screenshots/Aufnahmen oeffnen (Medal-Ordner)
    _MEDIA_VERB_RE = re.compile(
        r"\b(oeffne|offne|spiel\w*|starte|mache?\s+auf"
        r"|mach\w*\b.{0,50}?\bauf\b|zeig\w*|lade)\b",
        re.IGNORECASE)
    _MEDIA_NOUN_RE = re.compile(
        r"\b(clips?|videos?|aufnahmen?|screenshots?"
        r"|fotos?|bild(?:er)?)\b", re.IGNORECASE)
    _MEDIA_ONLINE_RE = re.compile(
        r"\b(youtube|internet|google|online|browser)\b", re.IGNORECASE)
    # Multitasking-Schnellpfad: Kettensaetze lokal erkennen & sofort ausfuehren
    # Folge-Befehl nach einer Clip-Frage: "(Ey,) ja, oeffne den mal bitte"
    # oder nur "ja". Nur aktiv, wenn die letzte Antwort das Oeffnen eines
    # Clips angeboten hat (siehe _is_clip_open_followup).
    _CLIP_OPEN_FOLLOWUP_RE = re.compile(
        r"^\s*(?:hey\s+jarvis[,\s]+)?"
        r"(?:(?:ey|ja|jo|ok|okay|bitte|genau|doch|los)[,\s]+)*"
        r"(?:\u00f6ffne|oeffne|offne|zeige?|mach\s+auf|spiel)\s+"
        r"(?:mir\s+)?(?:bitte\s+|mal\s+)?(?:den|ihn|es|das|die)"
        r"(?:\s+(?:neuesten?|letzten?|clip|video)){0,3}"
        r"(?:\s+(?:mal|bitte|doch))*\s*[.!]?$",
        re.IGNORECASE,
    )
    _CLIP_OPEN_YES_RE = re.compile(
        r"^\s*(?:hey\s+jarvis[,\s]+)?(?:ey[,\s]+)?"
        r"(?:ja|jo|ok|okay|gerne)(?:\s+bitte)?\s*[.!]?$",
        re.IGNORECASE,
    )
    # Sofort-Ausfuehrung ohne LLM: eindeutige, ungefaehrliche Aktionen
    _INSTANT_TOOLS = {"close_app", "close_window", "media_control",
                      "window_control", "screenshot", "open_path", "open_app",
                      "set_system_volume", "mute_system", "get_latest_item"}
    # Chat-Statistik ("wie viele nachrichten heute?")
    _STATS_RE = re.compile(
        r"\b(?:wie\s+(?:viele|viel)[^.?]*|statistik|auswertung)\b"
        r"[^.?]*\b(?:nachrichten?|gespr\w*|protokoll|verlauf|geschrieben"
        r"|gesagt|gechattet|unterhaltung\w*)\b",
        re.IGNORECASE)
    # Preset-Ausloesung ("preset schlafen", "starte preset gaming")
    # Namensgruppe darf KEINE Verbindungsworte (und/dann/...) und keine
    # Nachlauf-Fuellwoerter (bitte/aus/...) fressen - sonst entsteht
    # z.B. "schlafen und lade chrome" als Preset-Name (existiert nicht).
    _PRESET_STOPWORDS = (
        r"und|dann|danach|anschlie\w*|sowie|bitte|aus|starten|ausf\w*ren|mit"
    )
    _PRESET_RUN_RE = re.compile(
        r"^\s*(?:hey\s+)?(?:jarvis[,:\s]+)?(?:bitte\s+)?"
        r"(?:starte|lade|f(?:ue|\u00fc|u)hre(?:\s+aus)?|aktiviere|mache?)?\s*"
        r"presets?\s+"
        r"(?P<name>[a-z\u00e4\u00f6\u00fc0-9]+"
        r"(?:[\s_-]+(?!(" + _PRESET_STOPWORDS + r")\b)"
        r"[a-z\u00e4\u00f6\u00fc0-9]+)*)"
        r"(?:\s+(?:aus|starten|ausf\u00fchren|ausfuehren|bitte))*\s*[.!]?\s*$",
        re.IGNORECASE)
    # Ketten-Satz nach einem Preset-Namen ("preset schlafen und lade
    # chrome"): den Fastpath NICHT nutzen - sonst wird der Rest ignoriert.
    _CHAIN_VERB_RE = re.compile(
        r"\b(?:und|dann|danach|anschlie\w*|sowie)\s+"
        r"(?:oeffne|offne|\u00f6ffne|starte|schliess\w*|schlie\w*|beend\w*"
        r"|spiel\w*|lade|mache?|mach|setze|stell\w*|nimm|gib|drueck\w*"
        r"|spul\w*|maximier\w*|minimier\w*|timer|wecker|musik)",
        re.IGNORECASE)
    # WLAN/Bluetooth lokal schalten (funktioniert auch OHNE Internet!)
    _RADIO_DEV_RE = re.compile(r"\b(wlan|wifi|wi-fi|bluetooth)\b", re.IGNORECASE)
    _RADIO_OFF_RE = re.compile(
        r"\b(aus|off|ausschalten|deaktivieren|trennen)\b", re.IGNORECASE)
    _RADIO_ON_RE = re.compile(
        r"\b(an|on|einschalten|aktivieren|verbinden)\b", re.IGNORECASE)
    _PRESET_LIST_RE = re.compile(
        r"\b(?:zeig[e]?\s+(?:mir\s+)?|was\s+sind\s+|welche\s+|list[e]?\s+)?"
        r"presets?\b|\bmakros?\b",
        re.IGNORECASE)
    _CHAIN_THEN_RE = re.compile(
        r"\s*,?\s*(?:und\s+)?(?:dann|danach|anschliessend|anschlie\u00dfend)\b\s*",
        re.IGNORECASE)
    _CHAIN_UND_RE = re.compile(r"\s+und\s+", re.IGNORECASE)
    _CHAIN_VERB_START_RE = re.compile(
        r"^\s*(?:hey\s+)?(?:jarvis[,:\s]+)?(?:bitte\s+)?"
        r"(?:oeffne|offne|starte|schliess\w*|schlie\u00df\w*|beend\w*"
        r"|spiel\w*|lade|maximier\w*|minimier\w*|pausier\w*|spul\w*|springe?\w*)",
        re.IGNORECASE)

    def _norm(self, text: str) -> str:
        t = text.lower()
        for a, b in (("\u00fc", "ue"), ("\u00f6", "oe"),
                     ("\u00e4", "ae"), ("\u00df", "ss")):
            t = t.replace(a, b)
        return t

    def _match_viewer_fastpath(self, text: str):
        """(aktion, argument) fuer direkte 3D-Viewer-Befehle oder None."""
        t = self._norm(text)
        if self._EXPLODE_RE.search(t):
            return ("explode", None)
        if self._ISOLATE_RE.search(t):
            for w, part in self._PART_WORDS.items():
                if re.search(rf"\b{re.escape(w)}\w*\b", t):
                    return ("isolate", part)
            return ("isolate", "kern")
        if self._RESET_RE.search(t):
            return ("reset", None)
        if self._VIEWER_INTENT_RE.search(t):
            for kind, words in self._VIEWER_KINDS.items():
                if any(re.search(rf"\b{re.escape(w)}\w*\b", t) for w in words):
                    return ("build", kind)
        return None

    def _match_discord_voice_fastpath(self, text: str):
        """'mute'/'unmute'/'deafen' wenn Discord genannt wird, sonst None."""
        t = text or ""
        if not self._DISCORD_RE.search(t):
            return None
        n = self._norm(t)
        if self._DISCORD_DEAFEN_RE.search(n):
            return "undeafen" if self._DISCORD_UNMUTE_RE.search(n) else "deafen"
        if self._DISCORD_UNMUTE_RE.search(n):
            return "unmute"
        if re.search(r"\b(mut\w*|stumm\w*)\b", n):
            return "mute"
        return None

    def _match_search_fastpath(self, text: str):
        """(site, query) fuer direkte Browser-Suche oder None."""
        t = str(text or "").strip()
        if not self._SEARCH_FAST_RE.match(self._norm(t)):
            return None
        try:
            from jarvis.tools.web_actions import clean_query, detect_site
        except Exception:
            return None
        q = clean_query(t)
        if not q or self._LOCAL_WORDS_RE.search(q):
            return None
        site = detect_site(self._norm(t)) or ""
        return site, q

    def _open_media_fastpath(self, kategorie: str, zeitraum: str):
        """Oeffnet Medien nur innerhalb der zentralen Rechte-Grenze (Stufe 2)."""
        denial = self.registry.tier_denial(2, "gui")
        if denial is not None:
            try:
                self.registry.audit(
                    action="denied", source="gui",
                    tool="open_clip_or_screenshot",
                    args={"kategorie": kategorie, "zeit": zeitraum},
                    ok=False, error=denial,
                )
            except Exception:
                pass
            return False, denial
        from jarvis.tools.latest_item import open_media_at
        return open_media_at(kategorie, zeitraum)

    def _match_media_fastpath(self, text: str):
        """(kategorie, zeit_text) fuer Clip/Screenshot-Oeffnen oder None."""
        t = str(text or "").strip()
        n = self._norm(t)
        if not t or len(n) > 90:
            return None
        if self._MEDIA_ONLINE_RE.search(n):
            return None
        noun = self._MEDIA_NOUN_RE.search(n)
        if not (self._MEDIA_VERB_RE.search(n) and noun):
            return None
        word = noun.group(1).lower()
        if word.startswith(("clip", "video")):
            kategorie = "clip"
        elif word.startswith("screenshot"):
            kategorie = "screenshot"
        elif word.startswith(("foto", "bild")):
            kategorie = "bild"
        else:   # Aufnahme(n) -> Clips UND Screenshots
            kategorie = ""
        return kategorie, t

    def _match_chain_fastpath(self, text: str):
        """Multitasking ohne LLM: Kettensatz lokal splitten und jeden Teil
        als klaren Befehl erkennen. Gibt Liste [(tool, args), ...] oder
        None zurueck (dann uebernimmt das Modell)."""
        t = str(text or "").strip()
        if not t or len(t) > 140:
            return None
        # Gueltige Schnittstellen: nur wo NACH dem Verbindungswort direkt
        # ein Aktionsverb folgt ("... und schliesse ...", ", dann oeffne ...").
        cuts = []
        for rx in (self._CHAIN_THEN_RE, self._CHAIN_UND_RE):
            for m in rx.finditer(t):
                s, e = m.span()
                if any(s < ce and e > cs for cs, ce in cuts):
                    continue  # schneidet eine bestehende Stelle mit
                if self._CHAIN_VERB_START_RE.match(t[e:]):
                    cuts.append((s, e))
        if not cuts:
            return None
        cuts.sort()
        teile = []
        pos = 0
        for s, e in cuts:
            teil = t[pos:s].strip(" ,.")
            if teil:
                teile.append(teil)
            pos = e
        rest = t[pos:].strip(" ,.")
        if rest:
            teile.append(rest)
        if len(teile) < 2:
            return None
        try:
            from jarvis.ai.command_fallback import detect_command
        except Exception:
            return None
        befehle = []
        for teil in teile:
            cmd = detect_command(teil)
            if cmd is None:
                return None  # Ein Teil unklar -> dem Modell ueberlassen
            befehle.append(cmd)
        return befehle

    def _match_timer_fastpath(self, text: str):
        """Erkennt Timer/Erinnerungen lokal -> (sekunden, notiz) oder None.

        Nutzt dieselbe Erkennung wie der Agent (inkl. Frage-/Kettenschutz),
        damit Sprache, Tippen, Web und Telegram sich gleich verhalten.
        """
        try:
            from jarvis.ai.command_fallback import detect_timer_command
        except Exception:
            return None
        return detect_timer_command(text)

    def _run_timer(self, sek: int, notiz: str) -> None:
        """Startet einen Timer (GUI-Thread, feuert mit Sprache + Chat)."""
        denial = self.registry.tier_denial(2, "gui")
        if denial is not None:
            self.chat.add_jarvis_message(denial)
            try:
                self.tts.speak(denial[:250])
            except Exception:
                pass
            self._finish_fastpath()
            return
        if sek >= 3600:
            label = f"{sek // 3600} Stunden"
            if (sek % 3600) // 60:
                label += f" {(sek % 3600) // 60} Minuten"
        elif sek >= 60:
            label = f"{sek // 60} Minuten"
        else:
            label = f"{sek} Sekunden"
        self.chat.add_system_message(f"\u23f1\ufe0f Timer gestartet: {label}")
        try:
            self.registry.audit(
                action="started", source="gui", tool="timer",
                args={"seconds": int(sek), "note": notiz}, ok=True,
                confirm=True, tier=1)
        except Exception:
            pass
        try:
            self.tts.speak(f"Timer f\u00fcr {label} gestartet.")
        except Exception:
            pass

        def _fire() -> None:
            self.chat.add_jarvis_message(
                "\u23f0 Zeit ist um!" + (f" ({notiz})" if notiz else ""))
            try:
                self.registry.audit(
                    action="ok", source="gui", tool="timer",
                    args={"seconds": int(sek), "note": notiz,
                          "event": "abgelaufen"},
                    ok=True, confirm=True, tier=1)
            except Exception:
                pass
            try:
                self.cues.success()
            except Exception:
                pass
            try:
                self.tts.speak("Der Timer ist abgelaufen"
                               + (f": {notiz}" if notiz else "!"))
            except Exception:
                pass
        QTimer.singleShot(sek * 1000, _fire)
        self._finish_fastpath()

    def _run_stats(self) -> None:
        """Beantwortet 'Wie viele Nachrichten heute?' aus dem Protokoll."""
        from datetime import date as _date
        import os as _os
        du = jarvis_n = 0
        try:
            from jarvis.config.settings import data_dir as _dd
            datei = _os.path.join(str(_dd()), "chat_verlauf",
                                  f"{_date.today():%Y-%m-%d}.txt")
            with open(datei, encoding="utf-8") as fh:
                for zeile in fh:
                    if "] DU:" in zeile:
                        du += 1
                    elif "] JARVIS:" in zeile:
                        jarvis_n += 1
        except Exception as exc:
            log.warning("Tagesprotokoll konnte nicht gelesen werden: %s", exc)
        msg = (f"Heute hast du mir {du} Nachrichten geschickt und ich habe "
               f"{jarvis_n} geantwortet.")
        self.chat.add_jarvis_message(msg)
        try:
            self.tts.speak(msg)
        except Exception:
            pass
        self._finish_fastpath()

    def _match_radio_fastpath(self, text: str):
        """'mach wlan aus' -> ('wlan','off'); None wenn kein Radio-Befehl."""
        t = str(text or "").strip()
        if not t or len(t) > 60:
            return None
        dev = self._RADIO_DEV_RE.search(t)
        if not dev:
            return None
        device = dev.group(1).lower()
        if device in ("wifi", "wi-fi"):
            device = "wlan"
        off = bool(self._RADIO_OFF_RE.search(t))
        an = bool(self._RADIO_ON_RE.search(t))
        if off and not an:
            return device, "off"
        if an and not off:
            return device, "on"
        return None

    def _match_preset_fastpath(self, text: str):
        """'preset schlafen' -> Name, 'zeig presets' -> '!' (Liste), sonst None."""
        t = str(text or "").strip()
        if not t or len(t) > 80:
            return None
        try:
            from jarvis.tools import presets as preset_store
        except Exception:
            return None
        namen = [n.lower() for n in preset_store.preset_names()]
        m = self._PRESET_RUN_RE.match(t)
        if m:
            name = preset_store.lookup_key(m.group("name").strip().lower())
            # Nur BEKANNTE Presets ausfuehren. Frueher setzte der Fastpath bei
            # jedem "Preset <wort>" eine Suche in Gang und antwortete
            # "Preset 'x' kenne ich nicht" - auch wenn der Satz gar kein
            # Befehl war.
            if name in namen or name in [a.lower() for a in preset_store.alias_keys()]:
                return name
            return None
        hat_preset_wort = re.search(r"\bpresets?\b|\bmakros?\b", t, re.IGNORECASE)
        if not hat_preset_wort or not namen:
            return None
        # Listen-Anfrage ('zeig presets', 'was sind meine presets') -> Liste
        if re.fullmatch(r"(?:zeig(?:e)?(?:\s+mir)?|liste|list)\s+presets?\.?",
                        self._norm(t)) or re.search(
                r"\bwas\s+sind\s+(?:meine\s+)?presets?\b|\bwelche\s+presets?\b",
                t, re.IGNORECASE):
            return "!"
        # Grosszuegiger Fallback: enthaelt der Satz einen BEKANNTEN
        # Preset-Namen ("lade das preset schlafen"), ausfuehren.
        n = self._norm(t)
        frage = re.match(r"^\s*(?:wie|warum|was|wer|wo|wann|welche[rns]?)\b", n)
        if frage:
            # Frage nach Presets OHNE bestimmtes Preset -> kurze Namensliste,
            # sonst beantwortet das Modell die Frage (Details via show_preset).
            return "!" if re.search(
                r"\balle\b.*\bpresets?\b|\bpresets?\b.*\balle\b", n) else None
        for cand in list(namen) + [a.lower() for a in preset_store.alias_keys()]:
            if re.search(rf"\b{re.escape(cand)}\b", n):
                # Ketten-Satz ("preset schlafen und lade chrome"): den
                # Fastpath NICHT nutzen - er wuerde den zweiten Teil
                # stillschweigend ignorieren. Das Modell macht beides.
                rest = re.sub(rf"\b{re.escape(cand)}\b", " ", n, count=1)
                rest = re.sub(r"\bpresets?\b|\bmakros?\b", " ", rest)
                if self._CHAIN_VERB_RE.search(rest):
                    return None
                return preset_store.lookup_key(cand)
        # Satz mit dem Wort 'Preset', aber ohne konkreten Namen: kein
        # Schnellpfad. Frueher antwortete Jarvis hier immer nur mit der
        # Namensliste und verstand den Satz nicht. Jetzt entscheidet das Modell.
        return None

    def _run_preset_fastpath(self, name: str) -> None:
        """Fuehrt ein Preset sofort lokal aus (kein LLM)."""
        from jarvis.tools import presets as preset_store

        if name == "!":
            msg = preset_store.preset_names_message()
            self.chat.add_jarvis_message(msg)
            try:
                self.tts.speak(msg[:250])
            except Exception:
                pass
            self._finish_fastpath()
            return

        steps = preset_store.get_steps(name)
        alle_namen = [n.lower() for n in preset_store.preset_names()]
        if not steps and name.lower() not in alle_namen:
            bekannt = ", ".join(preset_store.preset_names()) or "noch keine"
            msg = f"Preset '{name}' kenne ich nicht. Vorhanden: {bekannt}."
            self.chat.add_jarvis_message(msg)
            try:
                self.tts.speak(msg[:220])
            except Exception:
                pass
            self._finish_fastpath()
            return
        if not steps:
            msg = (f"Preset '{name}' ist noch leer. Sage z.B.: "
                   f"'fuege zu Preset {name} Brave hinzu'.")
            self.chat.add_jarvis_message(msg)
            try:
                self.tts.speak(msg[:220])
            except Exception:
                pass
            self._finish_fastpath()
            return

        def work():
            # chat_system hat die Signatur (str, bool): ein Aufruf mit nur
            # einem Argument wirft TypeError, killt diesen Thread und laesst
            # _fastpath_busy auf True stehen - danach nimmt Jarvis keine
            # Eingabe mehr an ("antwortet nicht mehr").
            log.info("Preset '%s': %d Schritte", name, len(steps))
            try:
                ergebnisse = []
                for i, schritt in enumerate(steps):
                    tool_name = str(schritt.get("tool", ""))
                    args = dict(schritt.get("args") or {})
                    if not self.registry.get(tool_name):
                        msg = (f"Schritt {i+1} uebersprungen "
                               f"(unbekanntes Tool '{tool_name}').")
                        self.chat_system.emit("\u26a0\ufe0f " + msg, False)
                        continue
                    try:
                        ok, msg = self.registry.execute(tool_name, args, source="gui")
                    except Exception as exc:
                        ok, msg = False, f"Fehler: {exc}"
                    self.chat_system.emit(
                        ("\u2705 " if ok else "\u26a0\ufe0f ") + str(msg), False)
                    ergebnisse.append((ok, str(msg)))
                    if i < len(steps) - 1:
                        time.sleep(1.0)
                gut = sum(1 for ok, _ in ergebnisse if ok)
                zusammen = (f"Preset '{name}' fertig: {gut}/{len(ergebnisse)} "
                            "Schritte erfolgreich.")
                self.chat_jarvis.emit(zusammen + " " +
                                      (" ".join(m for _, m in ergebnisse)[:260]))
                try:
                    self.tts.speak(f"Preset {name} ausgef\u00fchrt.")
                except Exception:
                    pass
            except Exception as exc:  # noqa: BLE001
                log.exception("Preset '%s' fehlgeschlagen", name)
                self.chat_system.emit(
                    f"\u26a0\ufe0f Preset '{name}' fehlgeschlagen: {exc}", True)
            finally:
                # Immer freigeben, sonst bleibt Jarvis dauerhaft blockiert.
                self._finish_fastpath()
        threading.Thread(target=work, daemon=True).start()

    def _run_instant_tool(self, cmd, original_text: str = "") -> None:
        """Fuehrt einen erkannten Einzelbefehl sofort im Hintergrund aus."""
        tool_name, args = cmd

        def work():
            try:
                try:
                    ok, msg = self.registry.execute(
                        tool_name, dict(args), source="gui")
                except Exception as exc:
                    ok, msg = False, f"Fehler bei {tool_name}: {exc}"
                self.chat_system.emit(
                    ("\u2705 " if ok else "\u26a0\ufe0f ") + str(msg), False)
                log.info("Sofort-Befehl %s(%s) -> %s",
                         tool_name, args, "OK" if ok else "FEHLER")
                try:
                    self.tts.speak(str(msg)[:200] if ok else
                                   "Das hat leider nicht geklappt.")
                except Exception:
                    pass
            finally:
                self._finish_fastpath()
        threading.Thread(target=work, daemon=True).start()

    def _run_chain_fastpath(self, befehle) -> None:
        """Fuehrt erkannte Kettenbefehle sofort nacheinander aus."""
        def work():
            try:
                msgs = []
                for i, (tool_name, args) in enumerate(befehle):
                    try:
                        ok, msg = self.registry.execute(
                            tool_name, dict(args), source="gui")
                    except Exception as exc:
                        ok, msg = False, f"Fehler bei {tool_name}: {exc}"
                    self.chat_system.emit(
                        ("\u2705 " if ok else "\u26a0\ufe0f ") + str(msg), False)
                    msgs.append(str(msg))
                    log.info("Kette %d/%d: %s(%s) -> %s",
                             i + 1, len(befehle), tool_name, args,
                             "OK" if ok else "FEHLER")
                    if i < len(befehle) - 1:
                        time.sleep(1.2)
                self.chat_jarvis.emit(
                    "Erledigt! " + " ".join(msgs[:3]))
                try:
                    self.tts.speak("Erledigt.")
                except Exception:
                    pass
            except Exception as exc:  # noqa: BLE001
                log.exception("Kette fehlgeschlagen")
                self.chat_system.emit(f"\u26a0\ufe0f Kette fehlgeschlagen: {exc}", True)
            finally:
                self._finish_fastpath()
        threading.Thread(target=work, daemon=True).start()

    def _on_fastpath_done(self) -> None:
        self._fastpath_busy = False
        self.send_button.setEnabled(not self.agent.is_busy)

    def _run_fastpath_async(self, thread_name: str, work) -> None:
        """Fuehrt einen blockierenden Schnellpfad im Worker-Thread aus.

        ``work()`` liefert ``(ok, msg, speak_text)``. Antwort und Sprachausgabe
        werden danach im GUI-Thread erledigt. Wichtig: work() darf keine
        Qt-Widgets anfassen - nur das Ergebnis wird gemarshalled.
        """
        def _runner() -> None:
            try:
                ok, msg, speak = work()
            except Exception as exc:  # noqa: BLE001
                ok, msg, speak = False, f"Fehler: {exc}", "Das hat nicht geklappt."
            # Chat-Ausgabe aus dem Worker-Thread NUR ueber das Qt-Signal an
            # den GUI-Thread weitergeben (JOB 11.14, F-01): ein direkter
            # Aufruf des Chat-Widgets aus dem Worker-Thread wuerde Qt-Widgets
            # im falschen Thread erzeugen. Das Signal ist an den gebundenen
            # Slot (chat.add_jarvis_message) angebunden -> Qt marshalled die
            # Queued-Verbindung in den GUI-Thread.
            self.chat_jarvis.emit(msg)
            try:
                if speak:
                    self.tts.speak(speak)
            except Exception:
                pass
            self._finish_fastpath()

        threading.Thread(target=_runner, daemon=True, name=thread_name).start()

    def _viewer_work(self, action: str, arg: str) -> None:
        """3D-Viewer-Schnellpfad - laeuft im Worker-Thread.

        ``show_model`` prueft 12 Ports (je 1 s Timeout, parallel), startet
        einen HTTP-Server und oeffnet den Browser. Im GUI-Thread wuerde die
        Oberflaeche dabei sekundenlang einfrieren.
        """
        try:
            from jarvis.tools import threed_viewer as tv3d
            if action == "build":
                ok, msg = tv3d.show_model(arg, mesh_path="")
                if ok:
                    self._last_viewer_kind = arg
            elif action == "explode":
                ok, msg = tv3d.explode_model(1.0)
            elif action == "isolate":
                ok, msg = tv3d.isolate_part(arg)
            else:  # reset
                ok, msg = tv3d.show_model(
                    getattr(self, "_last_viewer_kind", "reaktor"))
        except Exception as exc:
            ok, msg = False, f"3D-Viewer Fehler: {exc}"
        # Chat-Ausgabe aus dem Worker-Thread ueber das Qt-Signal an den
        # GUI-Thread weitergeben (JOB 11.14, F-01).
        self.chat_jarvis.emit(msg)
        speak_txt = {
            "build": "Modell geladen." if ok else
                     "Der 3D-Viewer konnte nicht geladen werden.",
            "explode": "Modell wird zerlegt." if ok else
                       "Da ist nichts zu zerlegen.",
            "isolate": (f"Nur {arg} sichtbar." if ok else
                        "Da ist kein Modell geladen."),
            "reset": "Ansicht zurueckgesetzt." if ok else
                     "Kein Modell geladen.",
        }.get(action, "")
        try:
            if speak_txt:
                self.tts.speak(speak_txt)
        except Exception:
            pass
        self._finish_fastpath()

    def _finish_fastpath(self) -> None:
        """Meldet dem VoiceController das Ende der Kurzantwort, damit das
        Wake-Word wieder scharf geschaltet wird (sonst bleibt Jarvis taub).

        Frueher startete das einen neuen Thread mit zwei Poll-Schleifen
        (50 ms/100 ms) pro Schnellbefehl. Bei mehreren Befehlen in Folge
        liefen die Threads parallel und jeder pollt ``tts.is_speaking()``
        weiter - Wegwerf-Threads ohne Abbruchbedingung. Jetzt ein einziger
        QTimer, der pro Fastpath nur neu gestartet wird.

        Wichtig (JOB 11.14, F-02): Ein ``QTimer`` darf ausschliesslich im
        GUI-Thread erzeugt und gestartet werden. Wird ``_finish_fastpath``
        aus einem Worker-Thread aufgerufen (Fastpath/Preset/Chain/Viewer),
        wird das Starten ueber das Signal ``_fp_watch_request`` an den
        gebundenen GUI-Slot ``_start_fp_watch`` weitergereicht - Qt
        marshalled die Ausfuehrung dann in den GUI-Thread (QueuedConnection).
        """
        self.fastpath_done.emit()
        self._fp_watch_request.emit()

    def _start_fp_watch(self) -> None:
        """Startet den Fastpath-Watchdog - ausschliesslich im GUI-Thread."""
        if getattr(self, "_closing", False):
            # Shutdown: keine neuen Fastpath-Timer mehr starten.
            return
        if getattr(self, "_fp_watch_timer", None) is None:
            self._fp_watch_timer = QTimer(self)
            self._fp_watch_timer.timeout.connect(self._poll_fp_watch)
        self._fp_watch_deadline = time.time() + 27.0
        self._fp_watch_waited = 0.0
        self._fp_watch_timer.start(100)

    def _poll_fp_watch(self) -> None:
        """Prueft, ob die Sprachausgabe zu Ende ist, und meldet es dann."""
        try:
            speaking = self.tts.is_speaking()
        except Exception:
            speaking = False
        if speaking:
            # Ausgabe laeuft: bis zum Zeitlimit warten.
            if time.time() < self._fp_watch_deadline:
                return
        elif self._fp_watch_waited < 2.0:
            # Ausgabe noch nicht gestartet: kurzes Fenster abwarten, in dem
            # eine asynchrone TTS-Antwort noch starten kann.
            self._fp_watch_waited += 0.1
            return
        # Immer melden - auch im Timeout-Fall. Ohne diesen Aufruf bliebe das
        # Wake-Wort dauerhaft stummgeschaltet (VoiceController wartet auf
        # notify_answer_finished).
        self._fp_watch_timer.stop()
        try:
            self.voice.notify_answer_finished()
        except Exception:
            pass

    def _add_user_message(self, text: str) -> None:
        """Zeigt die Aeusserung im Qt-Chat UND in der Web-/Tauri-Oberflaeche.

        Der Qt-Chat ist im Headless-Modus unsichtbar. Ohne das Event fehlten
        gesprochene Saetze in der Tauri-Ansicht, waehrend die Antwort erschien.
        """
        self.chat.add_user_message(text)
        bridge = getattr(self, "webbridge", None)
        if bridge is None:
            return
        try:
            bridge._emit("user", text=text)
        except Exception:
            log.debug("User-Event fuer die Web-Oberflaeche fehlgeschlagen",
                      exc_info=True)

    def _clear_pending_voice(self) -> None:
        self._pending_voice_text = ""
        self._pending_voice_deadline = 0.0
        timer = getattr(self, "_pending_voice_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass

    def _defer_voice_transcript(self, text: str) -> None:
        """Gesagtes merken und nachholen, sobald Jarvis nicht mehr busy ist."""
        text = (text or "").strip()
        if not text:
            return
        now = time.monotonic()
        self._pending_voice_text = text
        if not self._pending_voice_deadline:
            self._pending_voice_deadline = now + 90.0
        timer = getattr(self, "_pending_voice_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._retry_pending_voice)
            self._pending_voice_timer = timer
        timer.start(120)
        log.info("Spracheingabe wartet auf freien Agenten: %s", text[:80])

    def _retry_pending_voice(self) -> None:
        if getattr(self, "_closing", False):
            self._clear_pending_voice()
            return
        text = getattr(self, "_pending_voice_text", "")
        if not text:
            return
        if self.agent.is_busy or self._fastpath_busy:
            if time.monotonic() >= getattr(self, "_pending_voice_deadline", 0.0):
                self._clear_pending_voice()
                self._add_user_message(text)
                self.chat.add_system_message(
                    "Jarvis ist noch besch\u00e4ftigt \u2013 bitte sp\u00e4ter noch "
                    "einmal sagen.", error=False)
                self._set_status(self._base_status)
                return
            timer = getattr(self, "_pending_voice_timer", None)
            if timer is not None:
                timer.start(120)
            return
        self._clear_pending_voice()
        self._on_transcript(text)

    def _on_transcript(self, text: str) -> None:
        # Stopp-Befehl auch waehrend des Sprechens/Verarbeitens auswerten.
        # Auch kurz NACH einem Barge-In: dort sind TTS/Agent bereits
        # gestoppt, der gesprochene "stop" trifft aber erst jetzt ein.
        recent_interrupt = (time.monotonic() - self._last_barge_in_ts) < 10.0
        if self._is_stop_command(text) and (
                recent_interrupt or self.tts.is_speaking()
                or self.agent.is_busy or self.voice.output_playing):
            # Auch den gesprochenen Stopp-Befehl im Protokoll zeigen.
            self._add_user_message(text)
            self._handle_stop_command(text)
            return
        # Offene Rueckfrage (ask_user): die gesprochene Antwort geht direkt
        # an den wartenden Durchlauf. Frueher landete sie in der Warteschlange
        # ("Spracheingabe wartet auf freien Agenten") und der Agent hing bis
        # zum 180-s-Timeout fest - die Anzeige oben blieb auf "denkt nach".
        try:
            from jarvis.tools import ask as ask_tools
            if ask_tools.is_open():
                self._clear_pending_voice()
                self._add_user_message(text)
                self.agent.submit(text, source="gui", origin="pc-stt")
                return
        except Exception:
            pass
        # Keine Inhaltspruefung: alles Gesprochene wird verarbeitet.
        # Ist Jarvis noch mit der letzten Antwort beschaeftigt, wird der
        # gesprochene Text NICHT mehr verworfen (wie am Handy): er wartet
        # kurz und wird verarbeitet, sobald Jarvis frei ist.
        if self.agent.is_busy or self._fastpath_busy:
            self._defer_voice_transcript(text)
            return
        self._add_user_message(text)
        self._fastpath_busy = True
        self.send_button.setEnabled(False)
        if self._is_clip_open_followup(text):
            self._run_instant_tool(("clip", {"action": "open"}), text)
            return
        # Timer/Erinnerung: komplett lokal, kein LLM
        tm = self._match_timer_fastpath(text)
        if tm:
            self._run_timer(tm[0], tm[1])
            return
        # Chat-Statistik: aus dem Tagesprotokoll
        if self._STATS_RE.search(text):
            self._run_stats()
            return
        # WLAN/Bluetooth lokal schalten (geht auch ohne Internet!)
        radio = self._match_radio_fastpath(text)
        if radio is not None:
            device, state = radio
            self._run_instant_tool(
                ("set_radio", {"device": device, "enabled": state}), text)
            return
        # Presets: "preset schlafen" / "zeig presets" -> sofort lokal
        preset_name = self._match_preset_fastpath(text)
        if preset_name is not None:
            self._run_preset_fastpath(preset_name)
            return
        # Schnellpfad: 3D-Viewer-Befehle direkt ausfuehren (zuverlaessiger
        # als die Tool-Calls des LLM). Schaltet das Wake-Word ueber
        # _finish_fastpath wieder scharf.
        # ACHTUNG: laeuft im Worker-Thread. show_model prueft 12 Ports
        # (je 1 s Timeout parallel), startet einen HTTP-Server und oeffnet
        # den Browser - im GUI-Thread friert das die Oberflaeche sekundenlang ein.
        fp = self._match_viewer_fastpath(text)
        if fp:
            action, arg = fp
            threading.Thread(target=self._viewer_work, args=(action, arg),
                             daemon=True, name="jarvis-fastpath-viewer").start()
            return
        # Schnellpfad: Discord-Stummschaltung
        dv = self._match_discord_voice_fastpath(text)
        if dv:
            def _discord_work():
                denial = self.registry.tier_denial(2, "gui")
                if denial is not None:
                    return False, denial, denial[:200]
                try:
                    from jarvis.tools.web_actions import discord_voice
                    ok, msg = discord_voice(dv)
                except Exception as exc:
                    ok, msg = False, f"Discord-Fehler: {exc}"
                return ok, msg, ("Erledigt." if ok else "Das hat nicht geklappt.")
            self._run_fastpath_async("jarvis-fastpath-discord", _discord_work)
            return
        # Schnellpfad: Browser-Suche
        sf = self._match_search_fastpath(text)
        if sf:
            site, query = sf
            def _search_work():
                try:
                    from jarvis.tools.web_actions import web_search
                    ok, msg = web_search(query, site)
                except Exception as exc:
                    ok, msg = False, f"Suchfehler: {exc}"
                speak = f"Ich suche nach {query}." if ok else msg
                return ok, msg, speak
            self._run_fastpath_async("jarvis-fastpath-search", _search_work)
            return
        # Schnellpfad: Clips/Screenshots oeffnen (Medal-Ordner)
        # ACHTUNG: open_media_at durchsucht rekursiv E:\\Medal\\Clips sowie
        # Desktop/Downloads/Bilder mit bis zu 4 s Deadline - im GUI-Thread
        # ein sichtbarer Freeze, deshalb im Worker-Thread.
        mf = self._match_media_fastpath(text)
        if mf:
            kategorie, zeitraum = mf
            def _media_work():
                try:
                    ok, msg = self._open_media_fastpath(kategorie, zeitraum)
                except Exception as exc:
                    ok, msg = False, f"Media-Fehler: {exc}"
                if ok:
                    speak = msg[:220]
                elif "gesperrt" in msg or "Jarvis-Rechte" in msg:
                    speak = msg[:220]
                else:
                    speak = "Das habe ich leider nicht gefunden."
                return ok, msg, speak
            self._run_fastpath_async("jarvis-fastpath-media", _media_work)
            return
        # Multitasking-Schnellpfad: Kettensaetze ohne LLM sofort ausfuehren
        chain = self._match_chain_fastpath(text)
        if chain:
            self._run_chain_fastpath(chain)
            return
        # Einzel-Schnellpfad: eindeutige Aktionen (schliessen, Medien,
        # Fenster) ohne LLM direkt ausfuehren -> spart 30+ s Wartezeit.
        try:
            from jarvis.ai.command_fallback import detect_command
            cmd = detect_command(text)
        except Exception:
            cmd = None
        if cmd and cmd[0] in self._INSTANT_TOOLS:
            # open_app nur bei klaren Programmnamen sofort ausfuehren;
            # Online-/Musik-/Mehrwort-Ziele lieber dem Modell ueberlassen.
            if cmd[0] == "open_app":
                tgt = str((cmd[1] or {}).get("name", "")).lower()
                if (self._MEDIA_ONLINE_RE.search(tgt)
                        or re.search(r"\b(song|musik|video|clip|bild|suche)\b", tgt)
                        or len(tgt.split()) > 4):
                    cmd = None
            if cmd:
                self._run_instant_tool(cmd, text)
                return
        # 6-s-Timer startet erst nach der vollstaendigen Antwort; das
        # Zuruecksetzen des Antwort-Events uebernimmt der VoiceController.
        self._fastpath_busy = False
        self.send_button.setEnabled(True)
        self._begin_turn()
        self.agent.submit(text, source="gui", origin="pc-stt")

    def _last_assistant_offered_clip_open(self) -> bool:
        """True, wenn die letzte Antwort das Oeffnen eines Clips angeboten hat."""
        history = getattr(self.agent, "history", []) or []
        for msg in reversed(history[-6:]):
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            content = msg.get("content")
            if not isinstance(content, str):
                continue
            text = content.strip()
            if not text or text.startswith("{"):
                continue
            low = text.lower()
            return ("clip" in low and any(
                w in low for w in ("\u00f6ffnen", "oeffnen", "offnen", "open",
                                   "zeigen", "\u00f6ffne")))
        return False

    def _is_clip_open_followup(self, text: str) -> bool:
        """"(Ey,) ja, oeffne den mal" nach der Clip-Rueckfrage -> Clip oeffnen."""
        t = (text or "").strip()
        if not t or len(t) > 80:
            return False
        if not (self._CLIP_OPEN_FOLLOWUP_RE.match(t)
                or self._CLIP_OPEN_YES_RE.match(t)):
            return False
        return self._last_assistant_offered_clip_open()

    def _on_voice_state(self, state: str) -> None:
        self._voice_state = state
        if state == "listening":
            # Erst eine echte Aufnahme beweist, dass das Mikrofon laeuft.
            # "standby" wird schon vor gate.start() gemeldet; ein dort
            # sterbender Thread wuerde sonst immer wieder nach 1 s starten.
            self._voice_restart_attempts = 0
        if state == "listening":
            self._cancel_stt_idle_unload()
            self._orb_flags["listening"] = True
            self._orb_flags["thinking"] = False
            # Kurz halten: die Status-Zeile oben wird gross geschrieben und
            # sonst abgeschnitten.
            self._set_status("\U0001f3a4 H\u00f6re zu \u2026")
        elif state == "transcribing":
            self._cancel_stt_idle_unload()
            self._orb_flags["thinking"] = True
            self._set_status("Transkribiere ...")
        elif state == "thinking":
            self._orb_flags["listening"] = False
            self._orb_flags["thinking"] = True
            self._set_status("Denke nach ...")
        elif state == "speaking":
            self._orb_flags["listening"] = False
            self._orb_flags["thinking"] = False
            self._orb_flags["speaking"] = True
            self._set_status("\U0001f50a Jarvis spricht ...")
        elif state == "standby":
            self._orb_flags["listening"] = False
            self._orb_flags["thinking"] = False
            self._base_status = "Standby \u2013 sag \u201eHey Jarvis\u201c."
            self._set_status(self._base_status)
            self._schedule_stt_idle_unload()
        else:
            self._orb_flags["listening"] = False
            self._orb_flags["thinking"] = False
            self._set_status(self._base_status)
            self._schedule_stt_idle_unload()
        self._update_orb_state()

    def _prewarm_local(self, reason: str = "") -> None:
        """Lokales Modell im Hintergrund vorladen (blockiert die Oberflaeche nicht).

        Wird ausgeloest, sobald absehbar ist, dass gleich gefragt wird:
        Wake-Word, Tippen in der Eingabe, Oeffnen der Web-Seite. So laeuft
        das Modell nicht dauerhaft, ist aber beim ersten Satz schon bereit.
        """
        if not bool(getattr(self.settings, "is_local_mode", False)):
            return
        now = time.time()
        if now - float(getattr(self, "_prewarm_ts", 0.0)) < 60.0:
            return
        self._prewarm_ts = now
        server = get_local_server(self.settings)
        if server.is_running():
            return

        def _work() -> None:
            # Zwischen Thread-Start und Laden kann auf API umgeschaltet
            # worden sein: dann darf der lokale Server nicht starten.
            if not bool(getattr(self.settings, "is_local_mode", False)):
                log.debug("Vorladen abgebrochen: API-Modus aktiv.")
                return
            log.info("Lokales Modell wird vorgeladen (%s).", reason or "Start")
            try:
                server.ensure_ready()
            except Exception as exc:
                log.warning("Vorladen fehlgeschlagen: %s", exc)
                return
            if not bool(getattr(self.settings, "is_local_mode", False)):
                # Waehrend des Ladens auf API umgeschaltet: Server wieder aus.
                try:
                    stop_local_server()
                except Exception:
                    log.debug("Stoppen nach Moduswechsel fehlgeschlagen",
                              exc_info=True)

        threading.Thread(target=_work, daemon=True,
                         name="jarvis-local-prewarm").start()

    def _on_typing_prewarm(self, _text: str = "") -> None:
        self._prewarm_local("Eingabe")

    def _on_wake_detected(self) -> None:
        # Modell schon im Hintergrund laden, waehrend der Nutzer spricht.
        self._prewarm_local("Wake-Word")
        # "Hey Jarvis" -> sichtbare Reaktion IM GIF: Boost + Ringe + Flash.
        try:
            self.orb.wake_pulse()
        except Exception:
            pass
        played = self.sound_player.play_file(self.settings.ack_sound_path)
        if not played:
            if self.settings.tts_enabled:
                self.tts.speak("Ja?")
        else:
            self.chat.add_system_message("\U0001f916 \u201eJa?\u201c")
        # Kein Zwischen-Zuhoeren: Mikrofon stumm, bis der Bestaetigungs-
        # sound (bzw. TTS-Fallback) vollstaendig fertig ist.
        self.voice.output_playing = True
        self.voice.suppress_input = True
        self._poll_ack_sound()
        self._set_status("\U0001f916 Ja? Ich h\u00f6re zu ...")
        # Liegt das Hauptfenster im Tray, ploppt das Mini-Widget unten rechts
        # auf - so sieht man am Rand der Taskleiste, dass Jarvis zuhoert.
        if not self.isVisible() and not getattr(self, "_headless", False):
            self._popup_quick_hud("\U0001f916 Ja? Ich h\u00f6re zu ...")

    def _poll_ack_sound(self) -> None:
        if self.sound_player.is_playing() or self.tts.is_speaking():
            QTimer.singleShot(100, self._poll_ack_sound)
            return
        self.voice.output_playing = False
        self.voice.suppress_input = False

    def _stop_web_audio(self) -> None:
        """Bricht auch die Sprachausgabe der Weboberflaeche ab.

        Die Tauri-/Handy-Oberflaeche spielt Antworten selbst ab; ein
        lokales tts.stop() erreicht die dort laufende Wiedergabe nicht.
        """
        bridge = getattr(self, "webbridge", None)
        if bridge is None:
            return
        try:
            bridge.stop_audio()
        except Exception:
            log.debug("Web-Audio-Stopp fehlgeschlagen", exc_info=True)

    def _on_barge_in(self) -> None:
        """Benutzer hat waehrend der Ausgabe gesprochen: sofort stoppen."""
        log.info("Barge-In: Audioausgabe gestoppt, Resttext verworfen")
        self._answer_pending = False
        self.agent.request_cancel()
        self.tts.stop()
        self._stop_web_audio()
        self.voice.answer_done_event.set()
        # Merken: folgender Transkript-Text ("stop") gehoert zu dieser
        # Unterbrechung und soll auch nach dem Stoppen noch erkannt werden.
        self._last_barge_in_ts = time.monotonic()
        # Oberflaeche sofort wieder auf "hoert zu" (nicht BEREIT/SPRICHT),
        # waehrend der VoiceController den Nachlauf aufnimmt.
        try:
            if self.voice.is_listening():
                self._voice_state = "listening"
                self._orb_flags["listening"] = True
                self._orb_flags["thinking"] = False
                self._orb_flags["speaking"] = False
                self._update_orb_state()
        except Exception:
            pass
        self.chat.add_system_message("\u270b Unterbrochen \u2013 ich h\u00f6re zu.")
        self._set_status("\U0001f3a4 H\u00f6re zu ...")

    def _on_voice_info(self, message: str) -> None:
        if not message:
            return
        self._set_status(message)
        if message.startswith("Lade") or message.startswith("Starte") or message.startswith("Neuronale"):
            self.chat.add_system_message(message)

    def _on_voice_error(self, message: str) -> None:
        self.chat.add_system_message(message, error=True)
        self._set_status("Fehler")
        self._reset_listen_buttons()
        if not self._voice_wanted:
            self.voice_toggle.setToolTip("Sprachsteuerung starten")

    def _reset_listen_buttons(self) -> None:
        # Der Mikrofonknopf ist immer nur eine Aktion. Der Dauer-Schalter
        # bleibt an, wenn der Nutzer ihn nicht selbst ausgeschaltet hat.
        self.mic_button.blockSignals(True)
        self.mic_button.setChecked(False)
        self.mic_button.blockSignals(False)
        if not self._voice_wanted:
            self.voice_toggle.blockSignals(True)
            self.voice_toggle.setChecked(False)
            self.voice_toggle.blockSignals(False)
            self.voice_toggle.setToolTip("Sprachsteuerung starten")
        else:
            # Der Wunsch bleibt an: Schalter sichtbar an lassen und neu
            # starten, auch wenn der Thread vorher schon endete.
            self.voice_toggle.blockSignals(True)
            self.voice_toggle.setChecked(True)
            self.voice_toggle.blockSignals(False)
            self.voice_toggle.setToolTip("Sprachsteuerung stoppen")
            self._schedule_voice_restart()
        self._sync_tray_voice()
        self._schedule_stt_idle_unload()
        if getattr(self, "_restart_voice_after_stop", False):
            self._restart_voice_after_stop = False
            QTimer.singleShot(250, self._restart_voice)
        if self._pending_whisper_change:
            self._pending_whisper_change = False
            self._apply_whisper_settings()

    # ------------------------------------------------------------------
    # TTS
    def _maybe_speak(self, text: str) -> None:
        if (getattr(self.settings, "satellite_suppress_local_tts", True)
                and getattr(self.agent, "last_source", "") == "satellite"):
            # Antwort wurde von einem Laptop-Satelliten angefordert und
            # dort gesprochen -> Haupt-PC schonen.
            QTimer.singleShot(0, self._signal_answer_done)
            return
        if (getattr(self, "_call_active", False)
                or getattr(self.agent, "last_source", "") == "call"):
            # Live-Anruf: Sprachausgabe laeuft zur Handy-App, kein PC-TTS.
            QTimer.singleShot(0, self._signal_answer_done)
            return
        if not self.settings.tts_enabled or not text.strip():
            QTimer.singleShot(0, self._signal_answer_done)
            return
        self.voice.set_spoken_text(text)
        if not self.tts.speak(text):
            # Nichts eingereiht (z.B. nur Emojis/Sonderzeichen): sonst
            # bliebe _answer_pending auf True und das Antwort-Fenster
            # des Voice-Controllers waere nie offen.
            QTimer.singleShot(0, self._signal_answer_done)

    def _on_speaking_changed(self, speaking: bool) -> None:
        self._orb_flags["speaking"] = bool(speaking)
        self._update_orb_state()
        if speaking:
            # Audioausgabe aktiv: Barge-In-VAD scharf schalten.
            self.voice.output_playing = True
            # Auch der Web-Status oben soll "spricht" anzeigen statt weiter
            # "verstehe ..." aus der Transkription stehen zu lassen.
            self._voice_state = "speaking"
            self._set_status("\U0001f50a Jarvis spricht ...")
        else:
            self.voice.output_playing = False
            self.voice.clear_spoken_text()
            # "spricht" nicht stehen lassen: sonst bliebe die Statuszeile oben
            # nach einer getippten Antwort fuer immer bei "SPRICHT ...".
            # Meldet der VoiceController bereits "listening" (Barge-In oder
            # Nachfrage nach der Antwort), darf das TTS-Ende das nicht auf
            # "Bereit" zuruecksetzen - sonst steht die Anzeige lange auf BEREIT.
            if self._voice_state != "listening":
                self._voice_state = ("standby" if self._voice_active() else "off")
            self._set_status(self._base_status)
            # Antwort vollstaendig abgespielt -> jetzt erst 6-s-Timer starten.
            self._signal_answer_done()
        # Das Gate-Mikrofon bleibt waehrend der Ausgabe offen (Barge-In).
        # suppress_input pausiert nur die Aufnahme-Loops, damit Jarvis nicht
        # seine eigene Antwort als neue Frage transkribiert.
        self.voice.suppress_input = bool(speaking)

    def _on_tts_error(self, message: str) -> None:
        if not self._tts_warned:
            self._tts_warned = True
            self.chat.add_system_message(message, error=True)
        self._signal_answer_done()

    def _on_tts_toggled(self, checked: bool) -> None:
        self.settings.tts_enabled = checked
        self.settings.save()
        self.tts_toggle.setToolTip("Vorlesen: An" if checked else "Vorlesen: Aus")
        if not checked:
            self.tts.stop()

    def _apply_runtime_setting(self, key: str, value) -> None:
        """Wendet eine ueber das set_setting-Tool geaenderte Einstellung live an."""
        try:
            if key == "tts_volume":
                self.tts.set_config(float(value), self.settings.tts_rate, self.settings.tts_voice_id)
            elif key == "tts_rate":
                self.tts.set_config(self.settings.tts_volume, int(value), self.settings.tts_voice_id)
            elif key == "tts_pitch":
                self.tts.set_pitch(int(value))
            elif key == "tts_warmth":
                self.tts.set_warmth(int(value))
            elif key == "tts_voice_id":
                self.tts.set_config(self.settings.tts_volume, self.settings.tts_rate, str(value))
            elif key == "tts_enabled":
                self.tts_toggle.blockSignals(True)
                self.tts_toggle.setChecked(bool(value))
                self.tts_toggle.blockSignals(False)
                self._on_tts_toggled(bool(value))
            elif key == "piper_voice":
                self._apply_piper_voice(str(value))
            elif key == "tts_engine":
                self.tts.set_engine(str(value))
                if str(value) == "kokoro":
                    threading.Thread(target=self._warmup_tts, daemon=True).start()
            elif key == "tts_edge_voice":
                self.tts.set_edge_voice(str(value))
            elif key == "kokoro_voice":
                self._apply_kokoro_voice(str(value))
            elif key == "idle_animation":
                self.orb.set_idle_animation(bool(value))
            elif key == "hud_enabled":
                self._set_hud_enabled(bool(value))
        except Exception as exc:
            log.warning("Live-Anwendung von %s fehlgeschlagen: %s", key, exc)

    def _apply_piper_voice(self, voice_name: str) -> None:
        try:
            from jarvis.tts.piper_voice import PiperTTS
            self.piper = PiperTTS(
                piper_dir(),
                voice_name=voice_name,
                allow_downloads=self.settings.allow_downloads,
            )
            self.tts.set_piper(self.piper)
            threading.Thread(target=self._warmup_tts, daemon=True).start()
        except Exception as exc:
            log.warning("Piper-Stimme konnte nicht gewechselt werden: %s", exc)

    def _apply_kokoro_voice(self, voice_name: str) -> None:
        try:
            if self.kokoro is not None:
                self.kokoro.allow_downloads = bool(self.settings.allow_downloads)
            self.tts.set_kokoro_voice(voice_name)
            self.tts.set_kokoro(self.kokoro)
        except Exception as exc:
            log.warning("Kokoro-Stimme konnte nicht gewechselt werden: %s", exc)

    def _apply_whisper_settings(self) -> None:
        try:
            old = getattr(self, "transcriber", None)
            self.transcriber = Transcriber(
                model_size=self.settings.whisper_model,
                device=self.settings.whisper_device,
                compute_type=self.settings.whisper_compute,
                allow_downloads=self.settings.allow_downloads,
                cpu_threads=4,
                **self._stt_cloud_kwargs(),
            )
            self.voice._transcriber = self.transcriber
            if old is not None and old is not self.transcriber:
                try:
                    old.unload()
                except Exception:
                    pass
            self._schedule_stt_idle_unload()
        except Exception as exc:
            log.warning("Whisper-Wechsel fehlgeschlagen: %s", exc)

    # ------------------------------------------------------------------
    def _set_status(self, text: str) -> None:
        if text in ("Bereit",):
            self._base_status = text
        self.stage.set_status(text)
        # Denkprozess-Fach: auch ohne Modell-Denktext sieht man so, was
        # Jarvis gerade tut (denkt nach, fuehrt ein Werkzeug aus, ...).
        if text and text not in ("Bereit",):
            try:
                self.stage.note_thought(text)
            except Exception:
                pass
        hud = getattr(self, "_quick_hud", None)
        if hud is not None:
            try:
                hud.set_status(text)
                hud.set_listening(self._voice_active())
                if hud.isVisible():
                    self._restart_hud_autohide()
            except Exception:
                pass

    # Statusfarbe je Orb-Zustand: eine Zeile, auf einen Blick lesbar.
    _STATUS_COLORS = {
        "listening": C_ACCENT_BRIGHT,
        "thinking": C_WARN,
        "speaking": C_OK,
        "idle": C_TEXT_DIM,
    }

    def _apply_status_color(self, state: str) -> None:
        self.stage.set_status_color(state)

    def _clear_conversation(self) -> None:
        self.agent.clear_history()
        self.chat.clear_chat()
        self.chat.add_jarvis_message("Verlauf gel\u00f6scht. Wie kann ich helfen?")

    # ------------------------------------------------------------------
    # Desktop-Bruecke fuer die Tauri-Oberflaeche
    def _on_desktop_command(self, command: str, payload=None) -> None:
        """Fuehrt Befehle der Tauri-UI thread-sicher im GUI-Thread aus."""
        try:
            if command == "set_mode":
                self._set_llm_mode(str(payload or ""))
            elif command == "clear_history":
                self._clear_conversation()
            elif command == "stop":
                if getattr(self.voice, "_manual_once", False):
                    # Laufende Einzelaufnahme aus Tray/Web wirklich abbrechen.
                    self.voice.stop_listening()
                self._handle_stop_command("stopp")
            elif command == "set_voice":
                self._set_desktop_voice(bool(payload))
            elif command == "listen_once":
                # "Jetzt zuhoeren" aus Tray/Web: dieselbe Aufnahme wie der
                # Mikrofonknopf, ohne den Dauerbetrieb zu beenden.
                self.voice.request_once()
            elif command == "apply_settings":
                self._apply_desktop_settings(dict(payload or {}))
        except Exception:
            log.exception("Desktop-Befehl %s fehlgeschlagen", command)

    def _set_desktop_voice(self, enabled: bool) -> None:
        """Schaltet die dauerhafte Sprachsteuerung aus Tray/Web."""
        self._voice_wanted = bool(enabled)
        if enabled:
            self.voice_toggle.blockSignals(True)
            self.voice_toggle.setChecked(True)
            self.voice_toggle.blockSignals(False)
            self.voice_toggle.setToolTip("Sprachsteuerung stoppen")
            self.voice.start_continuous()
        else:
            timer = getattr(self, "_voice_restart_timer", None)
            if timer is not None:
                timer.stop()
            self._voice_restart_attempts = 0
            self.voice_toggle.blockSignals(True)
            self.voice_toggle.setChecked(False)
            self.voice_toggle.blockSignals(False)
            self.voice_toggle.setToolTip("Sprachsteuerung starten")
            self.voice.stop_listening()
        self._sync_tray_voice()

    def _apply_desktop_settings(self, values: dict) -> None:
        """Uebernimmt Einstellungen aus der Tauri-UI ohne den Qt-Dialog."""
        forbidden = {"web_password", "telegram_bot_token", "satellite_token"}
        valid = set(getattr(self.settings, "__dataclass_fields__", {}))
        edited = {
            key: value for key, value in values.items()
            if key in valid and key not in forbidden
        }
        if "api_key" in edited and not str(edited.get("api_key") or "").strip():
            edited.pop("api_key")
        if not edited:
            return

        mode = edited.pop("llm_mode", None)
        if mode and str(mode) != self.settings.llm_mode:
            self._set_llm_mode(str(mode))

        # Nur echte Aenderungen zaehlen: Das Panel schickt beim Speichern
        # immer alle Felder mit, auch unveraenderte.
        wake_keys = (
            "wake_word_enabled", "wake_word", "wake_threshold",
            "mic_device_name", "mic_device_index",
        )
        wake_changed = any(
            key in edited and getattr(self.settings, key) != edited[key]
            for key in wake_keys
        )

        self.settings.update(**edited)
        self.settings.save()
        self._apply_stt_cloud_config()

        # Client/Registry nach Modell- oder API-Aenderungen neu aufbauen.
        self.client = self._make_client()
        self.agent.client = self.client
        setter = getattr(self.client, "set_cancel_event", None)
        if callable(setter) and getattr(self.agent, "_cancel", None) is not None:
            setter(self.agent._cancel)
        self.registry.settings = self.settings

        for key in edited:
            try:
                self._apply_runtime_setting(key, getattr(self.settings, key))
            except Exception:
                log.debug("Live-Anwendung von %s fehlgeschlagen", key, exc_info=True)

        if any(k in edited for k in (
                "whisper_model", "whisper_device", "whisper_compute",
                "allow_downloads")):
            if self.voice.is_listening():
                self._pending_whisper_change = True
            else:
                self._apply_whisper_settings()

        if wake_changed and self.voice.is_listening():
            # Der VoiceController liest diese Werte nur beim Start seines
            # Threads. Ohne Neustart wuerde ein geaendertes Wake-Word erst
            # beim naechsten Programmstart wirken.
            self._restart_voice_after_stop = True
            self.voice.stop_listening()

        if "autostart" in edited:
            if not set_autostart(bool(self.settings.autostart)):
                self.chat.add_system_message(
                    "Autostart konnte nicht gesetzt werden.", error=True)

        self._sync_mode_actions()
        self.chat.add_system_message("Einstellungen gespeichert.")
        self.run_connection_check()

    # ------------------------------------------------------------------
    def open_settings(self) -> None:
        # Erst beim Oeffnen laden: der Dialog zieht LM-Client, lokale
        # Serverlogik und Stimmlisten nach - rund eine Sekunde Importzeit,
        # die beim Start nichts bringt.
        from jarvis.gui.settings_dialog import SettingsDialog

        snapshot = {
            name: getattr(self.settings, name) for name in _DIALOG_SETTING_FIELDS
        }
        dialog = SettingsDialog(self.settings, self)
        if dialog.exec() != SettingsDialog.Accepted:
            return
        new_settings = dialog.result_settings
        autostart_changed = new_settings.autostart != self.settings.autostart
        engine_changed = new_settings.tts_engine != self.settings.tts_engine
        voice_changed = new_settings.piper_voice != self.settings.piper_voice
        edge_voice_changed = new_settings.tts_edge_voice != self.settings.tts_edge_voice
        kokoro_voice_changed = new_settings.kokoro_voice != self.settings.kokoro_voice
        downloads_changed = new_settings.allow_downloads != self.settings.allow_downloads
        whisper_changed = (
            new_settings.whisper_model != self.settings.whisper_model
            or new_settings.whisper_device != self.settings.whisper_device
            or new_settings.whisper_compute != self.settings.whisper_compute
            or downloads_changed
        )
        old_autostart = self.settings.autostart
        hud_changed = new_settings.hud_enabled != self.settings.hud_enabled
        idle_changed = new_settings.idle_animation != self.settings.idle_animation
        tts_enabled_changed = new_settings.tts_enabled != self.settings.tts_enabled
        edited = {
            name: getattr(new_settings, name)
            for name in _DIALOG_SETTING_FIELDS
            if getattr(new_settings, name) != snapshot[name]
        }
        self.settings.update(**edited)
        self.settings.save()
        self._apply_stt_cloud_config()

        self.client = self._make_client()
        self.agent.client = self.client
        # Neuer Client: das Abbruch-Flag neu verknuepfen, sonst waere ein
        # "stopp" waehrend einer Anfrage wirkungslos.
        setter = getattr(self.client, "set_cancel_event", None)
        if callable(setter) and getattr(self.agent, "_cancel", None) is not None:
            setter(self.agent._cancel)
        self._sync_mode_actions()
        self.registry.settings = self.settings
        self.ocr_reader.set_language(self.settings.ocr_language)
        self.tts.set_config(
            self.settings.tts_volume, self.settings.tts_rate, self.settings.tts_voice_id
        )
        self.tts.set_pitch(self.settings.tts_pitch)
        self.tts.set_warmth(self.settings.tts_warmth)
        if engine_changed:
            self.tts.set_engine(self.settings.tts_engine)
        if edge_voice_changed:
            self.tts.set_edge_voice(self.settings.tts_edge_voice)
        if kokoro_voice_changed or (downloads_changed and self.kokoro is not None):
            self._apply_kokoro_voice(self.settings.kokoro_voice)
        if (voice_changed or engine_changed) and self.settings.tts_engine == "piper":
            self.piper = PiperTTS(
                piper_dir(),
                voice_name=self.settings.piper_voice,
                allow_downloads=self.settings.allow_downloads,
            )
            self.tts.set_piper(self.piper)
            threading.Thread(target=self._warmup_tts, daemon=True).start()
        if engine_changed and self.settings.tts_engine == "kokoro":
            threading.Thread(target=self._warmup_tts, daemon=True).start()
        if tts_enabled_changed:
            self.tts_toggle.blockSignals(True)
            self.tts_toggle.setChecked(bool(self.settings.tts_enabled))
            self.tts_toggle.blockSignals(False)
            self.tts_toggle.setToolTip(
                "Vorlesen: An" if self.settings.tts_enabled else "Vorlesen: Aus")
            if not self.settings.tts_enabled:
                self.tts.stop()
        if idle_changed:
            self.orb.set_idle_animation(bool(self.settings.idle_animation))
        if whisper_changed:
            if self.voice.is_listening():
                self._pending_whisper_change = True
                self.chat.add_system_message(
                    "Whisper-Einstellungen werden \u00fcbernommen, sobald die "
                    "Sprachsteuerung endet.")
            else:
                self._apply_whisper_settings()
        if autostart_changed:
            ok = set_autostart(self.settings.autostart)
            if not ok:
                self.settings.autostart = old_autostart
                self.settings.save()
                self.chat.add_system_message(
                    "Autostart konnte nicht gesetzt werden (nur Windows).", error=True
                )
        if hud_changed:
            self._set_hud_enabled(self.settings.hud_enabled)
        if ("dynamic_bar_enabled" in edited
                or "dynamic_bar_hide_when_idle" in edited):
            self._apply_dynamic_bar_settings()
        if any(name in edited for name in (
                "resource_watch_enabled", "ram_warn_percent",
                "gpu_warn_temp", "resource_watch_interval")):
            # Neue Grenzen gelten sofort - der Guardian liest sie beim Start.
            self._start_guardian_watch()
        self.chat.add_system_message("Einstellungen gespeichert.")
        self.run_connection_check()

    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:
        # Wenn das Tray-Icon verfuegbar ist, beim X-Klick nur ins Tray
        # minimieren statt zu beenden. Beenden geht ueber das Tray-Menue.
        if self._should_minimize_to_tray():
            self.hide()
            event.ignore()
            return
        log.info("Jarvis wird beendet")
        # Shutdown-Markierung (JOB 11.14, F-02): kein neuer Fastpath-Timer
        # darf nach dem Shutdown-Start mehr angelegt/gestartet werden.
        self._closing = True
        self._shutdown_dynamic_bar()
        self._deregister_live_hooks()
        try:
            self.voice.stop_listening()
            self.voice.wait(2500)
        except Exception:
            pass
        try:
            self.tts.shutdown()
        except Exception:
            pass
        try:
            satellite = getattr(self, "satellite", None)
            if satellite is not None:
                satellite.shutdown()
        except Exception:
            pass
        # Alle Zusatzmodule schliessen - sonst bleiben Zombies zurueck
        # (z.B. das HUD als zweites Top-Level-Fenster haelt die App offen).
        try:
            self._set_hud_enabled(False)
        except Exception:
            pass
        try:
            from jarvis.tools.threed_viewer import close_viewer
            close_viewer()
        except Exception:
            pass
        try:
            from jarvis.tools.system_guardian import stop_guardian
            stop_guardian()
        except Exception:
            pass
        try:
            from jarvis.tools.focus_mode import get_focus_overheat_signal
            get_focus_overheat_signal().disconnect()
        except Exception:
            pass
        # Lokalen Modell-Server mitnehmen (kein Zombie im Hintergrund).
        try:
            stop_local_server()
        except Exception:
            pass
        event.accept()
        # Hartes Ende: verhindert Zombie-Prozesse durch nicht-daemonische
        # Hintergrund-Threads (Audio/Whisper/Guardian).
        os._exit(0)
