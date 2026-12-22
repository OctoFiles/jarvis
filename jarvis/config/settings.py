"""Lokale Konfiguration von Jarvis.

Alle vom Programm erzeugten Dateien (Config, Logs, Screenshots, Workspace,
Modelle, Gedaechtnis) liegen gebündelt unter JARVIS_ROOT, damit alles
sortiert an einem Ort ist.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import sys
from dataclasses import dataclass, asdict, fields
from typing import Any

from jarvis import code_backup
from jarvis.permissions import normalize_tier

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

# Google/Gemini: Die native API liegt unter /v1beta/models/<modell>:generateContent,
# die OpenAI-kompatible Schnittstelle (die Jarvis spricht) unter /v1beta/openai.
# Eingetragen wird fast immer die native URL - dann landet jede Anfrage auf
# /v1beta/chat/completions und die API antwortet mit 401/404, obwohl Key und URL
# gueltig sind. Darum hier auf den OpenAI-Pfad normalisieren.
GOOGLE_HOST = "generativelanguage.googleapis.com"
# Modell, das die Gemini-API im OpenAI-kompatiblen Modus sicher anbietet
# (gemini-2.5-flash ist fuer neue Konten gesperrt).
GOOGLE_DEFAULT_MODEL = "gemini-3.5-flash-lite"


def normalize_api_base(url: str) -> str:
    """Bringt eine API-URL in die Form, die der OpenAI-kompatible Client braucht."""
    base = str(url or "").strip().rstrip("/")
    if not base:
        return base
    low = base.lower()
    for suffix in ("/chat/completions", "/completions"):
        if low.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
            low = base.lower()
            break
    if GOOGLE_HOST in low and "/openai" not in low:
        for marker in ("/v1beta", "/v1"):
            idx = low.find(marker)
            if idx >= 0:
                base = base[: idx + len(marker)]
                break
        base = base.rstrip("/") + "/openai"
    return base


def default_model_for(url: str) -> str:
    """Modell-Vorschlag, wenn keins eingetragen ist (nur fuer Gemini bekannt)."""
    if GOOGLE_HOST in str(url or "").lower():
        return GOOGLE_DEFAULT_MODEL
    return ""


# Erlaubte Werte fuer Auswahl-Felder. Unbekannte/leere Werte fallen auf den
# Default zurueck, statt spaeter in Client/Server/Transcriber zu crashen.
_LLM_MODES = ("api", "local")
_STT_ENGINES = ("auto", "gemini", "local")
_WHISPER_DEVICES = ("auto", "cuda", "cpu")
_WHISPER_COMPUTE_TYPES = (
    "auto", "default", "int8", "int8_float32", "int8_float16",
    "int8_bfloat16", "int16", "float16", "bfloat16", "float32",
)
_LOCAL_THINKING = ("auto", "on", "off")
_REASONING_EFFORTS = ("", "none", "minimal", "low", "medium", "high", "xhigh")

# Wird nach der Klassendefinition befuellt; so bleiben Defaults an einer Stelle.
_SETTINGS_DEFAULTS: dict[str, Any] = {}


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "ja", "an", "on"):
            return True
        if text in ("0", "false", "no", "nein", "aus", "off", ""):
            return False
    return default


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value) if math.isfinite(value) else default
        text = str(value).strip().replace("_", "")
        if not text:
            return default
        try:
            return int(text)
        except ValueError:
            number = float(text)
            return int(number) if math.isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _as_float(value: Any, default: float) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _as_choice(value: Any, allowed: tuple[str, ...], default: str) -> str:
    text = str(value if value is not None else "").strip().lower()
    return text if text in allowed else str(default).strip().lower()


def _normalize_model_fallbacks(value: Any) -> str:
    """Macht aus Liste oder Komma-/Semikolon-Text eine saubere, eindeutige Liste."""
    if isinstance(value, (list, tuple, set)):
        parts = [str(item) for item in value]
    else:
        parts = str(value or "").replace(";", ",").replace("\n", ",").split(",")
    result: list[str] = []
    seen: set[str] = set()
    for part in parts:
        name = part.strip()
        key = name.lower()
        if not name or key in seen:
            continue
        seen.add(key)
        result.append(name)
    return ",".join(result)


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


# API-Zugaenge aus der Config, die mit dem Projekt wandern sollen. Weitere
# Felder (Mikrofon, Fenster, ...) bleiben maschinenspezifisch.
CONFIG_BACKUP_FIELDS = ("api_key", "api_base_url", "model_name",
                        "model_fallbacks", "vision_model")


def _config_backup_path() -> str:
    return code_backup.backup_path("config_backup.json")


def _config_backup_active() -> bool:
    return code_backup.active(data_dir())


def _apply_config_backup(settings: "Settings") -> None:
    """Fehlende API-Zugaenge aus der mitwandernden Sicherung ergaenzen."""
    if not _config_backup_active():
        return
    saved = code_backup.read(_config_backup_path())
    if not saved:
        return
    for name in CONFIG_BACKUP_FIELDS:
        current = str(getattr(settings, name, "") or "").strip()
        value = str(saved.get(name) or "").strip()
        if not current and value:
            setattr(settings, name, value)


def _write_config_backup(settings: "Settings") -> None:
    """Spiegelt die API-Zugaenge der Config in jarvis/config_backup.json."""
    if not _config_backup_active():
        return
    path = _config_backup_path()
    saved = code_backup.read(path)
    new = dict(saved)
    changed = False
    for name in CONFIG_BACKUP_FIELDS:
        value = str(getattr(settings, name, "") or "").strip()
        if value:
            if new.get(name) != value:
                new[name] = value
                changed = True
        elif name in new:
            new.pop(name, None)
            changed = True
    if changed or (new and not os.path.isfile(path)):
        code_backup.write(path, new, sort_keys=True)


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
    # 3 statt 10: das Modell bleibt nach einer Frage nicht mehr minutenlang
    # im VRAM/am Power-Limit, obwohl niemand fragt.
    local_idle_minutes: int = 3
    # CPU-Threads begrenzen: 2 Kerne bleiben fuer Desktop/Spiele frei.
    # Wird zur Laufzeit auf hoechstens die Haelfte der Kerne (max. 4) gedeckelt
    # (siehe local_server.effective_threads), damit die CPU nicht voll auslastet.
    local_threads: int = 3
    # Denkmodus: "auto" = nur knifflige Wissensfragen ohne Werkzeug,
    # "on" = immer, "off" = nie (schnellste Antworten).
    local_thinking: str = "auto"
    # Obergrenze fuer Denk-Tokens, wenn Thinking aktiv ist.
    local_reasoning_budget: int = 512
    # Gaming-Schutz: nicht starten bei knappem VRAM und VRAM freigeben,
    # sobald ein anderes Programm (Spiel) die GPU belastet.
    local_gaming_guard: bool = True

    # Bild-Modell (Vision) im lokalen Betrieb: eigenes kleines VL-Modell auf
    # einem zweiten Port. So bleiben Werkzeuge beim Textmodell und Bilder
    # beantwortet das Vision-Modell. Leer = kleinstes Modell mit mmproj.
    local_vision_model_file: str = ""
    local_vision_port: int = 1235
    local_vision_ctx: int = 4096
    local_vision_idle_minutes: int = 2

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
    tts_pitch: int = -2
    # Klangwaerme 0..100: hebt die Grundtoene an und nimmt harte Hoehen
    # zurueck - die Stimme klingt weicher/waermer statt kalt und technisch.
    tts_warmth: int = 70
    tts_voice_id: str = ""
    piper_voice: str = "de_DE-thorsten-medium"
    # Jarvis-Stimme: warmes Florian (Edge) statt des alten Conrad-Standards.
    tts_edge_voice: str = "de-DE-FlorianMultilingualNeural"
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
    # Standard: keine Rueckfrage - Jarvis darf ohne Unterbrechung arbeiten.
    # Einschaltbar in den Einstellungen ('Vor Aktionen nachfragen').
    require_confirmation: bool = False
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

    # Globale Rechte-Stufe fuer ALLE Quellen (gui, call, web, telegram,
    # satellite): 1 = nur lesen, 2 = aendern, 3 = alles (volle Rechte).
    # Sie ist eine harte Obergrenze; eine Bestaetigung hebt sie nicht auf.
    permission_max_tier: int = 3

    # Zusaetzliche Rechte-Obergrenzen fuer entfernte Quellen (Handy/Web,
    # Telegram, Satellit): 1 = nur lesen; 2 = "aendern"; 3 = "alles".
    # Wirksam ist immer der kleinere Wert aus globaler und Remote-Stufe.
    remote_web_max_tier: int = 3
    remote_telegram_max_tier: int = 3
    remote_satellite_max_tier: int = 3

    # Web-Chat-Bridge: mobile Chat-Seite (via Tailscale/Netzwerk von ueberall).
    # web_password: leer = keine Anmeldung noetig.
    web_enabled: bool = False
    web_port: int = 8537
    web_password: str = ""
    web_https: bool = False  # HTTPS + self-signed Zertifikat (fuer Mikrofon-Aufnahme noetig)
    web_cert_san: str = ""  # Zusaetzliche IPs/Hostnamen im Zertifikat (z.B. Tailscale-IP), Komma-getrennt
    web_wol_hosts: str = ""  # Wake-on-Lan-Ziele: "Name=AA:BB:CC:DD:EE:FF,Name2=11:22:33:44:55:66" (Komma-getrennt)
    web_tts: bool = True

    # Anrufe von Jarvis auf dem Handy (Jarvis-App muss dafuer offen sein).
    # call_auto_enabled: Jarvis darf bei wichtigen Problemen selbst anrufen.
    # call_auto_silent: Anruf nur anzeigen, kein Klingelton.
    # call_auto_cooldown_minutes: Mindestabstand zwischen automatischen Anrufen.
    call_auto_enabled: bool = True
    call_auto_silent: bool = False
    call_auto_cooldown_minutes: int = 15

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

    def __post_init__(self) -> None:
        self.normalize()

    def normalize(self) -> "Settings":
        """Erzwingt gueltige Typen/Werte - auch bei handgeschriebener Config."""
        defaults = _SETTINGS_DEFAULTS or {
            f.name: f.default for f in fields(type(self))
        }
        for f in fields(type(self)):
            default = defaults.get(f.name, f.default)
            current = getattr(self, f.name, default)
            if isinstance(default, bool):
                setattr(self, f.name, _as_bool(current, bool(default)))
            elif isinstance(default, int):
                setattr(self, f.name, _as_int(current, int(default)))
            elif isinstance(default, float):
                setattr(self, f.name, _as_float(current, float(default)))
            elif isinstance(default, str):
                if f.name == "model_fallbacks":
                    setattr(self, f.name, _normalize_model_fallbacks(current))
                elif current is None:
                    setattr(self, f.name, default)
                elif isinstance(current, str):
                    setattr(self, f.name, current.strip())
                else:
                    setattr(self, f.name, str(current).strip())
        # Auswahl-Felder
        self.llm_mode = _as_choice(
            self.llm_mode, _LLM_MODES, defaults.get("llm_mode", "api"))
        engine = str(self.stt_engine or "").strip().lower()
        if engine in ("whisper", "off"):
            engine = "local"
        if engine not in _STT_ENGINES:
            engine = str(defaults.get("stt_engine", "auto")).strip().lower()
            if engine not in _STT_ENGINES:
                engine = "auto"
        self.stt_engine = engine
        self.whisper_device = _as_choice(
            self.whisper_device, _WHISPER_DEVICES,
            defaults.get("whisper_device", "auto"))
        self.whisper_compute = _as_choice(
            self.whisper_compute, _WHISPER_COMPUTE_TYPES,
            defaults.get("whisper_compute", "float32"))
        self.local_thinking = _as_choice(
            self.local_thinking, _LOCAL_THINKING,
            defaults.get("local_thinking", "auto"))
        self.reasoning_effort = _as_choice(
            self.reasoning_effort, _REASONING_EFFORTS,
            defaults.get("reasoning_effort", "low"))
        if not self.whisper_model:
            self.whisper_model = str(defaults.get("whisper_model", "small"))
        if not self.stt_model:
            self.stt_model = str(defaults.get("stt_model", "gemini-3.5-flash-lite"))
        if not self.stt_language:
            self.stt_language = str(defaults.get("stt_language", "de"))
        if not self.wake_word:
            self.wake_word = str(defaults.get("wake_word", "jarvis"))
        if not self.server_host:
            self.server_host = str(defaults.get("server_host", "localhost"))
        # API-Felder: sauber getrimmt, Gemini-URL auf den OpenAI-Pfad bringen.
        self.api_key = str(self.api_key or "").strip()
        self.api_base_url = normalize_api_base(str(self.api_base_url or ""))
        self.model_name = str(self.model_name or "").strip()
        # Zahlenbereiche begrenzen (0/negative/absurde Werte nicht zulassen).
        for name, lo, hi in (
            ("server_port", 1, 65535),
            ("local_port", 1024, 65535),
            ("local_vision_port", 1024, 65535),
            ("web_port", 1024, 65535),
            ("satellite_port", 1024, 65535),
            ("max_tokens", 1, 262144),
            ("request_timeout", 1, 3600),
            ("search_max_results", 1, 1000),
            ("search_max_seconds", 0.5, 120.0),
            ("temperature", 0.0, 2.0),
            ("local_ctx", 256, 1048576),
            ("local_gpu_layers", 0, 999),
            ("local_idle_minutes", 0, 240),
            ("local_threads", 1, 64),
            ("local_reasoning_budget", 0, 32768),
            ("local_vision_ctx", 256, 1048576),
            ("local_vision_idle_minutes", 0, 240),
            ("tts_volume", 0.0, 1.0),
            ("wake_threshold", 0.0, 1.0),
            ("silence_after_speech", 0.2, 10.0),
            ("window_opacity", 25, 100),
            ("confirm_timeout", 5, 3600),
            ("history_limit", 0, 100),
            ("max_tool_steps", 1, 50),
            ("dynamic_bar_idle_timeout_seconds", 1, 3600),
            ("call_auto_cooldown_minutes", 0, 240),
        ):
            value = getattr(self, name, None)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                setattr(self, name, max(lo, min(hi, value)))
        # Rechte-Stufen immer auf 1..3 begrenzen (auch als String in alter
        # Config oder aus der Weboberflaeche).
        for name in ("permission_max_tier", "remote_web_max_tier",
                     "remote_telegram_max_tier", "remote_satellite_max_tier"):
            try:
                value = int(getattr(self, name, 3))
            except (TypeError, ValueError):
                value = 3
            setattr(self, name, max(1, min(3, value)))
        return self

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
            _apply_config_backup(settings)
            settings.normalize()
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
            _apply_config_backup(settings)
            settings.normalize()
            return settings
        valid = {f.name for f in fields(cls)}
        if isinstance(data, dict):
            for key, value in data.items():
                if key not in valid or value is None:
                    continue
                if key == "model_fallbacks" and isinstance(value, (list, tuple, set)):
                    value = _normalize_model_fallbacks(value)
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
        _apply_config_backup(settings)
        # Migration fuer bestehende Configs ohne globale Rechte-Stufe: die
        # bisherigen Remote-Grenzen waren die einzige 'nur lesen'-Einstellung.
        # Der kleinste gesetzte Wert gilt deshalb weiter als globale Grenze
        # (nur im Speicher, config.json bleibt unberuehrt).
        if not (isinstance(data, dict) and "permission_max_tier" in data):
            legacy = []
            if isinstance(data, dict):
                for key in ("remote_web_max_tier", "remote_telegram_max_tier",
                            "remote_satellite_max_tier"):
                    if key in data and data.get(key) is not None:
                        legacy.append(normalize_tier(data.get(key)))
            if legacy:
                settings.permission_max_tier = min(legacy)
        # Einmalige Stimmen-Migration: der alte Standard (Conrad, 0/50) wird
        # in-memory auf die warme Jarvis-Stimme (Florian, -2/70) gehoben.
        # config.json bleibt dabei unberuehrt; gespeichert wird erst ueber die UI.
        try:
            if (str(getattr(settings, "tts_engine", "")) == "edge"
                    and str(getattr(settings, "tts_edge_voice", "")) == "de-DE-ConradNeural"
                    and int(getattr(settings, "tts_pitch", 0) or 0) == 0
                    and int(getattr(settings, "tts_warmth", 50) or 50) == 50):
                settings.tts_edge_voice = "de-DE-FlorianMultilingualNeural"
                settings.tts_pitch = -2
                settings.tts_warmth = 70
        except Exception:
            pass
        settings.normalize()
        return settings

    def save(self) -> None:
        self.normalize()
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
            return
        _write_config_backup(self)

    @property
    def is_local_mode(self) -> bool:
        return (self.llm_mode or "").strip().lower() == "local"

    @property
    def effective_model(self) -> str:
        """Eingetragenes Modell oder - bei Gemini - ein garantiert vorhandenes."""
        name = str(self.model_name or "").strip()
        if name:
            return name
        return default_model_for(self.base_url)

    @property
    def fallback_models(self) -> list[str]:
        """Bereinigte Fallback-Liste (ohne Leere, Doppelte und Hauptmodell)."""
        parts = [
            part.strip()
            for part in str(self.model_fallbacks or "").replace(";", ",").split(",")
        ]
        primary = "" if self.is_local_mode else self.effective_model.strip().lower()
        result: list[str] = []
        seen: set[str] = set()
        for name in parts:
            key = name.lower()
            if not name or key == primary or key in seen:
                continue
            seen.add(key)
            result.append(name)
        return result

    @property
    def base_url(self) -> str:
        defaults = _SETTINGS_DEFAULTS
        if self.is_local_mode:
            # Der lokale Server laeuft immer auf diesem Rechner.
            port = _as_int(self.local_port, defaults.get("local_port", 1234))
            return f"http://127.0.0.1:{port}/v1"
        custom = normalize_api_base(str(self.api_base_url or "").strip())
        if custom:
            return custom
        host = str(self.server_host or "").strip() or "localhost"
        port = _as_int(self.server_port, defaults.get("server_port", 1234))
        return f"http://{host}:{port}/v1"

    def update(self, **kwargs: Any) -> None:
        valid = {f.name for f in fields(self)}
        for key, value in kwargs.items():
            if key in valid:
                setattr(self, key, value)
        self.normalize()


_SETTINGS_DEFAULTS.update({f.name: f.default for f in fields(Settings)})
