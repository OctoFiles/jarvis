"""Lokale Konfiguration von Jarvis.

Alle vom Programm erzeugten Dateien (Config, Logs, Screenshots, Workspace,
Modelle, Gedaechtnis) liegen gebündelt unter JARVIS_ROOT, damit alles
sortiert an einem Ort ist.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass, asdict, fields
from typing import Any

# Zentraler Stammordner: hierhin kommen ALLE Jarvis-Daten und -Modelle.
# - Wenn JARVIS_ROOT gesetzt ist, wird dieser genutzt.
# - Wenn als .exe (PyInstaller) ausgefuehrt: portabel neben der .exe
#   (Ordner "JarvisData"), damit man den Kram ueberallhin kopieren kann.
# - Sonst: der bisherige lokale Standardpfad.
def _resolve_root() -> str:
    env = os.environ.get("JARVIS_ROOT")
    if env:
        return env
    # Als .exe (PyInstaller): portabel neben der .exe.
    if getattr(sys, "frozen", False):
        return os.path.join(os.path.dirname(sys.executable), "JarvisData")
    # Dev: portabel neben dem Projekt.
    project = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(project, "JarvisData")


JARVIS_ROOT = _resolve_root()


def jarvis_root() -> str:
    os.makedirs(JARVIS_ROOT, exist_ok=True)
    return JARVIS_ROOT


def data_dir() -> str:
    path = os.path.join(jarvis_root(), "data")
    os.makedirs(path, exist_ok=True)
    return path


def app_data_dir() -> str:  # Kompatibilitäts-Alias -> data/
    return data_dir()


def logs_dir() -> str:
    path = os.path.join(jarvis_root(), "logs")
    os.makedirs(path, exist_ok=True)
    return path


def screenshots_dir() -> str:
    path = os.path.join(jarvis_root(), "screenshots")
    os.makedirs(path, exist_ok=True)
    return path


def workspace_dir() -> str:
    path = os.path.join(jarvis_root(), "workspace")
    os.makedirs(path, exist_ok=True)
    return path


def models_dir() -> str:
    path = os.path.join(jarvis_root(), "models")
    os.makedirs(path, exist_ok=True)
    return path


def piper_dir() -> str:
    path = os.path.join(models_dir(), "piper")
    os.makedirs(path, exist_ok=True)
    return path


def wakeword_dir() -> str:
    path = os.path.join(models_dir(), "wakeword")
    os.makedirs(path, exist_ok=True)
    return path


def kokoro_dir() -> str:
    path = os.path.join(models_dir(), "kokoro")
    os.makedirs(path, exist_ok=True)
    return path


# Medal-Aufnahmen (Clips/Thumbnails). Standard ist ein Unterordner von
# JarvisData; wer die Clips woanders liegen hat, setzt JARVIS_MEDAL_ROOT.
MEDAL_ROOT = (
    os.environ.get("JARVIS_MEDAL_ROOT", "").strip()
    or os.path.join(JARVIS_ROOT, "Medal")
)


def medal_clips_dir() -> str:
    return os.path.join(MEDAL_ROOT, "Clips")


def medal_thumbnails_dir() -> str:
    return os.path.join(MEDAL_ROOT, "Thumbnails")


def medal_available() -> bool:
    """True, wenn der konfigurierte Medal-Ordner existiert."""
    return os.path.isdir(MEDAL_ROOT)


def config_path() -> str:
    return os.path.join(data_dir(), "config.json")


@dataclass
class Settings:
    server_host: str = "localhost"
    server_port: int = 1234
    model_name: str = ""
    temperature: float = 0.35
    max_tokens: int = 1024
    request_timeout: int = 180

    # Job 5.1 (AP 5.1): konfigurierbare Parameter fuer die rekursive
    # Dateisuche (Ergebnislimit + Zeitlimit pro Suchlauf).
    search_max_results: int = 60
    search_max_seconds: float = 8.0

    # Cloud-Provider (OpenAI-kompatible Chat-Completions-API):
    # leer = lokales LM Studio ueber server_host/server_port.
    # Beispiel Zen:   api_base_url="https://opencode.ai/zen/v1",
    #                 model_name="big-pickle"
    # Beispiel OpenRouter: api_base_url="https://openrouter.ai/api/v1",
    #                 model_name="stealth/ox-alpha"
    api_base_url: str = ""
    api_key: str = ""

    # Betriebsart: "api" = Cloud/API (api_base_url + api_key),
    # "local" = eigenes Modell auf diesem PC (llama.cpp-Server, wird nur
    # bei Bedarf gestartet und nach der Ruhezeit wieder beendet).
    llm_mode: str = "api"
    local_models_dir: str = ""       # leer = <JarvisData>/models/llm
    local_model_file: str = ""       # Pfad der gewaehlten .gguf-Datei
    local_runtime_dir: str = ""      # leer = <JarvisData>/llama
    local_port: int = 1234
    local_ctx: int = 8192            # Kontextgroesse (Tokens)
    local_gpu_layers: int = 99       # 99 = alle Schichten auf die GPU
    # Ruhezeit bis der lokale Server beendet wird (Minuten, 0 = nie).
    # Beendet = keine GPU-Last, kein VRAM-Verbrauch, kein Strom.
    local_idle_minutes: int = 10

    # Bild-Modell (Vision) im lokalen Betrieb: eigenes kleines VL-Modell auf
    # einem zweiten Port. So bleiben Werkzeuge beim Textmodell und Bilder
    # beantwortet das Vision-Modell. Leer = kleinstes Modell mit mmproj.
    local_vision_model_file: str = ""
    local_vision_port: int = 1235
    local_vision_ctx: int = 4096
    local_vision_idle_minutes: int = 5

    # Fallback-Modelle fuer Cloud-Freigrenzen (Google Free-Tier u.a. 20/Tag
    # pro Modell): Wenn ein Modell 429 (Tageslimit) liefert, wird automatisch
    # auf das naechste Modell in dieser Liste umgeschaltet. Kommagetrennt.
    model_fallbacks: str = ""

    # Separates Vision-Modell (Bild-Analyse/Foto-Lens). Wenn leer, wird
    # model_name auch fuer Bilder genutzt - aber nicht jedes Modell kann
    # Bilder sehen (z.B. gpt-oss nur Text). Beispiel Groq: "qwen/qwen3.6-27b".
    vision_model: str = ""

    # Reasoning-Tiefe fuer Reasoning-Modelle (Qwen3, DeepSeek ...):
    # 'low' = schnell (empfohlen fuer Sprachassistent), 'medium'/'high' = mehr
    # Denkzeit. Leer = Modell-Default (bei Qwen3.8-27B:free 'xhigh', sehr langsam).
    reasoning_effort: str = "low"

    whisper_model: str = "small"
    # "auto" = erst Grafikkarte probieren, sonst CPU (siehe Transcriber).
    whisper_device: str = "auto"
    whisper_compute: str = "float32"
    stt_language: str = "de"
    # Spracherkennung: "auto" = Gemini, wenn ein API-Key gesetzt ist, sonst
    # lokales Whisper. "gemini"/"local" erzwingen den jeweiligen Weg.
    # Gemini versteht auch laengere Rede und Gesang, Whisper 'small' nicht.
    stt_engine: str = "auto"
    stt_model: str = "gemini-3.5-flash-lite"
    # Ruhezeit, bis eine Aeusserung als fertig gilt (Sekunden). Beim Sprechen
    # entstehen Pausen ("ich moechte ... aeh ... die Datei oeffnen"); 1,2 s
    # haben solche Saetze mitten im Satz abgeschnitten.
    silence_after_speech: float = 2.6

    allow_downloads: bool = False

    tts_enabled: bool = True
    # "piper" | "edge" (natuerlich, Internet) | "kokoro" (deutsche
    # Kokoro-Neuralstimme, offline) | "sapi"
    tts_engine: str = "piper"
    tts_volume: float = 0.9
    tts_rate: int = 185
    # Tonhoehe in Halbtoenen (-6 = deutlich tiefer, +6 = hoeher). Wirkt auf
    # jede Engine, weil die fertige WAV danach per ffmpeg angepasst wird.
    tts_pitch: int = 0
    # Klangwaerme 0..100: hebt die Grundtoene an und nimmt harte Hoehen
    # zurueck - die Stimme klingt weicher/waermer statt kalt und technisch.
    tts_warmth: int = 50
    tts_voice_id: str = ""
    piper_voice: str = "de_DE-thorsten-medium"
    tts_edge_voice: str = "de-DE-ConradNeural"
    kokoro_voice: str = "martin"

    ocr_language: str = "deu+eng"

    wake_word_enabled: bool = True
    wake_word: str = "jarvis"
    wake_threshold: float = 0.5
    ack_sound_path: str = ""
    # Waehrend Jarvis spricht weiter zuhoeren: normale Sprache unterbricht die
    # Ausgabe (Barge-In), ohne dass "Hey Jarvis" noetig ist.
    barge_in_enabled: bool = True

    language: str = "de"
    mic_device_index: int = -1
    # Windows nummeriert Audiogeraete staendig neu - der Name ist die
    # verlaessliche Referenz auf das zuletzt funktionierende Mikrofon.
    mic_device_name: str = ""
    require_confirmation: bool = True
    autostart: bool = False
    auto_listen_on_start: bool = True
    idle_animation: bool = True
    hud_enabled: bool = True

    # Dynamic Bar: animierte Statuskapsel am oberen Bildschirmrand. Sie zeigt
    # echte Signale (Zuhoeren, Denken, Sprechen, Werkzeug-Ergebnisse,
    # Systemlautstaerke, lokale Musik) und ist klick-durchlaessig.
    dynamic_bar_enabled: bool = True
    # Nach der letzten Aktion automatisch ausblenden (Standard: 10 s).
    dynamic_bar_hide_when_idle: bool = True
    dynamic_bar_idle_timeout_seconds: int = 10

    # Taskbar-Widget: Klick auf das Tray-Symbol oeffnet ein kleines HUD
    # (Status + schnelle Spracheingabe) statt des ganzen Hauptfensters, und
    # das X schliesst nur ins Tray. Aus = X beendet Jarvis wirklich.
    widget_mode: bool = True

    # Deckkraft des Hauptfensters in Prozent (25..100). 100 = voll sichtbar,
    # kleinere Werte lassen den Desktop durchscheinen. Wird ueber das
    # Tray-Menue gesetzt und bleibt gespeichert.
    window_opacity: int = 100

    # Hintergrund-Waechter: RAM-Auslastung und Temperaturen im Blick behalten
    # und einmal pro Ueberschreitung kurz warnen (Sprache + Tray-Hinweis).
    resource_watch_enabled: bool = True
    resource_watch_interval: int = 60   # Sekunden zwischen zwei Messungen
    # 95 statt 90: mit LM Studio + Chrome im Hintergrund liegen viele Rechner
    # dauerhaft bei 90 % - eine Warnung dort waere Dauerbetrieb.
    ram_warn_percent: int = 95          # ab wann vor vollem RAM gewarnt wird
    gpu_warn_temp: int = 83             # ab wann vor heisser GPU gewarnt wird
    # 300 s waren hier der Default: bei unbestatigter Aktion blieb der Agent
    # 5 Minuten blockiert und parkte jede weitere Eingabe in _pending_text.
    # 90 s reichen zum Lesen des Dialogs und kosten bei einem Klick daneben
    # oder einem Weggehen nicht mehr 5 Minuten.
    confirm_timeout: int = 90
    history_limit: int = 8
    max_tool_steps: int = 6
    show_reasoning: bool = False  # Denkprozess-Panel (CoT) sichtbar
    shutdown_delay_min: int = 0  # Standard-Verzoegerung (Min) fuer Herunterfahren/Neustart (0 = sofort)

    # Telegram-Bridge: Jarvis auch vom Handy steuern.
    # telegram_allowed_user_ids: leer = jeder; sonst kommagetrennte Telegram-IDs.
    # Token von @BotFather holen: /newbot
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_allowed_user_ids: str = ""

    # Rechte-Stufen fuer entfernte Quellen (Job 4.2, Freigabe 31.10.2026):
    # Hoechste Stufe, die eine Quelle erreich darf. 1 = nur lesen (Standard
    # aller Entfernten Quellen); 2 = "veraendernd" zusaetzlich erlaubt, aber
    # NUR nach ausdruecklicher Bestaetigung jeder konkreten Aktion.
    # Stufe 3 (zerstoerend/systemkritisch) ist immer PC-only und wird von
    # diesen Werten NICHT aufgewertet (Enforcement in registry.execute).
    remote_web_max_tier: int = 1
    remote_telegram_max_tier: int = 1
    remote_satellite_max_tier: int = 1

    # Web-Chat-Bridge: mobile Chat-Seite (via Tailscale/Netzwerk von ueberall).
    # web_password: leer = keine Anmeldung noetig.
    web_enabled: bool = False
    web_port: int = 8537
    web_password: str = ""
    web_https: bool = False  # HTTPS + self-signed Zertifikat (fuer Mikrofon-Aufnahme noetig)
    web_cert_san: str = ""  # Zusaetzliche IPs/Hostnamen im Zertifikat (z.B. Tailscale-IP), Komma-getrennt
    web_wol_hosts: str = ""  # Wake-on-Lan-Ziele: "Name=AA:BB:CC:DD:EE:FF,Name2=11:22:33:44:55:66" (Komma-getrennt)
    web_tts: bool = True

    # Satelliten-Server (Laptop als Remote-Mikrofon/Lautsprecher).
    # Der Haupt-PC rechnet (Whisper, LLM, Tools), der Laptop ist nur
    # Ein-/Ausgabestation. Client: jarvis/net/client/satellite_client.py
    satellite_enabled: bool = False
    satellite_host: str = "0.0.0.0"
    satellite_port: int = 8542
    satellite_token: str = ""          # leer = keine Authentifizierung (nur privates Netz!)
    satellite_tts: bool = True         # TTS-Audio an den Laptop senden
    # Kein lokales Vorlesen auf dem Haupt-PC, wenn die Antwort von einem
    # Satelliten-Client angefordert wurde (schont den Haupt-PC).
    satellite_suppress_local_tts: bool = True

    # Performance:
    # Token-Streaming: Antwort erscheint/sprich sofort, nicht erst nach der
    # vollstaendigen Generierung. tts_stream = saetze schon waehrend der
    # Generierung vorlesen.
    stream_enabled: bool = True
    tts_stream: bool = True
    # Dynamische Tool-Auswahl: nur die zur Anfrage passenden Tools (+ Kern-Tools)
    # in den System-Prompt -> kleinerer Kontext, schnellere erste Antwort.
    tool_filter_enabled: bool = True

    @classmethod
    def load(cls) -> "Settings":
        settings = cls()
        # Einmalige Migration: vorhandene Config aus %APPDATA%/Jarvis uebernehmen.
        old_path = os.path.join(
            os.environ.get("APPDATA") or os.path.expanduser("~"), "Jarvis", "config.json"
        )
        if not os.path.isfile(config_path()) and os.path.isfile(old_path):
            try:
                shutil.copy(old_path, config_path())
            except OSError:
                pass
        try:
            with open(config_path(), "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return settings
        except Exception as exc:
            # Kaputte Config NICHT still durch Defaults ersetzen: sonst
            # ueberschreibt das naechste save() den Fehler und api_key/
            # web_password sind dauerhaft weg. Backup anlegen und hart melden.
            try:
                shutil.copy(config_path(), config_path() + ".corrupt")
            except OSError:
                pass
            import logging
            logging.getLogger(__name__).error(
                "config.json defekt (%s) - Defaults geladen, Backup: %s.corrupt",
                exc, config_path(),
            )
            return settings
        valid = {f.name for f in fields(cls)}
        if isinstance(data, dict):
            for key, value in data.items():
                if key not in valid or value is None:
                    continue
                try:
                    current = getattr(settings, key)
                    if isinstance(current, bool):
                        if isinstance(value, str):
                            value = value.strip().lower() in ("1", "true", "yes", "ja", "an")
                        else:
                            value = bool(value)
                    elif isinstance(current, int) and not isinstance(current, bool):
                        value = int(value)
                    elif isinstance(current, float):
                        value = float(value)
                    elif isinstance(current, str) and not isinstance(value, str):
                        value = str(value)
                    setattr(settings, key, value)
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning(
                        "Config-Key %s ignoriert (unerwarteter Wert: %r)", key, value
                    )
        return settings

    def save(self) -> None:
        # Tests patchen Settings.load(), damit Jarvis nicht mithoert, und bauen
        # dann ein echtes MainWindow. Ohne diese Sperre schrieb der Start-Save
        # die Testwerte in die echte config.json (auto_listen_on_start,
        # resource_watch_enabled ...).
        if os.environ.get("JARVIS_NO_CONFIG_WRITE"):
            return
        # Atomar schreiben: erst in .tmp, dann per os.replace umbenennen.
        # Ein Abbruch/Parallelschreiben kann die Config sonst abschneiden
        # (siehe .corrupt-Handling in load()).
        path = config_path()
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(asdict(self), fh, indent=2, ensure_ascii=False)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass

    @property
    def is_local_mode(self) -> bool:
        return (self.llm_mode or "").strip().lower() == "local"

    @property
    def base_url(self) -> str:
        if self.is_local_mode:
            # Der lokale Server laeuft immer auf diesem Rechner.
            return f"http://127.0.0.1:{int(self.local_port)}/v1"
        custom = (self.api_base_url or "").strip()
        if custom:
            return custom.rstrip("/")
        host = self.server_host.strip() or "localhost"
        return f"http://{host}:{int(self.server_port)}/v1"

    def update(self, **kwargs: Any) -> None:
        valid = {f.name for f in fields(self)}
        for key, value in kwargs.items():
            if key in valid:
                setattr(self, key, value)
