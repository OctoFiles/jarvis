"""Kontrolliertes Tool-System: Jarvis fuehrt NUR registrierte Tools aus."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from jarvis.ocr.reader import OCRReader
from jarvis.tools import app_control, app_control_extra, file_tools, image_tools, input_control, latest_item, media, memory_store, presets, process_tools, screen_tools, self_diagnosis, settings_tools, system_tools, ui_automation, web_actions, web_info
from jarvis.tools import threed_viewer, context_pipeline, system_guardian, research
from jarvis.tools import ask as ask_tools
from jarvis.tools.safety import is_dangerous_path, is_script_file
from jarvis.utils.logger import log


def _lazy_func(module_name: str, func_name: str):
    """Werkzeug-Funktion erst beim Aufruf importieren.

    Fuer selten genutzte Werkzeuge, deren Modul teure Abhaengigkeiten zieht
    (focus_mode importiert pycaw/comtypes). Der Tool-Vertrag bleibt gleich:
    die Funktion wird erst ausgefuehrt, wenn der Nutzer sie wirklich aufruft.
    """

    def _call(*args, **kwargs):
        from importlib import import_module

        return getattr(import_module(module_name), func_name)(*args, **kwargs)

    return _call


# Bei der dynamischen Tool-Auswahl IMMER mitgeschickte Kern-Tools: die
# haeufigsten Aktionen, die praktisch jede Runde braucht. Ohne diesen Kern
# wuerde das Filtern zu riskant (Modell waehlt ein Tool, das gerade fehlt).
CORE_TOOL_NAMES = frozenset({
    # Bewusst klein: nur die Alltagswerkzeuge, die fast jede Runde braucht.
    # Alles andere kommt ueber Stichworte/Aliase dazu. Zehn Kern-Tools kosteten
    # bei JEDER Aktion mehrere Tausend Zeichen Prompt - und damit Zeit.
    "open_app", "open_url", "play_music", "window_control",
    # Rueckfragen muessen immer verfuegbar sein - auch wenn die Anfrage
    # kein Stichwort enthaelt ("frag mich kurz was").
    "ask_user",
})

# Alles, was nicht im Kern steht, wird nur mitgeschickt, wenn Anfrage oder
# Stichwort es verlangt. Damit dabei keine Aktion verloren geht, hier die
# wichtigsten Alltagsworte auf ihre Werkzeuge abgebildet (deutsche Umgangs-
# sprache trifft die englischen Tool-Namen sonst nicht).
_TOOL_ALIASES: Dict[str, tuple] = {
    "laut": ("set_system_volume", "set_app_volume", "get_system_volume",
             "set_active_window_volume", "mute_system", "mute_app",
             "list_audio_apps"),
    "leise": ("set_system_volume", "set_app_volume", "set_active_window_volume",
              "mute_system", "mute_app", "list_audio_apps"),
    "stumm": ("mute_system", "mute_app", "set_microphone_mute"),
    "mute": ("mute_system", "mute_app", "set_microphone_mute"),
    "volume": ("set_system_volume", "get_system_volume", "set_app_volume"),
    "hell": ("set_brightness", "adjust_brightness"),
    "heller": ("adjust_brightness", "set_brightness"),
    "dunkel": ("set_brightness", "adjust_brightness"),
    "dunkler": ("adjust_brightness", "set_brightness"),
    "brightness": ("set_brightness", "adjust_brightness"),
    "wlan": ("set_radio",),
    "wifi": ("set_radio",),
    "bluetooth": ("set_radio",),
    "flugmodus": ("set_radio",),
    "akku": ("battery_status",),
    "batterie": ("battery_status",),
    "battery": ("battery_status",),
    "prozess": ("list_processes", "find_processes", "kill_process", "system_info"),
    "prozesse": ("list_processes", "find_processes", "kill_process"),
    "prozessliste": ("list_processes", "find_processes"),
    "pid": ("find_processes", "kill_process", "list_processes"),
    "taskmanager": ("list_processes", "find_processes", "kill_process"),
    "cpu": ("system_info",),
    "ram": ("system_info",),
    "speicherplatz": ("system_info",),
    # Alles, was der Systemueberblick mitliefert, soll ihn auch ausloesen:
    # "wie sieht die GPU aus" ist keine kleinere Frage als "wie die CPU".
    "gpu": ("system_info",),
    "grafikkarte": ("system_info",),
    "grafik": ("system_info",),
    "vram": ("system_info",),
    "prozessor": ("system_info",),
    "auslastung": ("system_info",),
    "hardware": ("system_info",),
    "festplatte": ("system_info",),
    "ssd": ("system_info",),
    "systemstatus": ("system_info",),
    "uhr": ("get_clock",),
    "uhrzeit": ("get_clock",),
    "spaet": ("get_clock",),
    "spät": ("get_clock",),
    "datum": ("get_clock",),
    "wochentag": ("get_clock",),
    "fenster": ("window_control", "focus_window", "maximize_window",
                "minimize_window", "restore_window", "close_window",
                "list_windows", "move_window_to_monitor",
                "move_windows_to_monitor", "close_all_apps", "set_always_on_top"),
    "minimier": ("minimize_window", "window_control"),
    "maximier": ("maximize_window", "window_control"),
    "notiz": ("take_note", "show_notes"),
    "notizen": ("show_notes", "take_note"),
    # Google-Dienste: ohne diese Zuordnung fehlte das fertige Werkzeug in der
    # Liste, sobald die Spracherkennung "Termine" verstuemmelte.
    "kalender": ("google_kalender",),
    "termin": ("google_kalender",),
    "termine": ("google_kalender",),
    "keep": ("google_keep",),
    "gmail": ("gmail",),
    "mail": ("gmail",),
    "drive": ("drive",),
    "google": ("google_konto", "google_kalender", "google_keep", "gmail", "drive"),
    "merke": ("memory_save",),
    "pruef": ("self_check",),
    "prüf": ("self_check",),
    "check": ("self_check",),
    "diagnose": ("self_check",),
    "selbsttest": ("self_check",),
    "verbindung": ("self_check",),
    "kaputt": ("self_check",),
    "erinner": ("memory_save", "memory_search", "take_note"),
    "rechne": ("calculate",),
    "berechne": ("calculate",),
    "rechen": ("calculate",),
    "suche": ("research", "web_search", "wiki_summary", "list_files",
              "search_files"),
    "such": ("research", "web_search", "wiki_summary", "list_files",
             "search_files"),
    "schliess": ("close_app", "close_window", "close_all_apps"),
    "schließ": ("close_app", "close_window", "close_all_apps"),
    "beende": ("close_app", "kill_process", "close_window", "close_all_apps"),
    "kille": ("find_processes", "kill_process"),
    "beenden": ("kill_process", "close_app"),
    "oeffne": ("open_app", "open_path", "open_url"),
    "öffne": ("open_app", "open_path", "open_url"),
    "starte": ("open_app", "play_music"),
    "spiel": ("play_music", "media_control"),
    "stopp": ("media_control",),
    "pause": ("media_control",),
    "lies": ("read_screen", "look_at_screen"),
    "bildschirm": ("read_screen", "look_at_screen", "screenshot"),
    "finde": ("search_files", "list_files"),
    "datei": ("search_files", "list_files", "read_file", "write_file"),
    "dateien": ("search_files", "list_files", "read_file", "write_file"),
    "ordner": ("list_files", "search_files", "create_folder", "open_path"),
    "verzeichnis": ("list_files", "search_files", "open_path"),
    "recherch": ("research", "web_search"),
    "nachricht": ("research", "web_search", "wiki_summary"),
    "wiki": ("wiki_summary", "research"),
    "wikipedia": ("wiki_summary", "research"),
    "sperr": ("lock_computer",),
    "herunterfahren": ("power_action",),
    "neustart": ("power_action",),
    "standby": ("power_action",),
    "ruhezustand": ("power_action",),
    "preset": ("create_preset", "apply_preset", "delete_preset",
               "add_to_preset", "remove_from_preset", "show_preset",
               "list_presets"),
    "stimme": ("set_voice", "list_voices"),
    "thema": ("set_theme",),
    "theme": ("set_theme",),
    "hintergrund": ("set_wallpaper",),
    "wallpaper": ("set_wallpaper",),
    "mikrofon": ("set_microphone_mute",),
    "papierkorb": ("empty_recycle_bin",),
    "modell": ("show_model", "explode_model", "hide_part", "isolate_part",
               "close_viewer"),
    "fokus": ("set_focus_mode",),
    "focus": ("set_focus_mode",),
    "guardian": ("start_guardian", "stop_guardian"),
    "clip": ("read_clipboard", "copy_text"),
    "zwischenablage": ("read_clipboard", "copy_text"),
    "screenshot": ("screenshot",),
    "bildschirmfoto": ("screenshot",),
    "siehst": ("look_at_screen",),
    "tippe": ("type_text",),
    "schreib": ("type_text", "write_file", "append_file", "take_note"),
    "klick": ("click_ui_element", "find_ui_element", "list_ui_elements",
              "click", "move_mouse"),
    "maus": ("move_mouse", "click"),
    "button": ("click_ui_element", "find_ui_element", "list_ui_elements"),
    "schaltflaeche": ("click_ui_element", "find_ui_element"),
    "schaltfläche": ("click_ui_element", "find_ui_element"),
    "ui": ("get_ui_state", "list_ui_elements", "find_ui_element",
           "click_ui_element", "set_ui_text"),
    "element": ("get_ui_state", "list_ui_elements", "find_ui_element",
                "click_ui_element", "set_ui_text"),
    "eingabefeld": ("set_ui_text", "find_ui_element", "list_ui_elements"),
    "textfeld": ("set_ui_text", "find_ui_element", "list_ui_elements"),
}

# Findet die Anfrage nicht mindestens so viele Tools ueber den Kern hinaus,
# ist sie zu unklar fuer eine Filterung -> Vollauswahl (Sicherheitsnetz).
MIN_FILTERED_TOOLS = 1

# Ein Wort zaehlt nur dann als Hinweis auf ein Tool, wenn es in hoechstens so
# vielen Tool-Beschreibungen vorkommt (sonst ist es Alltagsprosa).
_MAX_TOOLS_PER_WORD = 6

# Rechenaufgabe im Text ("17*4", "8 + 3") -> calculate.
_MATH_RE = re.compile(r"\d\s*[+\-*/^x]\s*\d")

# Stichworte, die sicher auf eine PC-Aktion oder eine System-Frage hindeuten.
# Trifft eines davon zu, bekommt das Modell IMMER die Tool-Liste (Fast-Path aus).
# Die Liste darf breit sein: ein Treffer zu viel kostet nur Tempo, ein Treffer
# zu wenig wuerde eine Aktion unmoeglich machen.
_ACTION_HINTS = (
    "oeffne", "öffne", "offne", "starte", "start", "schliess", "schließ",
    "beende", "beenden", "kill", "spiel", "song", "lied", "musik", "music",
    "spotify", "youtube", "video", "pausier", "pause", "stopp", "stop",
    "weiter", "skip", "naechste", "nächste", "lauter", "leiser", "lautst",
    "volume", "stumm", "mute", "ton", "helligkeit", "brightness", "heller",
    "dunkler", "wlan", "wifi", "bluetooth", "flugmodus", "radio",
    "screenshot", "bildschirmfoto", "bildschirm", "screen", "siehst", "sieh ",
    "clip", "zwischenablage", "clipboard", "kopier", "fenster", "window",
    "minimier", "maximier", "verschieb", "monitor", "tastatur", "tippe",
    "schreib", "drueck", "drück", "klick", "maus", "scroll", "datei",
    "ordner", "verzeichnis", "speicher", "loesch", "lösch", "benenne",
    "rechne", "berechne", "rechen", "wetter", "uhr", "uhrzeit", "spaet",
    "spät", "datum", "wochentag", "akku", "batterie", "battery", "system",
    "cpu", "ram", "arbeitsspeicher", "festplatte", "netzwerk", "ip ",
    "prozess", "prozesse", "pid", "taskmanager", "erinner", "merke",
    "gemerkt", "notiz", "notizen", "note",
    "recherch", "such", "suche", "wikipedia", "wiki", "google", "internet",
    "web", "nachricht", "news", "preset", "profil", "thema", "theme",
    "hintergrund", "wallpaper", "stimme", "voice", "mikrofon", "mikro ",
    "sperr", "herunterfahren", "neustart", "standby", "ruhezustand",
    "papierkorb", "discord", "telegram", "kamera", "foto", "modell", "3d",
    "fokus", "focus", "guardian", "app", "programm", "anwendung",
    "einstellung", "setz", "stelle", "schalte", "mach ", "stelle ",
    "ui", "element", "button", "schaltfl", "eingabefeld", "textfeld",
    # Fehlende Faehigkeiten (Werkstatt): solche Wuensche brauchen die
    # Werkzeugliste, sonst antwortet das Modell im Small-Talk-Modus mit
    # "dafuer habe ich keine Schnittstelle".
    "kalender", "termin", "eintrag", "eintragen", "trag ", "trage ",
    "werkzeug", "werkstatt", "faehigkeit", "fähigkeit", "skills",
    "tool", "createn", "login", "einloggen", "anmeld", "kalender",
    "schnittstelle", "zugang", "api", "verbinde", "verbind", "einrichten",
    "konto", "account", "mail", "gmail", "tabelle", "sheets", "dokument",
    "drive", "hochladen", "hochlad", "herunterladen", "runterlad", "freigabe",
    "keep", "notiz", "notizen", "merkzettel", "einkaufsliste",
    "automatisier", "integration", "webhook", "benachrichtig",
    "frag ", "frage", "nachfrag", "rueckfrag", "rückfrag", "nachhaken",
)


def _ask_user(frage: str, optionen: str = ""):
    """ask_user-Werkzeug: blockiert bis zur Antwort (Tool-Vertrag: ok, text)."""
    antwort = ask_tools.ask(frage, optionen)
    if not antwort:
        return False, ("Der Nutzer hat nicht geantwortet. Frage noch einmal "
                       "oder mache mit einer sinnvollen Annahme weiter.")
    return True, "Antwort des Nutzers: " + antwort


def _needs_tools_hint(query: str) -> bool:
    """Modul-Teil der Fast-Path-Pruefung (Stichworte/Rechnung)."""
    text = (query or "").lower()
    if not text.strip():
        return True
    if _MATH_RE.search(text):
        return True
    return any(hint in text for hint in _ACTION_HINTS)

# Fuellwoerter (DE/EN), die nicht als Relevanz-Stichwort zaehlen.
_STOPWORDS = frozenset({
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem",
    "eines", "und", "oder", "aber", "mit", "von", "vom", "zum", "zur", "auf",
    "aus", "bei", "nach", "fuer", "ueber", "unter", "ist", "sind", "war",
    "wird", "werden", "kann", "kannst", "soll", "sollst", "mach", "mache",
    "bitte", "mal", "doch", "schon", "noch", "auch", "dann", "jetzt", "grad",
    "gerade", "wie", "was", "wer", "wo", "wann", "warum", "welche", "welcher",
    "the", "and", "or", "for", "with", "from", "you", "your", "please", "can",
    "could", "would", "will", "that", "this", "what", "when", "where", "how",
    "open", "oeffne", "öffne", "schliesse", "schließe", "starte", "beende",
    # Pronomen/Partikeln der Alltagssprache: stehen in Tool-Beschreibungen nur
    # als Prosa und wuerden sonst jede Plauderei als Aktion einstufen.
    "ich", "du", "er", "sie", "es", "wir", "ihr", "mein", "meine", "meinen",
    "dein", "deine", "dir", "dich", "mir", "mich", "sich", "uns", "euch",
    "bin", "bist", "sind", "habe", "hast", "hat", "haben", "heute", "gestern",
    "sehr", "gut", "guten", "danke", "ja", "nein", "nicht", "kein", "keine",
    "halt", "eben", "eigentlich", "glaube", "glaub", "denke", "finde", "meinst",
    "hilf", "helfen", "tag", "tags", "jarvis", "liebe", "schoen", "schön",
    "dass", "ob", "wenn", "als", "nur", "mehr", "immer", "wieder", "wohl",
    "denn", "dieser", "diese", "dieses", "etwas", "alles", "man", "wird",
    "wurde", "gibt", "geht", "sag", "sage", "sagt", "zeig", "zeige",
    # Aufzaehl-/Suchwoerter, die als Teilstring in sehr vielen Tool-Texten
    # stehen ("listet", "alle ...") und die Auswahl sonst aufblaehen.
    "liste", "list", "alle", "auflisten", "anzeigen",
})


# ---------------------------------------------------------------------------
# Audit-Log (Job 4.3): JSONL unter JarvisData/data/actions.log
# ---------------------------------------------------------------------------
AUDIT_LOG_FILENAME = "actions.log"
AUDIT_MAX_BYTES = 5 * 1024 * 1024  # 5 MB -> Rotation bei Ueberschreitung
_AUDIT_SENSITIVE_KEYS = (
    "password", "pass", "passwd", "secret", "token", "api_key", "apikey",
    "bearer", "credential", "credentials", "cookie", "session", "pin",
    "passphrase", "auth",
)
_AUDIT_ARG_LIMIT = 300


def _audit_redact_value(value: Any, limit: int = _AUDIT_ARG_LIMIT) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    if len(text) > limit:
        text = text[:limit] + "..."
    return text


def audit_redact_args(args: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Redigiert sensible Felder und begrenzt Laengen (kein Secret-Leak)."""
    red: Dict[str, Any] = {}
    for key, value in (args or {}).items():
        k = str(key).lower()
        if any(s in k for s in _AUDIT_SENSITIVE_KEYS):
            red[str(key)] = "[REDACTED]"
            continue
        red[str(key)] = _audit_redact_value(value)
    return red


def _write_audit_line(entry: Dict[str, Any]) -> bool:
    """Append-only JSONL-Log mit Rotation; Schreibfehler abgesichert.

    Der Pfad ist fest im JarvisData-Verzeichnis gebunden (keine
    Nutzer-Injection moeglich) und im Append-Modus geöffnet - vorhandene
    Logs werden nie ungeachtet ueberschrieben.
    """
    from jarvis.config.settings import data_dir

    path = os.path.join(data_dir(), AUDIT_LOG_FILENAME)
    try:
        try:
            if os.path.isfile(path) and os.path.getsize(path) > AUDIT_MAX_BYTES:
                n = 1
                while os.path.isfile(f"{path}.{n}"):
                    n += 1
                os.replace(path, f"{path}.{n}")
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return True
    except Exception:
        log.exception("Audit-Log Schreibfehler (%s)", AUDIT_LOG_FILENAME)
        return False


def write_action_audit(action: str, source: str, tool: str, args: Optional[Dict[str, Any]] = None,
                      ok: bool = False, error: Optional[str] = None,
                      confirm: Optional[bool] = None, verified: Optional[str] = None,
                      tier: Optional[int] = None) -> bool:
    """Schreibt einen JSONL-Audit-Eintrag nach JarvisData/data/actions.log."""
    entry = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": str(source or "unbekannt"),
        "tool": str(tool or "unknown"),
        "tier": int(tier) if tier is not None else None,
        "action": str(action),  # started | ok | failed | denied
        "ok": bool(ok),
        "error": str(error) if error is not None else None,
        "confirm": bool(confirm) if confirm is not None else None,
        "verified": str(verified) if verified is not None else None,
        "args": audit_redact_args(args),
    }
    return _write_audit_line(entry)


@dataclass
class Tool:
    name: str
    description: str
    parameters: Dict[str, Dict[str, Any]]
    required: List[str]
    func: Callable[..., Tuple[bool, str]]
    risky: bool = False
    risk_check: Optional[Callable[[Dict[str, Any]], bool]] = None
    confirm_template: Optional[str] = None
    confirm_tag: Optional[str] = None
    terminal: bool = False
    # Rechte-Stufe (Job 4.1): 1 = Lesen/Sicher, 2 = Veraendernd,
    # 3 = Zerstoerend/System. 0 bedeutet "beim Registrieren automatisch
    # bestimmen" (aus TOOL_TIERS bzw. aus dem risky-Flag).
    tier: int = 0
    # Verify-Hook (Job 4.3): opt-in pro Werkzeug - nach Ausfuehrung wird
    # das Ergebnis verifiziert (z.B. Screenshot-Check via verify_check).
    # Ohne Flag gilt das Werkzeug als nicht verifizierbar.
    verify: bool = False
    # Opt-in-Callback fuer den Verify-Hook: verify_check(result_text, args)
    # -> Optional[Tuple[bool, str]] mit (bestaetigt_ok, zustand).
    verify_check: Optional[Callable[[str, Dict[str, Any]], Any]] = None
    # Begrenzte Wiederholungen fuer den Verify-Hook (opt-in, Default 0 = keine
    # Wiederholung). Bei unbestaetigtem Ergebnis wird die Aktion max. diese
    # Anzahl erneut ausgefuehrt - nie endlos.
    verify_retries: int = 0

    def spec(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": {
                "type": "object",
                "required": self.required,
                "properties": self.parameters,
            },
        }

    def is_risky(self, args: Dict[str, Any]) -> bool:
        if self.risk_check is not None:
            try:
                return self.risk_check(args)
            except Exception:
                # Im Zweifel riskant melden - sonst waere die Pruefung
                # umgangen, sobald der Check selbst wirft.
                log.exception("risk_check fuer '%s' fehlgeschlagen", self.name)
                return True
        return self.risky

    def confirmation_text(self, args: Dict[str, Any]) -> str:
        if self.confirm_template:
            try:
                if callable(self.confirm_template):
                    return str(self.confirm_template(dict(args or {})))
                return self.confirm_template.format(**args)
            except Exception:
                pass
        pretty = json.dumps(args, ensure_ascii=False, indent=2)
        return (
            f"Jarvis moechte folgende Aktion ausfuehren:\n\n"
            f"Tool: {self.name}\n{pretty}\n\nAusfuehren?"
        )


# ---------------------------------------------------------------------------
# Rechte-Stufen (Job 4.1): Jedes Werkzeug gehoert fest zu einer von drei
# Stufen. Der Enforcement (Quellen-Politik GUI/Web/Telegram/Satellit) folgt
# in Job 4.2 - hier wird nur klassifiziert. Unklassifizierte Werkzeuge
# erben eine konservative Stufe: risky -> 3, sonst 2. Damit kann ein neues
# Werkzeug nie versehentlich tier 1 (freigeschaltet) sein.
# ---------------------------------------------------------------------------
TIER_READ = 1        # Lesen/Sicher: immer erlaubt (alle Quellen)
TIER_MODIFY = 2      # Veraendernd: lokal ok; Remote nur mit Bestaetigung
TIER_DESTRUCTIVE = 3  # Zerstoerend/System: Bestaetigung zwingend,
#                       _remote standardmaessig verweigert (Job 4.2)

# Entfernte Quellen (Job 4.2): Diese Kanaele laufen standardmaessig NUR auf
# Stufe 1 (Lesen). GUI bleibt uneingeschrnkt; unbekannte Quellen werden
# sicherheitshalber wie nur-lesen behandelt.
REMOTE_SOURCES = ("web", "telegram", "satellite")
KNOWN_SOURCES = ("gui",) + REMOTE_SOURCES

# Quellen-Kontext fuer verschachtelte Aufrufe (Presets fuehren weitere
# execute()-Aufrufe innerhalb eines Werkzeuglaufs aus). Der Kontext wird an
# jeden Thread gebunden, damit ein Preset die Quelle SEINES Aufrufs erbt
# und nichts ausserhalb eines konkreten Werkzeuglaufs haengen bleibt.
import threading as _threading

_SOURCE_CONTEXT = _threading.local()

TOOL_TIERS: Dict[str, int] = {
    # --- Stufe 1: Lesen/Sicher (kein Zustandswechsel) ---
    "screenshot": TIER_READ, "read_screen": TIER_READ,
    "look_at_screen": TIER_READ, "get_latest_item": TIER_READ,
    "list_search_locations": TIER_READ, "memory_search": TIER_READ,
    "recall": TIER_READ, "read_clipboard": TIER_READ,
    "self_check": TIER_READ, "ask_user": TIER_READ,
    "get_active_window": TIER_READ, "list_files": TIER_READ,
    "search_files": TIER_READ, "read_file": TIER_READ,
    "find_duplicates": TIER_READ,
    "binary_info": TIER_READ,
    "list_audio_apps": TIER_READ,    "get_system_volume": TIER_READ, "system_info": TIER_READ,
    "list_processes": TIER_READ, "find_processes": TIER_READ,
    "get_ui_state": TIER_READ, "list_ui_elements": TIER_READ,
    "find_ui_element": TIER_READ, "battery_status": TIER_READ,
    "get_clock": TIER_READ, "show_preset": TIER_READ,
    "list_presets": TIER_READ, "list_voices": TIER_READ,
    "list_windows": TIER_READ, "calculate": TIER_READ,
    "weather": TIER_READ, "wiki_summary": TIER_READ,
    "research": TIER_READ, "web_search": TIER_READ,
    "show_notes": TIER_READ, "bild_analysieren": TIER_READ,
    "show_model": TIER_READ, "explode_model": TIER_READ,
    "hide_part": TIER_READ, "isolate_part": TIER_READ,
    "close_viewer": TIER_READ, "analyze_context": TIER_READ,
    "cancel_shutdown": TIER_READ,  # bricht nur einen ausstehenden Shutdown ab
    # --- Stufe 2: Veraendernd (lokal ok; Remote nur mit Bestaetigung) ---
    "open_app": TIER_MODIFY, "close_app": TIER_MODIFY,
    "start_program": TIER_MODIFY, "open_url": TIER_MODIFY,
    "play_music": TIER_MODIFY, "open_path": TIER_MODIFY,
    "type_text": TIER_MODIFY, "press_key": TIER_MODIFY,
    "click": TIER_MODIFY, "move_mouse": TIER_MODIFY, "scroll": TIER_MODIFY,
    "set_voice": TIER_MODIFY, "open_clip_or_screenshot": TIER_MODIFY,
    "add_search_location": TIER_MODIFY, "remove_search_location": TIER_MODIFY,
    "set_brightness": TIER_MODIFY, "adjust_brightness": TIER_MODIFY,
    "get_brightness": TIER_READ,
    "play_local_music": TIER_MODIFY, "pause_local_music": TIER_MODIFY,
    "resume_local_music": TIER_MODIFY, "stop_local_music": TIER_MODIFY,
    "next_local_music": TIER_MODIFY,
    "memory_save": TIER_MODIFY, "remember": TIER_MODIFY,
    "write_file": TIER_MODIFY, "append_file": TIER_MODIFY,
    "create_folder": TIER_MODIFY, "move_file": TIER_MODIFY,
    "copy_file": TIER_MODIFY, "rename_file": TIER_MODIFY,
    "zip_files": TIER_MODIFY, "unzip_file": TIER_MODIFY,
    "set_app_volume": TIER_MODIFY, "mute_app": TIER_MODIFY,
    "set_active_window_volume": TIER_MODIFY, "set_system_volume": TIER_MODIFY,
    "mute_system": TIER_MODIFY, "media_control": TIER_MODIFY,
    "window_control": TIER_MODIFY, "focus_window": TIER_MODIFY,
    "move_window_to_monitor": TIER_MODIFY, "maximize_window": TIER_MODIFY,
    "minimize_window": TIER_MODIFY, "restore_window": TIER_MODIFY,
    "media_seek": TIER_MODIFY, "create_preset": TIER_MODIFY,
    "apply_preset": TIER_MODIFY, "delete_preset": TIER_MODIFY,
    "add_to_preset": TIER_MODIFY, "remove_from_preset": TIER_MODIFY,
    "move_windows_to_monitor": TIER_MODIFY, "lock_computer": TIER_MODIFY,
    "set_theme": TIER_MODIFY, "set_wallpaper": TIER_MODIFY,
    "set_microphone_mute": TIER_MODIFY,    "close_window": TIER_MODIFY,
    "click_ui_element": TIER_MODIFY, "set_ui_text": TIER_MODIFY,
    "set_always_on_top": TIER_MODIFY, "copy_text": TIER_MODIFY,
    "take_note": TIER_MODIFY, "discord_voice": TIER_MODIFY,
    "start_guardian": TIER_MODIFY, "stop_guardian": TIER_MODIFY,
    "notify": TIER_MODIFY,  # Toast-Benachrichtigung (Job 6.1)
    # --- Stufe 3: Zerstoerend/System (Bestaetigung zwingend) ---
    "set_setting": TIER_DESTRUCTIVE,      # Jarvis-Konfiguration
    "forget_memory": TIER_DESTRUCTIVE,    # loescht Gedaechtnis-Eintraege
    "delete_file": TIER_DESTRUCTIVE,      # endgueltig, kein Papierkorb
    "move_to_recycle_bin": TIER_DESTRUCTIVE,  # in den Papierkorb verschieben
    "set_radio": TIER_DESTRUCTIVE,        # WLAN/BT/Flugmodus am ganzen PC
    "close_all_apps": TIER_DESTRUCTIVE,   # alle Fenster, offene Arbeit weg
    "power_action": TIER_DESTRUCTIVE,     # Shutdown/Neustart/Standby
    "empty_recycle_bin": TIER_DESTRUCTIVE,
    "kill_process": TIER_DESTRUCTIVE,     # beendet genau eine PID
    "set_focus_mode": TIER_DESTRUCTIVE,   # beendet Hintergrundprozesse
}


class ToolRegistry:
    def __init__(self, settings, ocr_reader: Optional[OCRReader] = None) -> None:
        self.settings = settings
        self.ocr_reader = ocr_reader or OCRReader(settings.ocr_language)
        self._tools: Dict[str, Tool] = {}
        self._register_all()
        self._register_workshop()

    def _add(self, tool: Tool) -> None:
        # Rechte-Stufe bestimmen (Job 4.1): explizite Tabelle vorrangig,
        # sonst konservative Herleitung aus dem risky-Flag. Neue Werkzeuge
        # ohne Eintrag landen damit nie auf Tier 1 (freigeschaltet).
        if tool.tier == 0:
            tool.tier = TOOL_TIERS.get(
                tool.name, TIER_DESTRUCTIVE if tool.risky else TIER_MODIFY)
        self._tools[tool.name] = tool

    def tier_of(self, name: str) -> int:
        """Rechte-Stufe eines Werkzeugs; 2 fuer unbekannte Namen."""
        tool = self._tools.get(name)
        return tool.tier if tool is not None else TIER_MODIFY

    def audit(self, action: str, source: str = "", tool: str = "",
              args: Optional[Dict[str, Any]] = None, ok: bool = False,
              error: Optional[str] = None, confirm: Optional[bool] = None,
              verified: Optional[str] = None,
              tier: Optional[int] = None) -> bool:
        """Schreibt einen Audit-Eintrag in JarvisData/data/actions.log (Job 4.3)."""
        return write_action_audit(action, source, tool, args, ok, error,
                                  confirm, verified, tier)

    def _verify_execution(self, tool: Tool, ok: bool,
                         result_text: str,
                         args: Dict[str, Any]) -> Tuple[bool, str]:
        """Verify-Hook (Job 4.3): Bestaetigt das Ergebnis die Aktion?

        Liefert (bestaetigt_ok, zustands_string). Zustände: ok / fehler /
        nicht_erkennbar / nicht_verifizierbar / verifikation_fehlgeschlagen.
        Ohne opt-in-Flag (tool.verify) ist das Werkzeug nicht verifizierbar.
        """
        if not getattr(tool, "verify", False):
            return False, "nicht_verifizierbar"
        if not ok:
            return False, "fehler"
        check = getattr(tool, "verify_check", None)
        if check is None:
            # Opt-in-Flag ohne eigenen Check: Ergebnis-Rueckgabe zaehlt.
            return True, "ok"
        try:
            outcome = check(result_text, dict(args or {}))
        except Exception:
            log.exception("Verify-Hook fuer '%s' fehlgeschlagen", tool.name)
            return False, "verifikation_fehlgeschlagen"
        if isinstance(outcome, tuple) and len(outcome) == 2 and outcome[1] is not None:
            confirmed, state = bool(outcome[0]), str(outcome[1])
        elif outcome is None:
            confirmed, state = False, "nicht_verifizierbar"
        elif isinstance(outcome, bool):
            confirmed, state = outcome, ("ok" if outcome else "fehler")
        else:
            confirmed, state = False, "verifikation_fehlgeschlagen"
        if confirmed and state == "ok":
            return True, "ok"
        return False, state

    def requires_confirmation(
            self, name: str, args: Dict[str, Any], source: str = "") -> bool:
        """Bestätigung nötig? (Job 4.2)

        Grundregel bleibt das bestehende risky-/risk_check-System. Ergaenzt
        um zwei verbindliche Vorgaben vom 31.10.2026:

        * Entfernte Quellen (web/telegram/satellite) muessen jede Stufe-2-
          Aktion AUSDRUECKLICH bestaetigen lassen - auch wenn sie nicht
          risky ist (z.B. write_file, close_app).
        * Stufe 3 benoetigt auch am PC immer eine Bestaetigung. Dass wird
          deckt bisher unbewachte Werkzeuge ab (set_setting kann z.B.
          require_confirmation abschalten, forget_memory/ close_all_apps
          sind zerstoerend ohne risky-Flag).
        """
        tool = self.get(name)
        if tool is None:
            return False
        # Hauptschalter: "Vor Aktionen nachfragen" aus -> nichts fragen.
        # Vorher wurden Stufe 3 (und Fernzugriff) unabhaengig von dieser
        # Einstellung immer bestaetigt - der Schalter tat also nichts.
        if not bool(getattr(self.settings, "require_confirmation", True)):
            return False
        if tool.is_risky(dict(args or {})):
            return True
        src = (source or "").strip().lower()
        tier = getattr(tool, "tier", TIER_MODIFY)
        if src in REMOTE_SOURCES and tier >= TIER_MODIFY:
            return True
        if tier >= TIER_DESTRUCTIVE:
            return True
        return False

    def _permission_denial(
            self, tool: Tool, source: str, confirm_approved: bool
    ) -> "str | None":
        """Quellen-/Stufen-Enforcement (Job 4.2). None = erlaubt.

        Verbindliche Regeln der Freigabe vom 31.10.2026:
        * GUI: uneingeschraenkt bis Stufe 2; Stufe 3 nur mit Bestaetigung.
        * Web/Telegram/Satellit: nur Stufe 1; Stufe 2 zusaetzlich nur, wenn
          die Einstellung remote_<quelle>_max_tier >= 2 steht UND der
          Bestaetigungsflow des Agenten ausdruecklich zugstimm hat.
        * Stufe 3 ist NIE remote ausfuehrbar - unabhaengig von Einstellungen.
        * Unbekannte/nicht eindeutig zuordenbare Quellen: nur Stufe 1.
        """
        tier = getattr(tool, "tier", TIER_MODIFY)
        # EIN Schalter entscheidet, ob zusaetzlich nachgefragt wird.
        gate = bool(getattr(self.settings, "require_confirmation", True))
        if source == "gui":
            if tier >= TIER_DESTRUCTIVE and gate and not confirm_approved:
                return (
                    "Diese Aktion (Stufe 3 - zerstoerend/systemkritisch) "
                    "braucht eine Bestaetigung. Abschaltbar in den "
                    "Einstellungen unter 'Vor Aktionen nachfragen'.")
            return None
        if source in REMOTE_SOURCES:
            cap = int(
                getattr(self.settings, f"remote_{source}_max_tier",
                        TIER_READ) or TIER_READ)
            cap = max(TIER_READ, min(TIER_DESTRUCTIVE, cap))
            if tier > cap:
                return (
                    f"Stufe {tier} ist fuer '{source}' gesperrt (Einstellung "
                    f"'remote_{source}_max_tier' = {cap}). Hoehere Stufe dort "
                    "erlauben, dann geht es sofort.")
            if gate and tier >= TIER_MODIFY and not confirm_approved:
                return (
                    f"Stufe {tier} ueber '{source}' braucht eine Bestaetigung. "
                    "Abschaltbar ueber 'Vor Aktionen nachfragen'.")
            return None
        # Unbekannt/leer/nicht zuordenbar: sicherheitshalber nur lesen.
        if tier != TIER_READ:
            return (
                "Die Quelle dieser Anfrage ist nicht eindeutig zuordenbar. "
                "Aus Sicherheitsgruenden fuehre ich nur Aktionslose/lesende "
                "Aufrufe aus; diese Aktion (Stufe "
                f"{tier}) wurde verweigert.")
        return None

    def execute(self, name: str, args: Dict[str, Any],
                source: str = "", confirm_approved: bool = False) -> Tuple[bool, str]:
        tool = self.get(name)
        if tool is None:
            return False, f"Unbekanntes Tool '{name}'."
        # Quelle bestimmen: explizit uebergeben ODER vom aufrufenden
        # Werkzeuglauf vererbt (Presets). Fehlt beides, gilt die Anfrage
        # als nicht zuordenbar -> stengste Stufe (nur lesen).
        src = ((source or "").strip().lower()
               or (getattr(_SOURCE_CONTEXT, "source", "") or ""))
        denial = self._permission_denial(tool, src, confirm_approved)
        if denial is not None:
            self.audit(action="denied", source=src, tool=name, args=args,
                       ok=False, error=denial, confirm=bool(confirm_approved),
                       tier=tool.tier)
            log.info("Tool '%s' verweigert (Quelle='%s', Stufe=%d)",
                     name, src or "unbekannt", tool.tier)
            return False, denial
        # WICHTIG: validate mutiert args (Typkorrekturen) - deshalb das
        # ERGEBNIS weiterverwenden, nicht das Original.
        work = dict(args or {})
        ok, message = self.validate(name, work)
        if not ok:
            self.audit(action="failed", source=src, tool=name, args=work,
                       ok=False, error=message, confirm=bool(confirm_approved),
                       tier=tool.tier)
            return False, message
        filtered = {k: v for k, v in work.items() if k in tool.parameters}
        # Job 4.3: kritische Aktionen duerfen erst nach erfolgreichem Audit-
        # Start ausgefuehrt werden (Sicherheitsregel: nichts unbemerkt laeuft).
        started_ok = self.audit(action="started", source=src, tool=name,
                                args=work, ok=True, confirm=bool(confirm_approved),
                                tier=tool.tier)
        if not started_ok:
            return False, (
                "Audit-Log konnte nicht geschrieben werden - "
                "Aktion aus Sicherheitsgruenden verweigert.")
        parent_source = getattr(_SOURCE_CONTEXT, "source", "")
        _SOURCE_CONTEXT.source = src
        try:
            attempts = 1 + int(getattr(tool, "verify_retries", 0) or 0)
            final_ok = False
            final_error: Optional[str] = None
            final_result = ""
            final_verify_state: Optional[str] = None
            for attempt in range(1, attempts + 1):
                result_ok, result_text = tool.func(**filtered)
                if not isinstance(result_text, str):
                    result_text = str(result_text)
                verify_flag = bool(getattr(tool, "verify", False))
                verified, verify_state = self._verify_execution(
                    tool, bool(result_ok), result_text, work)
                final_verify_state = verify_state
                final_ok = bool(result_ok) and (not verify_flag or verified)
                final_result = result_text
                if final_ok:
                    final_error = None
                    break
                if not verify_flag or not bool(result_ok):
                    # Fehler liegt an der Ausfuehrung selbst -> kein Retry.
                    final_error = str(result_text)
                    break
                # Verify hat nicht bestaetigt -> begrenzte Wiederholung
                # (nur bei opt-in verify_retries, max. attempts-1 Wiederholungen).
                final_error = (
                    f"Aktion ausgefuehrt, aber nicht als bestaetigt erlaubt "
                    f"(Verify: {verify_state}).")
                final_result = final_error
                if attempt >= attempts:
                    break
            self.audit(action="ok" if final_ok else "failed", source=src,
                       tool=name, args=work, ok=final_ok, error=final_error,
                       confirm=bool(confirm_approved), verified=final_verify_state,
                       tier=tool.tier)
            return final_ok, final_result
        except TypeError as exc:
            self.audit(action="failed", source=src, tool=name, args=work,
                       ok=False, error=str(exc), confirm=bool(confirm_approved),
                       verified=None, tier=tool.tier)
            log.exception("Falsche Tool-Argumente: %s", name)
            return False, f"Falsche Argumente fuer '{name}': {exc}"
        except Exception as exc:
            self.audit(action="failed", source=src, tool=name, args=work,
                       ok=False, error=str(exc), confirm=bool(confirm_approved),
                       verified=None, tier=tool.tier)
            log.exception("Tool-Ausfuehrung fehlgeschlagen: %s", name)
            return False, f"Ausfuehrung von '{name}' fehlgeschlagen: {exc}"
        finally:
            _SOURCE_CONTEXT.source = parent_source

    def _register_all(self) -> None:
        self._add(Tool(
            name="open_app",
            description=(
                "Startet ein INSTALLIERTES PROGRAMM (Chrome, Discord, Spotify...). "
                "NICHT fuer Dateien, Clips, Videos, Screenshots oder Bilder - "
                "dafuer gibt es open_clip_or_screenshot bzw. get_latest_item."
            ),
            parameters={"name": {"type": "string", "description": "Programmname oder Pfad, z.B. 'Chrome'"}},
            required=["name"],
            func=app_control.open_app,
            risk_check=lambda a: is_script_file(str(a.get("name", ""))),
            confirm_template="Das wird ausgefuehrt:\n{name}\nTrotzdem starten?",
            terminal=True,
            # Job 4.4: opt-in Screen-Verifikation - Fenster oeffnen pruefen.
            verify=True,
            verify_retries=1,
            verify_check=lambda result_text, args: screen_tools.verify_screen_state(
                str(args.get("name") or "app"), check_window_title=True),
        ))
        self._add(Tool(
            name="close_app",
            description=(
                "Beendet ein laufendes Programm. Vorher werden Name und PID angezeigt; "
                "bei mehreren gleichnamigen Prozessen wird nichts beendet und auf "
                "kill_process mit konkreter PID verwiesen."
            ),
            parameters={"name": {"type": "string", "description": "Name des Programms, z.B. 'Discord'"}},
            required=["name"],
            func=app_control.close_app,
            # Risikoreich, damit das confirm_template unten ueberhaupt
            # greift (vorher risky=False + confirm_template = tote Konfig,
            # es wurde nie gefragt).
            risky=True,
            confirm_template=app_control.close_app_confirmation,
        ))
        self._add(Tool(
            name="start_program",
            description=(
                "Startet ein Programm MIT Kommandozeilen-Argumenten. Ideal fuer "
                "Shutdown Timer Classic: program='ShutdownTimerClassic.exe', "
                "arguments='/SetTime 02:00 /SetAction Shutdown /SetMode Launch'. "
                "Bekannte Installationspfade werden automatisch gesucht."
            ),
            parameters={
                "program": {"type": "string",
                            "description": "Programmname oder voller Pfad (.exe)"},
                "arguments": {"type": "string",
                              "description": "Argumente als EIN Text, z.B. '/SetTime 01:30 /SetAction Sleep'"},
            },
            required=["program"],
            func=app_control.start_program,
            risk_check=lambda a: is_script_file(str(a.get("program", ""))),
            confirm_template=(
                "Das wird ausgefuehrt:\n{program} {arguments}\nTrotzdem starten?"
            ),
        ))
        self._add(Tool(
            name="cancel_shutdown",
            description=(
                "Bricht einen geplanten Windows-Herunterfahren-Countdown ab "
                "(z.B. den aus dem Preset 'schlafen')."
            ),
            parameters={},
            required=[],
            func=app_control.cancel_shutdown,
        ))
        self._add(Tool(
            name="open_url",
            description="Oeffnet eine Webseite im Standardbrowser.",
            parameters={"url": {"type": "string", "description": "URL, z.B. 'wikipedia.org'"}},
            required=["url"],
            func=app_control.open_url,
            terminal=True,
        ))
        self._add(Tool(
            name="play_music",
            description=(
                "Spielt einen Song/eine Musik ab. BZW. kannst du festlegen, WO er "
                "laufen soll: 'in Spotify', 'in Brave', 'in Chrome', 'in Edge', "
                "'in Firefox', 'in Opera', 'in Vivaldi', 'in YouTube' oder "
                "'in YouTube Music'. Ohne 'source' waehlt Jarvis automatisch "
                "(Spotify, sonst YouTube)."
            ),
            parameters={
                "query": {"type": "string", "description": "Songname und/oder Kuenstler, z.B. 'Paparazzi Lady Gaga'"},
                "source": {"type": "string", "description": "Ziel-App: 'spotify', 'brave', 'chrome', 'edge', 'firefox', 'opera', 'vivaldi', 'youtube' oder 'youtube music'. Leer = automatisch."},
            },
            required=["query"],
            func=media.play_music,
            terminal=True,
        ))
        self._add(Tool(
            name="play_local_music",
            description=(
                "Spielt eine lokale Musikdatei (MP3/WAV) auf dem PC ueber QMediaPlayer ab."
            ),
            parameters={
                "path": {"type": "string", "description": "Pfad zur Musikdatei, z.B. 'C:\\\\Users\\\\Benutzer\\\\Music\\\\song.mp3'."},
            },
            required=["path"],
            func=media.play_local_music,
            terminal=True,
        ))
        self._add(Tool(
            name="pause_local_music",
            description="Pausiert die lokale Musikwiedergabe (QMediaPlayer).",
            parameters={},
            required=[],
            func=media.pause_local_music,
        ))
        self._add(Tool(
            name="resume_local_music",
            description="Fortsetzt die lokale Musikwiedergabe (Play nach Pause, QMediaPlayer).",
            parameters={},
            required=[],
            func=media.resume_local_music,
        ))
        self._add(Tool(
            name="stop_local_music",
            description="Stoppt die lokale Musikwiedergabe (QMediaPlayer).",
            parameters={},
            required=[],
            func=media.stop_local_music,
        ))
        self._add(Tool(
            name="next_local_music",
            description="Naechsten Titel in der Playlist der lokalen Musik abspielt (QMediaPlayer).",
            parameters={},
            required=[],
            func=media.next_local_music,
        ))
        self._add(Tool(
            name="open_path",
            description="Oeffnet eine Datei oder einen Ordner (z.B. Downloads).",
            parameters={"path": {"type": "string", "description": "Ordner- oder Dateipfad, z.B. '%USERPROFILE%\\Downloads'"}},
            required=["path"],
            func=app_control.open_path,
            risk_check=lambda a: is_script_file(str(a.get("path", "")))
            or is_dangerous_path(str(a.get("path", ""))),
            confirm_template="Diese Datei/ dieser Pfad koennte riskant sein:\n{path}\n\nTrotzdem oeffnen?",
            terminal=True,
        ))
        self._add(Tool(
            name="type_text",
            description="Gibt Text in das aktuell fokussierte Fenster ein.",
            parameters={"text": {"type": "string", "description": "Einzugebender Text"}},
            required=["text"],
            func=input_control.type_text,
            # Job 4.4: opt-in Screen-Verifikation - eingegebener Text soll
            # sichtbar/erkennbar werden (OCR). Keine Wiederholung (retry=0).
            verify=True,
            verify_check=lambda result_text, args: screen_tools.verify_screen_state(
                str(args.get("text") or ""), ocr_reader=None),
        ))
        self._add(Tool(
            name="press_key",
            description="Drueckt eine Taste oder Tastenkombination.",
            parameters={"keys": {"type": "string", "description": "z.B. 'enter', 'ctrl+s', 'alt+tab'"}},
            required=["keys"],
            func=input_control.press_key,
        ))
        self._add(Tool(
            name="click",
            description="Mausklick an Koordinaten (Pixel) oder an aktueller Position.",
            parameters={
                "x": {"type": "number", "description": "X-Koordinate in Pixeln"},
                "y": {"type": "number", "description": "Y-Koordinate in Pixeln"},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "Maustaste (Standard: left)"},
                "clicks": {"type": "integer", "description": "Anzahl Klicks (1=simple, 2=Doppelklick)"},
            },
            required=[],
            func=lambda x=None, y=None, button="left", clicks=1: input_control.click(x, y, button, clicks),
        ))
        self._add(Tool(
            name="move_mouse",
            description="Bewegt den Mauszeiger zu Koordinaten (Pixel).",
            parameters={
                "x": {"type": "number", "description": "X-Koordinate"},
                "y": {"type": "number", "description": "Y-Koordinate"},
            },
            required=["x", "y"],
            func=input_control.move_mouse,
        ))
        self._add(Tool(
            name="scroll",
            description="Scrollt im aktiven Fenster.",
            parameters={"amount": {"type": "integer", "description": "Positiv = hoch, negativ = runter (z.B. -300)"}},
            required=["amount"],
            func=input_control.scroll,
        ))
        self._add(Tool(
            name="screenshot",
            description="Erstellt einen Screenshot und speichert ihn als PNG.",
            parameters={},
            required=[],
            func=lambda: screen_tools.take_screenshot(),
        ))
        self._add(Tool(
            name="read_screen",
            description="Liest den sichtbaren Bildschirminhalt per OCR als Text aus.",
            parameters={},
            required=[],
            func=lambda: screen_tools.read_screen_text(self.ocr_reader),
        ))
        self._add(Tool(
            name="look_at_screen",
            description=(
                "Macht einen Screenshot und zeigt ihn dir als Bild, damit du ihn visuell "
                "beschreiben/analysieren kannst (Fenster, Bilder, Diagramme, Farben, Layout). "
                "Nutze dieses Tool bei ALLEN Sicht-Fragen ('Was siehst du?', 'Was ist auf dem Bildschirm?')."
            ),
            parameters={
                "question": {"type": "string", "description": "Analyse-Auftrag, z.B. 'Beschreibe was zu sehen ist'"},
            },
            required=["question"],
            func=lambda question="Beschreibe den Bildschirminhalt.": screen_tools.capture_for_vision(question),
        ))
        self._add(Tool(
            name="set_setting",
            description=(
                "Aendert eine von Jarvis' eigenen Einstellungen selbst und speichert "
                "sie dauerhaft. Fuer 'Stell die Lautstaerke auf 80%', 'reduziere die "
                "Sprechgeschwindigkeit', 'deaktiviere Bestaetigungen', 'merk dir den "
                "Wake-Wort-Schwellwert 0.6'. Erlaubt: tts_volume, tts_rate, tts_pitch, tts_warmth, tts_enabled, "
                "tts_engine, tts_voice_id, piper_voice, tts_edge_voice, kokoro_voice, "
                "wake_word, wake_threshold, require_confirmation, "
                "history_limit, max_tokens, stt_language, language, auto_listen_on_start, autostart."
            ),
            parameters={
                "key": {"type": "string", "description": "Einstellungsname, z.B. 'tts_volume'"},
                "value": {"type": "string", "description": "Neuer Wert, z.B. '0.8' oder 'true'"},
            },
            required=["key", "value"],
            func=lambda key, value: settings_tools.set_setting(self.settings, key, value),
        ))
        self._add(Tool(
            name="set_voice",
            description=(
                "Aendert Jarvis' Sprach-Stimme, z.B. 'deine Stimme soll weiblich sein' "
                "oder 'nimm eine maennliche Stimme'. Erwartet 'weiblich', 'maennlich' "
                "oder (Teil eines) Stimmennamens. Waehlt automatisch eine passende "
                "neurale Piper-Stimme bzw. fallbacks auf eine Windows-Stimme."
            ),
            parameters={
                "preference": {"type": "string",
                               "description": "Geschlecht oder Name, z.B. 'weiblich'"},
            },
            required=["preference"],
            func=lambda preference: settings_tools.set_voice(self.settings, preference),
        ))
        self._add(Tool(
            name="ask_user",
            description=(
                "Stellt dem Nutzer EINE Rueckfrage und WARTET auf die Antwort, "
                "statt die Aufgabe abzubrechen. Nutze das mitten in einer "
                "mehrstufigen Aufgabe, wenn eine Angabe fehlt (Titel, Ordner, "
                "Datum, Auswahl) und du danach weitermachen kannst. Das Ergebnis "
                "ist die Antwort des Nutzers - arbeite damit direkt weiter."
            ),
            parameters={
                "frage": {"type": "string",
                          "description": "Die Frage, kurz und konkret"},
                "optionen": {"type": "string",
                             "description": ("Optional: moegliche Antworten, mit "
                                             "Komma getrennt")},
            },
            required=["frage"],
            func=lambda frage, optionen="": _ask_user(frage, optionen),
        ))
        self._add(Tool(
            name="get_latest_item",
            description=(
                "Oeffnet das NEUESTE Element - Datei ODER Ordner. Fuer 'oeffne den letzten "
                "Screenshot', 'was ist meine neueste Datei?', 'oeffne den zuletzt erstellten "
                "Ordner auf dem Desktop'. Durchsucht ZUERST E:\\Medal\\Clips und "
                "E:\\Medal\\Thumbnails, dann Desktop, Downloads, Bilder, Dokumente, Videos."
            ),
            parameters={
                "item_type": {"type": "string", "enum": ["datei", "ordner", "beides"],
                              "description": "Nach was suchen? Standard: beides"},
                "location": {"type": "string",
                             "description": "Ort: medal/clips/thumbnails/desktop/downloads/bilder/dokumente/videos oder Pfad. Leer = automatisch suchen"},
                "category": {"type": "string",
                             "description": "Optional: clip/screenshot/bild/foto/video/musik/text/pdf/zip/code filtert nach Dateityp"},
            },
            required=[],
            func=lambda item_type="beides", location="", category="":
                latest_item.get_latest_item(item_type, location, category),
        ))
        self._add(Tool(
            name="open_clip_or_screenshot",
            description=(
                "Oeffnet Clips (Medal-Videos) oder Screenshots nach Zeitangabe. "
                "Fuer 'oeffne den neuesten Clip', 'oeffne den Screenshot von gestern', "
                "'spiel den Clip von heute um 14 uhr ab', 'clip von vor 10 minuten'. "
                "Gib die Zeitangabe des Nutzers WOERTLICH als 'zeit' weiter; leer = "
                "die neueste Aufnahme. Sucht zuerst in E:\\Medal\\Clips/Thumbnails."
            ),
            parameters={
                "kategorie": {"type": "string",
                              "enum": ["clip", "video", "screenshot", "bild", ""],
                              "description": "Was oeffnen? Leer = alles Media"},
                "zeit": {"type": "string",
                         "description": "Deutsche Zeitangabe vom Nutzer, z.B. 'gestern um 20 uhr', 'vor 5 minuten', 'am freitag'. Leer = neueste"},
            },
            required=[],
            func=lambda kategorie="", zeit="":
                latest_item.open_media_at(kategorie, zeit),
        ))
        self._add(Tool(
            name="add_search_location",
            description=(
                "Merkt sich einen weiteren Ordner, der bei 'letzter/neuester Datei' "
                "dauerhaft mit durchsucht wird. Fuer 'Durchsuche auch D:\\Stuff' oder "
                "'Merke dir den Ordner ... als Suchort'."
            ),
            parameters={
                "path": {"type": "string", "description": "Ordner-Pfad, der kuenftig durchsucht wird"},
            },
            required=["path"],
            func=lambda path: latest_item.add_location(path),
        ))
        self._add(Tool(
            name="remove_search_location",
            description="Entfernt einen gemerkten Suchordner wieder aus der Suche.",
            parameters={
                "path": {"type": "string", "description": "Ordner-Pfad, der nicht mehr durchsucht wird"},
            },
            required=["path"],
            func=lambda path: latest_item.remove_location(path),
        ))
        self._add(Tool(
            name="list_search_locations",
            description="Zeigt alle zusatzlichen Suchordner, die Jarvis sich gemerkt hat.",
            parameters={},
            required=[],
            func=lambda: latest_item.list_locations(),
        ))
        self._add(Tool(
            name="set_brightness",
            description=(
                "Setzt die Bildschirmhelligkeit (alle Monitore) ueber Twinkle Tray "
                "(DDC/CI) auf einen Wert von 0-100%. Nutze das, wenn der Nutzer die "
                "Helligkeit aendern moechte, z.B. 'mache den Bildschirm dunkler' -> "
                "setze auf einen niedrigen Wert, oder 'Helligkeit auf 60%'."
            ),
            parameters={
                "level": {"type": "integer", "description": "Zielhelligkeit in Prozent (0-100), z.B. 60"},
            },
            required=["level"],
            func=screen_tools.set_brightness,
        ))
        self._add(Tool(
            name="adjust_brightness",
            description=(
                "Aendert die Bildschirmhelligkeit (alle Monitore) relativ ueber Twinkle Tray, "
                "z.B. 'mache es heller' (+10) oder 'dunkler' (-15)."
            ),
            parameters={
                "delta": {"type": "integer", "description": "Relative Aenderung in Prozent, positiv = heller, negativ = dunkler, z.B. +10 oder -15"},
            },
            required=["delta"],
            func=screen_tools.adjust_brightness,
        ))
        self._add(Tool(
            name="get_brightness",
            description=(
                "Liest die Bildschirmhelligkeit aller Monitore (0-100) ueber WMI."
            ),
            parameters={},
            required=[],
            func=screen_tools.get_brightness,
        ))
        # Neue offizielle Gedaechtnis-Tools (jarvis.memory, SQLite+FTS5).
        # keep old names remember/recall/forget_memory als Komfort-Alias
        # Reimport aus dem Shim, damit ein Detail-String bleibt.
        self._add(Tool(
            name="memory_save",
            description=(
                "Speichert eine Information DAUERHAFT (Langzeit-Gedaechtnis). "
                "Fuer 'Merke dir, dass ich ...' / 'Mein Name ist ...' / 'Speichere ...'."
                "key_or_topic = Stichwort (z.B. 'Name', 'Lieblingsfarbe'), "
                "content = Inhalt, tags = optionale Schlagworte (Komma-getrennt)."
            ),
            parameters={
                "key_or_topic": {"type": "string",
                                 "description": "Stichwort/Thema, unter dem gespeichert wird"},
                "content": {"type": "string", "description": "Der zu merkende Inhalt"},
                "tags": {"type": "string",
                         "description": "Optional, Komma-getrennte Schlagworte"},
            },
            required=["key_or_topic", "content"],
            func=lambda key_or_topic, content, tags="":
                memory_store.remember(key_or_topic, content, tags),
        ))
        self._add(Tool(
            name="memory_search",
            description=(
                "Durchsucht das Gedaechtnis (Langzeit + aktueller Kontext) nach "
                "passenden Erinnerungen. Fuer 'Weisst du noch ...?' / 'Was weisst du "
                "ueber mich?' / 'Was habe ich dir gemerkt zu X?'."
            ),
            parameters={
                "query": {"type": "string",
                          "description": "Suchbegriff/e zum Thema"},
                "limit": {"type": "integer",
                          "description": "Optional, maximale Trefferanzahl (Standard 5)"},
            },
            required=["query"],
            func=lambda query, limit=5: memory_store.recall(query, limit),
        ))
        self._add(Tool(
            name="remember",
            description=(
                "Speichert eine Information DAUERHAFT und ueberlebt den Neustart "
                "(Langzeit-Gedaechtnis). Fuer 'Merke dir, dass ich ...' / 'Mein Name ist ...'. "
                "subject = Stichwort (z.B. 'Name', 'Lieblingsfarbe'), detail = Inhalt."
            ),
            parameters={
                "subject": {"type": "string", "description": "Stichwort, unter dem gespeichert wird"},
                "detail": {"type": "string", "description": "Der zu merkende Inhalt"},
            },
            required=["subject", "detail"],
            func=lambda subject, detail: memory_store.remember(subject, detail),
        ))
        self._add(Tool(
            name="recall",
            description=(
                "Liest das Langzeit-Gedaechtnis aus. Ohne Stichwort alles, sonst "
                "passende Eintraege. Fuer 'Weisst du noch ...?' / 'Was weisst du ueber mich?'."
            ),
            parameters={
                "subject": {"type": "string", "description": "Optional: Stichwort zur Suche"},
            },
            required=[],
            func=lambda subject="": memory_store.recall(subject),
        ))
        self._add(Tool(
            name="forget_memory",
            description="Loescht einen Eintrag aus dem Langzeit-Gedaechtnis.",
            parameters={
                "subject": {"type": "string", "description": "Stichwort/Wort des zu loeschenden Eintrags"},
            },
            required=["subject"],
            func=lambda subject: memory_store.forget_memory(subject),
        ))
        self._add(Tool(
            name="read_clipboard",
            description="Liest den Inhalt der Zwischenablage aus.",
            parameters={},
            required=[],
            func=lambda: screen_tools.read_clipboard(),
        ))
        self._add(Tool(
            name="get_active_window",
            description="Gibt den Titel des aktuell aktiven Fensters zurueck.",
            parameters={},
            required=[],
            func=lambda: screen_tools.active_window_title(),
        ))
        self._add(Tool(
            name="list_files",
            description=(
                "Listet Dateien REKURSIV in einem Ordner und allen Unterordnern "
                "auf (optional mit Suchbegriff/Glob). Ohne path: Workspace; mit "
                "query ohne path: alle erlaubten Benutzerordner. Zeigt Pfad, "
                "Groesse und Datum. Fuer gezielte Namens-/Inhaltssuche search_files."
            ),
            parameters={
                "path": {"type": "string", "description": "Ordner, z.B. 'Dokumente', '%USERPROFILE%\\Downloads' oder '~'"},
                "query": {"type": "string", "description": "Optionaler Filter, z.B. 'rechnung', '*.pdf', 'urlaub 2026'"},
                "content": {"type": "boolean", "description": "true = auch im Textinhalt suchen (langsamer)"},
                "max_results": {"type": "integer", "description": "Maximale Trefferzahl (1-1000, Standard 250)"},
                "ext": {"type": "string", "description": "Optionale Dateierweiterung fuer Treffer, z.B. '.pdf' (ohne Punkt)"},
                "since": {"type": "string", "description": "Optional: Datum ab (ISO, z.B. '2026-10-01') - Dateien ab diesem Zeitpunkt"},
                "min_size": {"type": "integer", "description": "Optionale Mindestgroesse der Dateien in Bytes"},
            },
            required=[],
            func=file_tools.list_workspace_files,
        ))
        self._add(Tool(
            name="search_files",
            description=(
                "Sucht REKURSIV nach Dateien auf dem PC (Name/Pfad, optional "
                "Inhalt) und liefert Treffer mit Pfad, Groesse und Datum. Ohne "
                "path werden Arbeitsordner, Dokumente, Desktop, Downloads, "
                "Bilder, Musik und Videos durchsucht. Fuer 'suche Datei X', "
                "'wo liegt X', 'finde *.pdf'. Bei mehr als 25 Treffern wird "
                "automatisch ein Suchbericht im Workspace gespeichert und nur "
                "die kurze Referenz zurueckgegeben."
            ),
            parameters={
                "query": {"type": "string", "description": "Suchbegriff oder Glob, z.B. 'rechnung', '*.pdf', 'projekt plan'"},
                "path": {"type": "string", "description": "Optional: nur diesen Ordner durchsuchen, z.B. 'Downloads'"},
                "content": {"type": "boolean", "description": "true = auch Textinhalt durchsuchen"},
                "max_results": {"type": "integer", "description": "Maximale Trefferzahl (1-1000, Standard 60, konfigurierbar via search_max_results)"},
                "ext": {"type": "string", "description": "Optionale Dateierweiterung fuer Treffer, z.B. '.pdf' (ohne Punkt)"},
                "since": {"type": "string", "description": "Optional: Datum ab (ISO, z.B. '2026-10-01') - Dateien ab diesem Zeitpunkt"},
                "min_size": {"type": "integer", "description": "Optionale Mindestgroesse der Dateien in Bytes"},
            },
            required=["query"],
            func=file_tools.search_files,
            # Eine Dateisuche ist nach dem Treffer erledigt: keine zweite
            # LLM-Runde noetig (spart ~1 s). Der Agent kuerzt die Ausgabe
            # fuer die Sprachausgabe (siehe _file_result_answer).
            terminal=True,
        ))
        self._add(Tool(
            name="read_file",
            description=(
                "Liest eine Textdatei aus dem Arbeitsverzeichnis (.txt, .json, .py, .md, .csv, ...). "
                "Relative Pfade beziehen sich auf den Workspace."
            ),
            parameters={"path": {"type": "string", "description": "Dateipfad, z.B. 'notizen.txt' oder 'projekte/app.py'"}},
            required=["path"],
            func=file_tools.read_file,
        ))
        self._add(Tool(
            name="write_file",
            description=(
                "Erstellt oder ueberschreibt eine Textdatei (.txt, .json, .py, .md, "
                ".csv, .html, .css, .js, ...). Erlaubt im Arbeitsordner sowie in "
                "Dokumente, Desktop, Downloads, Bilder, Musik, Videos. "
                "%USERPROFILE%\\Documents\\seite.html wird aufgeloest. "
                "Fuer lange Dateien: hier den ersten Teil schreiben, Rest mit "
                "append_file anhaengen."
            ),
            parameters={
                "path": {"type": "string", "description": "Dateipfad, z.B. 'notizen.txt' oder '%USERPROFILE%\\Documents\\seite.html'"},
                "content": {"type": "string", "description": "Dateiinhalt (bei sehr langen Dateien nur der erste Teil)"},
            },
            required=["path", "content"],
            func=file_tools.write_file,
        ))
        self._add(Tool(
            name="append_file",
            description=("Haengt Text an eine Datei an (legt sie bei Bedarf an). Fuer den "
                         "zweiten und alle weiteren Teile einer langen Datei."),
            parameters={
                "path": {"type": "string", "description": "Dateipfad, z.B. 'notizen.txt'"},
                "content": {"type": "string", "description": "Anzuhaengender Text"},
            },
            required=["path", "content"],
            func=file_tools.append_file,
        ))
        self._add(Tool(
            name="create_folder",
            description="Erstellt einen neuen Ordner (inkl. Unterordner) im Arbeitsverzeichnis.",
            parameters={"path": {"type": "string", "description": "Ordnerpfad, z.B. 'projekte/webapp'"}},
            required=["path"],
            func=file_tools.create_folder,
        ))
        self._add(Tool(
            name="move_file",
            description="Verschiebt oder benennt eine Datei innerhalb des Arbeitsverzeichnisses um.",
            parameters={
                "source": {"type": "string", "description": "Quelldatei, z.B. 'entwurf.txt'"},
                "destination": {"type": "string", "description": "Zielpfad, z.B. 'projekte/finale.txt'"},
            },
            required=["source", "destination"],
            func=file_tools.move_file,
        ))
        self._add(Tool(
            name="delete_file",
            description="Loescht eine Datei im Arbeitsverzeichnis (erfordert Bestaetigung).",
            parameters={"path": {"type": "string", "description": "Zu loeschende Datei, z.B. 'alt.txt'"}},
            required=["path"],
            func=file_tools.delete_file,
            risky=True,
            confirm_template="Datei '{path}' wirklich endgueltig loeschen?",
        ))
        self._add(Tool(
            name="copy_file",
            description=(
                "Kopiert eine Datei an einen neuen Zielpfad im erlaubten Bereich "
                "(Arbeitsverzeichnis oder Benutzerordner). Es wird NICHT "
                "ueberschrieben - das Ziel muss noch nicht existieren. Fuer "
                "'kopiere Datei X nach Y'."
            ),
            parameters={
                "source": {"type": "string", "description": "Quelldatei, z.B. 'entwurf.txt'"},
                "destination": {"type": "string", "description": "Zielpfad, z.B. 'projekte/final.txt'"},
            },
            required=["source", "destination"],
            func=file_tools.copy_file,
            tier=TIER_MODIFY,
        ))
        self._add(Tool(
            name="rename_file",
            description=(
                "Umbenennt eine Datei (Quell -> Ziel; das Ziel darf nicht "
                "existieren). Fuer 'benenne Datei X nach Y'."
            ),
            parameters={
                "source": {"type": "string", "description": "Quelldatei, z.B. 'entwurf.txt'"},
                "destination": {"type": "string", "description": "Neuer Zielpfad, z.B. 'projekte/final.txt'"},
            },
            required=["source", "destination"],
            func=file_tools.rename_file,
            tier=TIER_MODIFY,
        ))
        self._add(Tool(
            name="move_to_recycle_bin",
            description=(
                "Verschiebt eine Datei in den Windows-Papierkorb (Sicher, kein "
                "endgueltiges Loeschen). Fuer 'in den Papierkorb verschieben'."
            ),
            parameters={
                "source": {"type": "string", "description": "Datei, die in den Papierkorb verschoben werden soll, z.B. 'alt.txt'"},
            },
            required=["source"],
            func=file_tools.move_to_recycle_bin,
            tier=TIER_DESTRUCTIVE,
            confirm_template="Datei '{source}' wirklich in den Papierkorb verschieben?",
        ))
        self._add(Tool(
            name="zip_files",
            description=(
                "Packt eine oder mehrere Dateien in eine ZIP-Datei im "
                "Arbeitsverzeichnis (Backup). Fuer 'packe die Dateien X und Y "
                "in eine Zip'."
            ),
            parameters={
                "paths": {"type": "array", "items": {"type": "string"},
                          "description": "Zu packende Dateien, z.B. ['entwurf.txt', 'projekte/app.py']"},
            },
            required=["paths"],
            func=file_tools.zip_files,
            tier=TIER_MODIFY,
        ))
        self._add(Tool(
            name="unzip_file",
            description=(
                "Entpackt eine ZIP-Datei in einen Ordner im erlaubten Bereich. "
                "Ueberwiegende Dateien werden NICHT ersetzt; begrenzte "
                "Eintraege/Groesse. Fuer 'packe ... und entpacke in Ordner X'."
            ),
            parameters={
                "zippfad": {"type": "string", "description": "Pfad zur Zip-Datei, z.B. 'jarvis_backup_20260101_120000.zip'"},
                "zielordner": {"type": "string", "description": "Zielordner, z.B. 'projekte/backup' oder 'Dokumente'"},
            },
            required=["zippfad", "zielordner"],
            func=file_tools.unzip_file,
            tier=TIER_MODIFY,
        ))
        self._add(Tool(
            name="find_duplicates",
            description=(
                "Sucht Duplikate (gleiche Inhalte) innerhalb eines Ordners - "
                "read-only, fuehrt keine Dateien aus."
            ),
            parameters={
                "zielordner": {"type": "string", "description": "Ordner zum Durchsuchen, z.B. 'Dokumente' oder 'Downloads'"},
                "mode": {"type": "string", "description": "Suchmodus; nur 'hash' (Standard)"},
            },
            required=["zielordner"],
            func=file_tools.find_duplicates,
            tier=TIER_READ,
        ))
        self._add(Tool(
            name="binary_info",
            description=(
                "Erkennt Dateiformat/Groesse anhand von Dateisignaturen/Headern "
                "(read-only, Metadaten). Fuer Binärdateien und Dateitypen. "
                "'was ist das fuer eine Datei X', 'welches Format hat Datei X'."
            ),
            parameters={"path": {"type": "string", "description": "Dateipfad, z.B. 'ordner/bild.png'"}},
            required=["path"],
            func=file_tools.binary_info,
            tier=TIER_READ,
        ))
        self._add(Tool(
            name="list_audio_apps",
            description="Listet alle Apps mit aktiver Audio-Ausgabe inkl. aktueller Lautstaerke auf.",
            parameters={},
            required=[],
            func=lambda: app_control_extra.list_audio_apps(),
        ))
        self._add(Tool(
            name="set_app_volume",
            description=(
                "Setzt die Lautstaerke einer einzelnen laufenden App (0-100), "
                "unabhaengig von der Gesamtsystem-Lautstaerke. Die App muss gerade Ton abspielen."
            ),
            parameters={
                "app_name": {"type": "string", "description": "App-/Prozessname, z.B. 'Spotify' oder 'chrome'"},
                "volume": {"type": "integer", "description": "Lautstaerke 0-100"},
            },
            required=["app_name", "volume"],
            func=app_control_extra.set_app_volume,
        ))
        self._add(Tool(
            name="mute_app",
            description="Stellt eine einzelne App stumm (muted='on') oder schaltet ihren Ton wieder an ('off').",
            parameters={
                "app_name": {"type": "string", "description": "App-/Prozessname, z.B. 'Spotify'"},
                "muted": {"type": "string", "enum": ["on", "off"], "description": "'on' = stumm, 'off' = Ton an"},
            },
            required=["app_name", "muted"],
            func=app_control_extra.mute_app,
        ))
        self._add(Tool(
            name="set_active_window_volume",
            description=(
                "Setzt die Lautstaerke des AKTUELL sichtbaren/aktiven Fensters (z.B. Browser wie "
                "Brave/Chrome), ohne den App-Namen zu nennen. Die App muss gerade Ton abspielen."
            ),
            parameters={
                "volume": {"type": "number", "description": "Lautstaerke 0-100"},
            },
            required=["volume"],
            func=app_control_extra.set_active_window_volume,
        ))
        self._add(Tool(
            name="set_system_volume",
            description="Setzt die SYSTEM-Master-Lautstaerke (0-100) von Windows, also ALLES - nicht nur eine App. Z.B. 'mache den PC leiser' oder 'stelle Systemlautstaerke auf 30%'.",
            parameters={
                "volume": {"type": "number", "description": "Lautstaerke 0-100"},
            },
            required=["volume"],
            func=app_control_extra.set_system_volume,
        ))
        self._add(Tool(
            name="get_system_volume",
            description="Liest die aktuelle SYSTEM-Master-Lautstaerke (0-100) und ob das System stumm ist.",
            parameters={},
            required=[],
            func=app_control_extra.get_system_volume,
        ))
        self._add(Tool(
            name="mute_system",
            description="Schaltet den gesamten System-Ton stumm ('on') oder wieder an ('off').",
            parameters={
                "muted": {"type": "string", "enum": ["on", "off"], "description": "'on' = stumm, 'off' = Ton an"},
            },
            required=["muted"],
            func=app_control_extra.mute_system,
        ))
        self._add(Tool(
            name="set_radio",
            description="Schaltet WLAN oder Bluetooth ein oder aus.",
            parameters={
                "device": {"type": "string", "enum": ["wlan", "bluetooth"], "description": "Funkschnittstelle"},
                "enabled": {"type": "string", "enum": ["on", "off"], "description": "'on' = einschalten, 'off' = ausschalten"},
            },
            required=["device", "enabled"],
            func=app_control_extra.set_radio,
            risky=True,
            confirm_template="{device} soll '{enabled}' geschaltet werden. Fortfahren?",
        ))
        self._add(Tool(
            name="media_control",
            description=(
                "Steuert Musik/Medien (z.B. Spotify): Wiedergabe starten/pausieren, "
                "Song ueberspringen (next), vorheriger Song (previous), vorspulen/"
                "zurueckspulen (forward/back mit amount in Sekunden), Lautstaerke."
            ),
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["play_pause", "next", "previous", "forward", "back",
                             "volume_up", "volume_down", "mute"],
                    "description": ("Aktion: 'next' = Song ueberspringen, 'previous' = "
                                    "vorheriger Song, 'forward'/'back' = spulen, "
                                    "'play_pause' = starten/pausieren"),
                },
                "amount": {
                    "type": "integer",
                    "description": "Sekunden zum Spulen (nur bei forward/back, Standard 10)",
                },
            },
            required=["action"],
            func=system_tools.media_control,
        ))
        self._add(Tool(
            name="window_control",
            description="Steuert das aktive Fenster: Vollbild (F11), maximieren, minimieren, Fensterwechsel, Desktop anzeigen oder schliessen.",
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["fullscreen", "maximize", "minimize", "switch_window", "show_desktop", "close"],
                    "description": "Aktion, z.B. 'fullscreen' fuer Vollbild",
                },
            },
            required=["action"],
            func=system_tools.window_control,
            risk_check=lambda a: False,
            confirm_template="Das aktive Fenster soll geschlossen werden ({action}). Fortfahren?",
        ))
        self._add(Tool(
            name="focus_window",
            description=(
                "Holt ein bestimmtes Programmfenster in den Vordergrund (anhand eines "
                "Titelteils), z.B. 'hol Chrome nach vorne' oder 'zeig Spotify'."
            ),
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Chrome', 'Spotify'"},
            },
            required=["title"],
            func=system_tools.focus_window,
            risk_check=lambda a: False,
        ))
        self._add(Tool(
            name="move_window_to_monitor",
            description=(
                "Verschiebt ein Programmfenster auf einen bestimmten Bildschirm, "
                "z.B. 'zieh Chrome auf Bildschirm 2' oder 'verschiebe Spotify auf den "
                "zweiten Monitor'. monitor: '1'/'primary' oder '2'/'secondary'."
            ),
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Chrome'"},
                "monitor": {"type": "string", "description": "Zielmonitor: '1'/'primary' oder '2'/'secondary'"},
            },
            required=["title", "monitor"],
            func=system_tools.move_window_to_monitor,
            risk_check=lambda a: False,
        ))
        self._add(Tool(
            name="maximize_window",
            description=(
                "Maximiert ein bestimmtes Programmfenster (anhand eines Titelteils), "
                "z.B. 'maximiere Chrome' oder 'mach Spotify gross'."
            ),
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Chrome'"},
            },
            required=["title"],
            func=system_tools.maximize_window,
            risk_check=lambda a: False,
        ))
        self._add(Tool(
            name="minimize_window",
            description=(
                "Minimiert ein bestimmtes Programmfenster (anhand eines Titelteils), "
                "z.B. 'minimiere Discord'."
            ),
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Discord'"},
            },
            required=["title"],
            func=system_tools.minimize_window,
            risk_check=lambda a: False,
        ))
        self._add(Tool(
            name="restore_window",
            description=(
                "Stellt ein minimiertes/maximiertes Fenster in Normalgroesse wieder her, "
                "z.B. 'mache Chrome wieder normal'."
            ),
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Chrome'"},
            },
            required=["title"],
            func=system_tools.restore_window,
            risk_check=lambda a: False,
        ))
        self._add(Tool(
            name="media_seek",
            description=(
                "Spult Medien vor oder zurueck (YouTube/Videoprodukte): positive Sekunden = "
                "vor, negative = zurueck, z.B. 'spule 30 Sekunden vor' oder 'spule 10 zurueck'. "
                "Pro Schritt ca. 5 s."
            ),
            parameters={
                "seconds": {"type": "number", "description": "Sekunden: positiv = vor, negativ = zurueck, z.B. 30 oder -10"},
            },
            required=["seconds"],
            func=system_tools.media_seek,
        ))
        self._add(Tool(                name="system_info",
                description=("Kompletter PC-Stand in EINEM Aufruf: Prozessor (Name, Kerne, Takt, "
                             "Auslastung), Grafikkarte (Auslastung, VRAM, Temperatur), RAM und "
                             "Auslagerung, alle Datentraeger, Akku und Laufzeit. Fuer jede Frage nach "
                             "CPU, GPU, RAM, Speicherplatz, Temperatur oder Systemzustand."),
            parameters={},
            required=[],
            func=system_tools.system_info,
        ))
        self._add(Tool(
            name="battery_status",
            description="Zeigt den Akkustand (Prozent und ob geladen wird) oder ob der PC keinen Akku hat.",
            parameters={},
            required=[],
            func=system_tools.battery_status,
        ))
        self._add(Tool(
            name="get_clock",
            description="Sagt die aktuelle Uhrzeit und das Datum (z.B. 'wie spaet ist es?').",
            parameters={},
            required=[],
            func=system_tools.get_clock,
            # Das Ergebnis ist schon ein fertiger Satz - ein zweiter
            # LLM-Durchlauf nur zum Umformulieren kostet ~1,3 s ohne Nutzen.
            terminal=True,
        ))
        self._add(Tool(
            name="self_check",
            description=(
                "Selbsttest von Jarvis: prueft Modell und ob es ueber die API "
                "oder lokal laeuft, die Verbindung zum Modell, Spracherkennung, "
                "Stimme, Mikrofon, Gedaechtnis und die letzten Fehler im Log. "
                "Fuer 'pruef dich mal', 'laeuft bei dir alles?', 'bist du lokal "
                "oder online?', 'irgendwas stimmt nicht mit dir'."
            ),
            parameters={},
            required=[],
            func=self_diagnosis.self_check,
            # Fertiger Bericht - direkt vorlesen statt umformulieren.
            terminal=True,
        ))
        self._add(Tool(
            name="notify",
            description=(
                "Zeigt eine Toast-Benachrichtigung an (Guardian-Warnung, "
                "Reminder, Fokus-Ende). Der Inhalt wird begrenzt und "
                "bereinigt angezeigt."
            ),
            parameters={
                "title": {"type": "string",
                          "description": "Kurzer Titel der Benachrichtigung."},
                "text": {"type": "string",
                         "description": "Beschreibung der Benachrichtigung."},
                "app_id": {"type": "string",
                           "description": "App-Kontext/Kennung der Benachrichtigung, z.B. 'guardian'."},
            },
            required=["title", "text", "app_id"],
            func=system_tools.notify,
            tier=TIER_MODIFY,
        ))
        # ---------------- Presets (Makros) ----------------
        def _apply_preset(name: str) -> Tuple[bool, str]:
            from jarvis.tools import presets as preset_store

            n = preset_store.lookup_key(name)
            alle_namen = [x.lower() for x in preset_store.preset_names()]
            if n.lower() not in alle_namen:
                bekannt = ", ".join(preset_store.preset_names()) or "noch keine"
                return False, f"Preset '{n}' existiert nicht. Vorhanden: {bekannt}."
            steps = preset_store.get_steps(n)
            if not steps:
                return False, f"Preset '{n}' ist leer."
            ergebnis = []
            ok_all = True
            for i, schritt in enumerate(steps, 1):
                tool = schritt.get("tool", "")
                args = dict(schritt.get("args", {}) or {})
                # Job 4.2: Kein execute() mehr ohne Quellen-Kontext - jeder
                # Schritt erbt die Quelle des Preset-Aufrufs. Ein Preset darf
                # keine Berechtigungs-Umgehung sein: Bestaetigung/Berech-
                # tigung gilt fuer jede konkrete Aktion im Preset.
                ok, msg = self.execute(tool, args)
                ergebnis.append(f"{i}. {tool}: " + ("ok" if ok else f"FEHLER: {msg}"))
                ok_all = ok_all and ok
            status = "angewendet" if ok_all else "teilweise fehlgeschlagen"
            return ok_all, f"Preset '{n}' {status}: " + " | ".join(ergebnis)

        self._add(Tool(
            name="create_preset",
            description=(
                "Erstellt ein NAMED-PRESET (Makro) mit einem Merkmal wie 'schlafen', "
                "'gaming', 'arbeit'. Danach Schritte mit add_to_preset hinzufuegen. "
                "WICHTIG: Rufe IMMER das Tool create_preset auf - nie nur im Text "
                "bestaetigen. Ausloesen sagt der Nutzer spaeter nur 'preset <name>'."
            ),
            parameters={"name": {"type": "string",
                                 "description": "Kurzer Name, z.B. 'schlafen'"}},
            required=["name"],
            func=presets.create_preset,
        ))
        self._add(Tool(
            name="apply_preset",
            description=(
                "Fuehrt ein gespeichertes Preset (Makro) Schritt fuer Schritt SOFORT "
                "aus. Wenn der Nutzer 'preset <name>' oder 'aktiviere preset <name>' "
                "sagt, rufe IMMER dieses Tool auf - nie nur im Text antworten. "
                "Vorhandene Namen bei Unsicherheit per list_presets pruefen."
            ),
            parameters={"name": {"type": "string",
                                 "description": "Preset-Name, z.B. 'schlafen'"}},
            required=["name"],
            func=_apply_preset,
        ))
        self._add(Tool(
            name="delete_preset",
            description="Loescht ein Preset.",
            parameters={"name": {"type": "string", "description": "Preset-Name"}},
            required=["name"],
            func=presets.delete_preset,
        ))
        self._add(Tool(
            name="add_to_preset",
            description=(
                "Haengt EINEN Schritt an ein Preset an. tool = Name eines existierenden "
                "Tools, arguments = dessen Parameter als JSON-Text. Beispiel fuer "
                "'Licht auf 0': add_to_preset('schlafen','set_brightness',"
                "'{\"level\": 0}'). Beispiel Brave: "
                "add_to_preset('schlafen','open_app','{\"name\": \"Brave\"}'). "
                "Bei mehreren Wuenschen diese Tool MEHRFACH nacheinander aufrufen."
            ),
            parameters={
                "name": {"type": "string", "description": "Preset-Name"},
                "tool": {"type": "string",
                         "description": "Tool-Name des Schritts (aus dieser Tool-Liste)"},
                "arguments": {"type": "string",
                              "description": "Parameter als JSON, z.B. '{\"level\": 0}'"},
            },
            required=["name", "tool", "arguments"],
            func=presets.add_to_preset,
        ))
        self._add(Tool(
            name="remove_from_preset",
            description="Entfernt einen Schritt (Nummer siehe show_preset) aus einem Preset.",
            parameters={
                "name": {"type": "string", "description": "Preset-Name"},
                "nummer": {"type": "integer", "description": "Schritt-Nummer, ab 1"},
            },
            required=["name", "nummer"],
            func=presets.remove_step,
        ))
        self._add(Tool(
            name="show_preset",
            description="Zeigt alle Schritte eines Presets im Detail.",
            parameters={"name": {"type": "string", "description": "Preset-Name"}},
            required=["name"],
            func=presets.show_preset,
        ))
        self._add(Tool(
            name="list_presets",
            description="Listet alle gespeicherten Presets mit Schrittanzahl auf.",
            parameters={},
            required=[],
            func=presets.list_presets,
        ))
        self._add(Tool(
            name="move_windows_to_monitor",
            description=(
                "Verschiebt ALLE Fenster von einem Bildschirm auf einen anderen "
                "(1=Hauptbildschirm). Z.B. fuer Preset-Schritte 'alles auf Bildschirm 2'."
            ),
            parameters={
                "von": {"type": "integer", "description": "Quell-Bildschirm (1=prim\u00e4r)"},
                "nach": {"type": "integer", "description": "Ziel-Bildschirm"},
            },
            required=["von", "nach"],
            func=system_tools.move_windows_to_monitor,
        ))
        self._add(Tool(
            name="close_all_apps",
            description=(
                "Schliesst ALLE laufenden App-Fenster auf einmal (ausser Jarvis und "
                "System). Fuer Stromspar-Presets: 'mach alle apps zu'."
            ),
            parameters={},
            required=[],
            func=system_tools.close_all_apps,
        ))
        self._add(Tool(
            name="list_voices",
            description=(
                "Listet Jarvis' verfuegbare neuronale Stimmen (Piper) und erklaert, "
                "wie man weitere Stimmen herunterlaedt. Fuer 'welche Stimmen gibt es?'."
            ),
            parameters={},
            required=[],
            func=system_tools.list_voices,
        ))
        self._add(Tool(
            name="lock_computer",
            description="Sperrt den Windows-PC sofort (Win+L).",
            parameters={},
            required=[],
            func=system_tools.lock_computer,
        ))
        self._add(Tool(
            name="power_action",
            description=(
                "Schaltet den PC in einen Zustand: 'sleep' (Energiesparmodus), "
                "'hibernate' (Ruhezustand), 'restart' (neu starten), 'shutdown' "
                "(herunterfahren) oder 'logoff' (abmelden). Bei 'shutdown' und "
                "'restart' kann eine Verzoegerung in Minuten angegeben werden "
                "(sonst gilt der Standard-Abschalt-Timer aus den Einstellungen)."
            ),
            parameters={
                "action": {"type": "string", "enum": ["sleep", "hibernate", "restart", "shutdown", "logoff"],
                           "description": "Zustand, z.B. 'shutdown'"},
                "delay_min": {"type": "integer", "description":
                              "Verzoegerung in Minuten vor Herunterfahren/Neustart "
                              "(0 oder weglassen = sofort bzw. Standard-Timer)"},
            },
            required=["action"],
            func=system_tools.power_action,
            risky=True,
            confirm_template="PC soll '{action}' werden. Wirklich fortfahren?",
        ))
        self._add(Tool(
            name="set_theme",
            description="Stellt das Windows-Design auf Hell oder Dunkel um.",
            parameters={
                "mode": {"type": "string", "enum": ["light", "dark"],
                         "description": "'light' (hell) oder 'dark' (dunkel)"},
            },
            required=["mode"],
            func=system_tools.set_theme,
        ))
        self._add(Tool(
            name="set_wallpaper",
            description="Setzt ein Bild als Windows-Desktop-Hintergrund.",
            parameters={
                "path": {"type": "string", "description": "Pfad zur Bilddatei, z.B. 'C:\\\\Bilder\\\\hintergrund.jpg'"},
            },
            required=["path"],
            func=system_tools.set_wallpaper,
        ))
        self._add(Tool(
            name="set_microphone_mute",
            description="Schaltet das Mikrofon stumm ('on'/'an') oder wieder an ('off'/'aus') - praktisch fuer Privatsphaere.",
            parameters={
                "state": {"type": "string", "enum": ["on", "off", "an", "aus"],
                          "description": "'on'/'an' = stumm, 'off'/'aus' = Ton an"},
            },
            required=["state"],
            func=system_tools.set_microphone_mute,
        ))
        self._add(Tool(
            name="close_window",
            description="Schliesst ein bestimmtes Fenster (anhand eines Titelteils), z.B. 'schliesse Chrome'.",
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Chrome'"},
            },
            required=["title"],
            func=system_tools.close_window,
            risky=False,
        ))
        self._add(Tool(
            name="list_windows",
            description="Listet alle aktuell sichtbaren Fenster auf (Titel).",
            parameters={},
            required=[],
            func=system_tools.list_windows,
        ))
        # ---------------- Prozessverwaltung / UI-Automation ----------------
        self._add(Tool(
            name="list_processes",
            description=(
                "Listet laufende Windows-Prozesse mit PID, Prozessname, CPU-Last, "
                "Arbeitsspeicher und Status auf. Optional nach Name/PID/Benutzer "
                "suchen. Markiert kritische bzw. geschuetzte Systemprozesse. "
                "Fuer 'zeig mir die Prozesse', 'welche Prozesse laufen?'."
            ),
            parameters={
                "query": {"type": "string",
                          "description": "Optionaler Filter nach Prozessname, PID oder Benutzer"},
                "limit": {"type": "integer",
                          "description": "Maximale Trefferzahl (1-200, Standard 50)"},
            },
            required=[],
            func=process_tools.list_processes,
        ))
        self._add(Tool(
            name="find_processes",
            description=(
                "Sucht laufende Prozesse anhand eines Namens/Teilnamens und liefert "
                "die konkreten PIDs. Bei mehreren gleichnamigen Prozessen werden alle "
                "PIDs angezeigt; fuer das Beenden muss die gewuenschte PID eindeutig "
                "gewaehlt werden. Fuer 'suche Prozess chrome', 'welche PID hat Discord?'."
            ),
            parameters={
                "name": {"type": "string",
                         "description": "Prozessname oder Teilname, z.B. 'chrome'"},
                "limit": {"type": "integer",
                          "description": "Maximale Trefferzahl (1-100, Standard 25)"},
            },
            required=["name"],
            func=process_tools.find_processes,
        ))
        self._add(Tool(
            name="kill_process",
            description=(
                "Beendet GENAU den Prozess mit der angegebenen PID, nachdem Name und "
                "PID in der Bestaetigung angezeigt wurden. Niemals fuer kritische "
                "Systemprozesse. Vorher find_processes/list_processes nutzen, bei "
                "mehreren Treffern die PID erfragen. Kein Beenden per Name, keine "
                "Kill-Schleife. Fuer 'beende Prozess mit PID 1234'."
            ),
            parameters={
                "pid": {"type": "integer", "description": "Eindeutige Prozess-ID"},
                "expected_name": {"type": "string",
                                  "description": "Prozessname aus der vorherigen Auflistung, z.B. 'chrome.exe'"},
            },
            required=["pid", "expected_name"],
            func=process_tools.kill_process,
            risky=True,
            confirm_template=process_tools.kill_process_confirmation,
        ))
        self._add(Tool(
            name="get_ui_state",
            description=(
                "Liest den Zustand des aktiven oder eines benannten Fensters und "
                "optional eines UI-Elements: Titel, Control-Typ, Name, Aktiviert-Status, "
                "Wert und Position. Fuer die Verifikation nach UI-Aktionen."
            ),
            parameters={
                "window_title": {"type": "string",
                                 "description": "Optionaler Fenstertitel(-teil); leer = aktives Fenster"},
                "name": {"type": "string",
                         "description": "Optionaler Elementname zur Zustandspruefung"},
                "automation_id": {"type": "string",
                                  "description": "Optional: AutomationId, falls das Element keinen Namen hat"},
                "control_type": {"type": "string",
                                 "description": "Optional, z.B. 'Button' oder 'Edit'"},
                "exact": {"type": "boolean",
                          "description": "true = Name exakt vergleichen (Standard false)"},
            },
            required=[],
            func=ui_automation.get_ui_state,
        ))
        self._add(Tool(
            name="list_ui_elements",
            description=(
                "Erkennt die UI-Elemente des aktiven/angegebenen Fensters ueber echte "
                "Windows-UI-Automation: Buttons, Textfelder, Menues und andere Controls "
                "mit Name, Typ, AutomationId und Status. Keine festen Koordinaten."
            ),
            parameters={
                "window_title": {"type": "string",
                                 "description": "Optionaler Fenstertitel(-teil); leer = aktives Fenster"},
                "max_depth": {"type": "integer",
                              "description": "Maximale Baumtiefe (1-6, Standard 4)"},
                "max_items": {"type": "integer",
                              "description": "Maximale Elementzahl (1-200, Standard 80)"},
                "interactive_only": {"type": "boolean",
                                     "description": "true = nur bedienbare Controls (Standard true)"},
            },
            required=[],
            func=ui_automation.list_ui_elements,
        ))
        self._add(Tool(
            name="find_ui_element",
            description=(
                "Sucht ein UI-Element anhand seines Namens und/oder seiner AutomationId "
                "in einem Fenster und zeigt alle Treffer mit Index, Typ und Status. Klickt "
                "nichts. Bei mehrdeutigen Treffern muss vor der Aktion ein Index gewaehlt werden."
            ),
            parameters={
                "name": {"type": "string", "description": "Elementname, z.B. 'Speichern' (oder AutomationId nutzen)"},
                "automation_id": {"type": "string",
                                  "description": "AutomationId, z.B. 'sendButton' - fuer Controls ohne Namen"},
                "window_title": {"type": "string",
                                 "description": "Optionaler Fenstertitel(-teil); leer = aktives Fenster"},
                "control_type": {"type": "string",
                                 "description": "Optional, z.B. 'Button' oder 'Edit'"},
                "exact": {"type": "boolean",
                          "description": "true = Name exakt; false = Teilstring (Standard false)"},
            },
            required=[],
            func=ui_automation.find_ui_element,
        ))
        self._add(Tool(
            name="click_ui_element",
            description=(
                "Klickt einen eindeutigen Button/Menuepunkt ueber sein echtes UIA-Control "
                "(InvokePattern/TogglePattern, kein fester Bildschirmpunkt). Bei mehreren "
                "Treffern wird ohne index nichts geklickt. Prueft danach den Zustand. "
                "Name oder AutomationId angeben. Fuer 'klicke auf Speichern'."
            ),
            parameters={
                "name": {"type": "string", "description": "Elementname, z.B. 'Speichern' (oder AutomationId nutzen)"},
                "automation_id": {"type": "string",
                                  "description": "AutomationId, z.B. 'sendButton' - fuer Controls ohne Namen"},
                "window_title": {"type": "string",
                                 "description": "Optionaler Fenstertitel(-teil); leer = aktives Fenster"},
                "control_type": {"type": "string",
                                 "description": "Optional, z.B. 'Button'"},
                "index": {"type": "integer",
                          "description": "0-basierter Index aus find_ui_element (nur bei Mehrdeutigkeit)"},
                "exact": {"type": "boolean",
                          "description": "true = Name exakt; false = Teilstring (Standard false)"},
            },
            required=[],
            func=ui_automation.click_ui_element,
            risk_check=lambda a: any(
                word in (str(a.get("name", "")) + " " + str(a.get("automation_id", ""))).casefold()
                for word in ("loeschen", "löschen", "delete", "format", "deinstall",
                             "uninstall", "kaufen", "bezahlen", "senden", "abschicken",
                             "herunterfahren", "shutdown", "neu starten", "reset")
            ),
            confirm_template=ui_automation.click_confirmation,
        ))
        self._add(Tool(
            name="set_ui_text",
            description=(
                "Schreibt Text in ein eindeutiges Eingabefeld eines Fensters ueber das "
                "echte UIA-Control (ValuePattern, sonst fokussiertes Element). Bei "
                "mehreren Treffern wird ohne index nichts geschrieben. Prueft den Wert "
                "nach Moeglichkeit. Name oder AutomationId angeben. Fuer 'schreibe Hallo "
                "in das Suchfeld'."
            ),
            parameters={
                "name": {"type": "string", "description": "Name/Label des Eingabefelds (oder AutomationId nutzen)"},
                "automation_id": {"type": "string",
                                  "description": "AutomationId, z.B. 'inputField' - fuer Felder ohne Namen"},
                "text": {"type": "string", "description": "Einzugebender Text"},
                "window_title": {"type": "string",
                                 "description": "Optionaler Fenstertitel(-teil); leer = aktives Fenster"},
                "control_type": {"type": "string",
                                 "description": "Optional, z.B. 'Edit'"},
                "index": {"type": "integer",
                          "description": "0-basierter Index aus find_ui_element (nur bei Mehrdeutigkeit)"},
                "exact": {"type": "boolean",
                          "description": "true = Name exakt; false = Teilstring (Standard false)"},
                "append": {"type": "boolean",
                           "description": "true = Text an vorhandenen Wert anhaengen"},
            },
            required=["text"],
            func=ui_automation.set_ui_text,
        ))
        self._add(Tool(
            name="set_always_on_top",
            description="Macht ein Fenster immer im Vordergrund (on) oder hebt das auf (off), z.B. 'halte Notepad immer oben'.",
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Notepad'"},
                "on": {"type": "boolean", "description": "true = immer im Vordergrund, false = aufheben"},
            },
            required=["title", "on"],
            func=lambda title, on=True: system_tools.set_always_on_top(title, bool(on)),
        ))
        self._add(Tool(
            name="empty_recycle_bin",
            description="Leert den Windows-Papierkorb.",
            parameters={},
            required=[],
            func=system_tools.empty_recycle_bin,
            risky=True,
            confirm_template="Papierkorb wirklich leeren?",
        ))
        self._add(Tool(
            name="calculate",
            description="Rechnet einen mathematischen Ausdruck aus, z.B. '23 * 17 + 4' oder '(100/8)^2'.",
            parameters={
                "expression": {"type": "string", "description": "Ausdruck mit + - * / ^ % und Klammern"},
            },
            required=["expression"],
            func=system_tools.calculate,
        ))
        self._add(Tool(
            name="weather",
            description="Zeigt das aktuelle Wetter fuer eine Stadt (kein API-Key noetig), z.B. 'wetter berlin'.",
            parameters={
                "city": {"type": "string", "description": "Stadtname, z.B. 'Berlin' oder 'Hamburg'"},
            },
            required=["city"],
            func=web_info.weather,
        ))
        self._add(Tool(
            name="wiki_summary",
            description="Liefert eine kurze Wikipedia-Zusammenfassung zu einem Thema, z.B. 'wer war Albert Einstein'.",
            parameters={
                "query": {"type": "string", "description": "Suchbegriff, z.B. 'Albert Einstein'"},
            },
            required=["query"],
            func=web_info.wiki_summary,
        ))
        self._add(Tool(
            name="research",
            description="Recherchiert ein Thema im Internet und liefert mehrere Treffer mit Titel, URL und Kurztext zurueck. Fuer Fragen wie 'recherchiere ...', 'was gibt es zu ...', 'informiere dich ueber ...'.",
            parameters={
                "query": {"type": "string", "description": "Das Thema oder die Frage, z.B. 'aktuelle KI-Trends 2026'"},
                "max_results": {"type": "integer", "description": "Anzahl der gewuenschten Treffer (Standard: 5)"},
            },
            required=["query"],
            func=research.research,
        ))
        self._add(Tool(
            name="copy_text",
            description="Kopiert uebergebenen Text in die Zwischenablage.",
            parameters={
                "text": {"type": "string", "description": "Der zu kopierende Text"},
            },
            required=["text"],
            func=screen_tools.copy_text,
        ))
        self._add(Tool(
            name="take_note",
            description="Speichert eine Notiz mit Zeitstempel dauerhaft im Workspace (Notizen.md).",
            parameters={
                "text": {"type": "string", "description": "Die Notiz"},
            },
            required=["text"],
            func=file_tools.take_note,
        ))
        self._add(Tool(
            name="show_notes",
            description="Zeigt alle gespeicherten Notizen an.",
            parameters={},
            required=[],
            func=file_tools.show_notes,
        ))
        self._add(Tool(
            name="bild_analysieren",
            description=(
                "Erkennt den Inhalt eines Bildes (Vision): Objekte, Personen, "
                "Text, Farben, Kontext. Fuer 'Was ist auf dem Bild zu sehen?', "
                "'Lies den Text auf dem Bild', 'Was ist auf dem Bild urlaub.png?'. "
                "OHNE Pfad wird der aktuelle Bildschirm analysiert; ein reiner "
                "Name wird in Downloads/Bilder/Desktop/Screenshots gesucht."
            ),
            parameters={
                "pfad": {"type": "string",
                         "description": "Dateipfad ODER Bildname ODER leer "
                                        "(= letzter Screenshot)"},
                "frage": {"type": "string",
                          "description": "Spezielle Frage zum Bild, z.B. "
                                         "'Welcher Fehlercode steht da?' - "
                                         "leer = allgemeine Beschreibung"},
            },
            required=[],
            func=image_tools.analyze_image,
        ))
        self._add(Tool(
            name="web_search",
            description=(
                "Oeffnet eine Internetsuche im Standardbrowser. Fuer 'suche im "
                "Internet nach ...', 'google ...', 'suche auf YouTube nach ...'. "
                "site: google (Standard), youtube, wikipedia, amazon, ebay, "
                "bing, duckduckgo oder maps."
            ),
            parameters={
                "query": {"type": "string", "description": "Suchbegriff, z.B. 'RTX 5090 Test'"},
                "site": {"type": "string",
                         "enum": ["google", "youtube", "wikipedia", "amazon", "ebay", "bing", "duckduckgo", "maps"],
                         "description": "Suchmaschine/Plattform, Standard: google"},
            },
            required=["query"],
            func=web_actions.web_search,
            terminal=True,
        ))
        self._add(Tool(
            name="discord_voice",
            description=(
                "Steuert deine Stimme in Discord: 'mute' schaltet dein "
                "Mikrofon stumm, 'unmute' wieder frei; 'deafen'/'undeafen' "
                "zusaetzlich die Audio-Ausgabe. Discord muss laufen."
            ),
            parameters={
                "action": {"type": "string",
                           "enum": ["mute", "unmute", "deafen", "undeafen"],
                           "description": "Was umgeschaltet werden soll"},
            },
            required=["action"],
            func=web_actions.discord_voice,
        ))

        # ---- Erweiterte Sci-Fi / Alltags-Module ----
        self._add(Tool(
            name="show_model",
            description=(
                "Oeffnet den 3D-Modellbetrachter und zeigt ein Modell (oder eine "
                "prozedurale Demo-Assembly). Kannst du per Sprachbefehl in Einzelteile "
                "zerlegen lassen."
            ),
            parameters={
                "model_name": {"type": "string", "description": "Name des Modells, z.B. 'Reaktor'"},
                "mesh_path": {"type": "string", "description": "Optional: Pfad zu einer .obj/.gltf-Datei"},
            },
            required=["model_name"],
            func=threed_viewer.show_model,
            terminal=True,
        ))
        self._add(Tool(
            name="explode_model",
            description="Zerlegt das gezeigte 3D-Modell in seine Einzelteile (Explosionsansicht).",
            parameters={"factor": {"type": "number", "description": "Explosionsstaerke, z.B. 1.0"}},
            required=[],
            func=threed_viewer.explode_model,
            terminal=True,
        ))
        self._add(Tool(
            name="hide_part",
            description="Blendet ein benanntes Teil des 3D-Modells aus.",
            parameters={"part_name": {"type": "string", "description": "Teilname, z.B. 'flanke_l'"}},
            required=["part_name"],
            func=threed_viewer.hide_part,
            terminal=True,
        ))
        self._add(Tool(
            name="isolate_part",
            description="Zeigt nur ein einzelnes Teil des 3D-Modells, alle anderen werden ausgeblendet.",
            parameters={"part_name": {"type": "string", "description": "Teilname, z.B. 'kern'"}},
            required=["part_name"],
            func=threed_viewer.isolate_part,
            terminal=True,
        ))
        self._add(Tool(
            name="close_viewer",
            description="Schliesst den 3D-Modellbetrachter.",
            parameters={},
            required=[],
            func=threed_viewer.close_viewer,
            terminal=True,
        ))
        self._add(Tool(
            name="set_focus_mode",
            description=(
                "Tactical/Focus Mode: beendet definierbare Hintergrundprozesse, regelt "
                "die Audio-Verhaeltnisse (Game geduckt) und startet eine GPU-Temperatur-Wache. "
                "enabled=true schaltet ein, enabled=false schaltet aus."
            ),
            parameters={
                "enabled": {"type": "boolean", "description": "true = an, false = aus"},
                "kill_list": {"type": "array", "description": "Optionale Liste von Prozessnamen zum Beenden"},
                "temp_limit": {"type": "integer", "description": "GPU-Temperaturgrenze in Grad (Standard 83)"},
            },
            required=["enabled"],
            func=_lazy_func("jarvis.tools.focus_mode", "set_focus_mode"),
            risky=True,
            confirm_template="Focus Mode auf {enabled} schalten? Das beendet Hintergrundprozesse.",
        ))
        self._add(Tool(
            name="analyze_context",
            description=(
                "Liest Clipboard oder aktives Fenster und schlaegt proaktiv passende "
                "Aktionen vor (Bugfix, YouTube-Zusammenfassung, Textzusammenfassung)."
            ),
            parameters={
                "source": {"type": "string", "enum": ["active_window", "clipboard"], "description": "Quelle (Standard: active_window)"},
            },
            required=[],
            func=context_pipeline.analyze_context,
        ))
        self._add(Tool(
            name="start_guardian",
            description="Startet den proaktiven System-Guardian (VPN/Kill-Switch, Akku, Verbindung).",
            parameters={"battery_threshold": {"type": "integer", "description": "Akkugrenze in Prozent (Standard 20)"}},
            required=[],
            func=system_guardian.start_guardian,
            terminal=True,
        ))
        self._add(Tool(
            name="stop_guardian",
            description="Stoppt den proaktiven System-Guardian.",
            parameters={},
            required=[],
            func=system_guardian.stop_guardian,
            terminal=True,
        ))

    # ------------------------------------------------------------------
    def get(self, name: str) -> Optional[Tool]:
        return self._tools.get(str(name or "").strip())

    def add_external(self, tool: Tool) -> None:
        """Werkzeug aus der Werkstatt (Selbstbau) registrieren."""
        self._add(tool)

    def unregister(self, name: str) -> None:
        """Werkzeug wieder abmelden (Selbstbau, Neuladen)."""
        self._tools.pop(str(name or "").strip(), None)

    def _register_workshop(self) -> None:
        """Werkstatt, Zugangsdaten-Tresor und Selbstreparatur anmelden.

        Getrennt von _register_all, weil die Werkstatt danach alle bereits
        vorhandenen Selbstbau-Werkzeuge aus <JarvisData>/skills laedt und
        sofort mitregistriert.
        """
        from jarvis.tools import self_source, workshop

        self._add(Tool(
            name="create_tool",
            description=(
                "Baut ein NEUES Werkzeug, wenn dir eine Faehigkeit fehlt "
                "(Google Kalender, eine API, ein Dienst). Du schreibst den "
                "Python-Code, es wird geprueft und ist SOFORT benutzbar. "
                "Nur Standardbibliothek (urllib, json, ssl); Zugangsdaten "
                "per jarvis.secrets_store.get('NAME'). Datei braucht TOOL = "
                "{'name','description','parameters','required','tier'} und "
                "run(**kwargs) -> (bool, str). Mit test_args (JSON) direkt "
                "ausprobieren."
            ),
            parameters={
                "name": {"type": "string", "description": "Klein, mit Unterstrich, z.B. 'google_kalender'"},
                "description": {"type": "string", "description": "Was es tut und wann du es benutzt (wird dein neues Werkzeug)"},
                "code": {"type": "string", "description": "Vollstaendiger Python-Code der Datei"},
                "test_args": {"type": "string", "description": "Optional: JSON-Objekt fuer einen Testaufruf, z.B. {\"query\": \"test\"}"},
            },
            required=["name", "description", "code"],
            func=workshop.tool_create,
            tier=TIER_MODIFY,
        ))
        self._add(Tool(
            name="list_skills",
            description=(
                "Zeigt alle selbst gebauten Werkzeuge (Name, Parameter, "
                "Zweck). Vor create_tool pruefen, ob die Faehigkeit schon da ist."
            ),
            parameters={},
            required=[],
            func=workshop.tool_list,
            tier=TIER_READ,
        ))
        self._add(Tool(
            name="delete_skill",
            description="Entfernt ein selbst gebautes Werkzeug (Sicherung bleibt).",
            parameters={"name": {"type": "string", "description": "Name des Werkzeugs"}},
            required=["name"],
            func=workshop.tool_delete,
            tier=TIER_MODIFY,
        ))
        self._add(Tool(
            name="request_secret",
            description=(
                "Fordert beim Nutzer einen Zugang an (API-Key, Token). Er "
                "bekommt in der App ein Eingabefeld mit deiner Erklaerung. "
                "Den Wert siehst du NIE - er steht danach fuer deine "
                "Werkzeuge bereit. Nutze das statt 'ich habe keinen Zugriff'."
            ),
            parameters={
                "name": {"type": "string", "description": "Variablenname, z.B. GOOGLE_API_KEY"},
                "wozu": {"type": "string", "description": "Ein Satz, wofuer der Zugang ist (der Nutzer liest das)"},
                "url": {"type": "string", "description": "Optional: Seite, wo der Nutzer den Key findet"},
            },
            required=["name", "wozu"],
            func=lambda name, wozu, url="": self._request_secret(name, wozu, url),
            tier=TIER_READ,
        ))
        self._add(Tool(
            name="list_secrets",
            description=(
                "Zeigt, welche Zugaenge gespeichert sind (nur Namen und "
                "maskierte Werte). Mit den Werten arbeitest du in deinen "
                "Werkzeugen."
            ),
            parameters={},
            required=[],
            func=lambda: self._list_secrets(),
            tier=TIER_READ,
        ))
        self._add(Tool(
            name="read_own_source",
            description=(
                "Liest deinen eigenen Code: 'static/app.js', 'static/style.css', "
                "'static/index.html' (deine Oberflaeche) oder 'tools/registry.py' "
                "(Python). Ohne Namen: Inhaltsverzeichnis. Damit findest du "
                "einen kaputten Button wirklich."
            ),
            parameters={"name": {"type": "string", "description": "Pfad, z.B. static/app.js"}},
            required=[],
            func=lambda name="": self_source.read_source(name),
            tier=TIER_READ,
        ))
        self._add(Tool(
            name="write_own_source",
            description=(
                "Aendert deinen eigenen Code. Web-App (static/...) wirkt sofort "
                "nach dem Neuladen der Seite; Python nur im Dev-Betrieb und "
                "nach Neustart. Immer erst read_own_source, dann die GANZE "
                "Datei zurueckschreiben - nie raten."
            ),
            parameters={
                "name": {"type": "string", "description": "Pfad, z.B. static/app.js"},
                "content": {"type": "string", "description": "Kompletter neuer Dateiinhalt"},
            },
            required=["name", "content"],
            func=self_source.write_source,
            tier=TIER_MODIFY,
        ))
        # Vorhandene Selbstbau-Werkzeuge sofort mitladen.
        for problem in workshop.load_installed(self):
            log.warning("Selbstbau-Werkzeug nicht geladen: %s", problem)

    @staticmethod
    def _request_secret(name: str, wozu: str = "", url: str = ""):
        from jarvis import secrets_store

        key = str(name or "").strip()
        if not secrets_store.valid_name(key):
            return False, (
                "Name ungueltig: Buchstaben/Ziffern/Unterstrich, z.B. "
                "GOOGLE_API_KEY.")
        if secrets_store.has(key):
            return True, f"Der Zugang '{key}' ist schon gespeichert - benutzbar."
        try:
            secrets_store.request(key, label=wozu, hint=wozu, url=url)
        except ValueError as exc:
            return False, str(exc)
        return True, (
            f"Ich habe ein Eingabefeld fuer '{key}' geoeffnet. Der Nutzer "
            "traegt den Wert ein (oder bricht ab). Sobald er speichert, "
            "kannst du ihn in einem Werkzeug mit "
            f"jarvis.secrets_store.get('{key}') verwenden."
        )

    def _list_secrets(self):
        from jarvis import secrets_store

        rows = []
        for key in secrets_store.names():
            rows.append(f"- {key}: {secrets_store.masked(key)}")
        if not rows:
            return True, "Es sind noch keine Zugaenge gespeichert."
        return True, "Gespeicherte Zugaenge:\n" + "\n".join(rows)

    @property
    def names(self) -> List[str]:
        return list(self._tools)

    def specs_json(self, compact: bool = False, query: str = "",
                   only: Optional[Sequence[str]] = None) -> str:
        """Tool-Liste als JSON. ``only`` beschraenkt auf genau diese Namen

        (Bau-Modus: nur Schreib-/Recherche-Werkzeuge, damit das Modell nicht
        stattdessen den Browser oeffnet).
        """
        if only:
            allowed = [str(n) for n in only]
            tools = [self._tools[n] for n in allowed if n in self._tools]
        else:
            tools = self.select_tools(query)
        if compact:
            specs = [self._spec_compact(t) for t in tools]
        else:
            specs = [t.spec() for t in tools]
        return json.dumps(specs, ensure_ascii=False)

    def needs_tools(self, query: str) -> bool:
        """Heuristik: Braucht diese Anfrage ueberhaupt ein Werkzeug?

        Reine Konversation ("Wie geht es dir?", "Erzaehl mir einen Witz")
        kommt ohne Werkzeuge aus. Dann bleibt die komplette Tool-Liste aus dem
        Prompt - das spart mehrere Tausend Tokens Anlaufzeit pro Anfrage.

        Bewusst vorsichtig: im Zweifel (leere Anfrage, Rechnung, Stichwort aus
        irgendeiner Tool-Beschreibung) kommen die Tools mit.
        """
        if _needs_tools_hint(query):
            return True
        tokens = _query_tokens(query)
        if not tokens:
            # Keine inhaltlichen Stichworte und kein Aktions-Stichwort ->
            # reine Plauderei. (Aktionen sind oben schon geprueft worden.)
            return False
        # Nur ganze Woerter (bzw. Wortanfaenge) zaehlen: ein Teilstring-Treffer
        # wie "tag" mitten in "Wochentag" wuerde jede Plauderei als Aktion
        # einstufen und den Fast-Path unbrauchbar machen.
        words = self._tool_words()
        return any(tok in words for tok in tokens)

    def _tool_words(self) -> frozenset:
        """Woerter, die ein Tool *unterscheiden* (gecacht).

        Woerter, die in sehr vielen Tool-Beschreibungen stehen ("ich", "dass",
        "dir", "dein"), sind reine Fuellwoerter der deutschen Prosa und taugen
        nicht als Hinweis auf eine Aktion - sie wuerden jede Plauderei als
        Tool-Anfrage einstufen.
        """
        cache = getattr(self, "_words_cache", None)
        if cache is None or len(cache[0]) != len(self._tools):
            counts: Dict[str, int] = {}
            for tool in self._tools.values():
                text = (tool.name + " " + (tool.description or "")).lower()
                for word in set(re.findall(r"[a-z0-9\u00e4\u00f6\u00fc\u00df]{3,}", text)):
                    counts[word] = counts.get(word, 0) + 1
            words = {w for w, n in counts.items() if n <= _MAX_TOOLS_PER_WORD}
            cache = (frozenset(self._tools), frozenset(words))
            self._words_cache = cache
        return cache[1]

    def select_tools(self, query: str = "") -> List["Tool"]:
        """Waehlt die fuer die Anfrage relevanten Tools aus.

        Ziel: den mitgesendeten Tool-Kontext klein halten -> schnellere erste
        Antwort. Es werden NIE Tools weggelassen, wenn die Zuordnung unsicher
        ist: greifen zu wenige Stichworte, kommt die Vollauswahl mit.
        """
        all_tools = list(self._tools.values())
        tokens = _query_tokens(query)
        lowered = (query or "").lower()
        selected: Dict[str, Tool] = {
            name: tool for name, tool in self._tools.items()
            if name in CORE_TOOL_NAMES
        }
        core_present = len(selected)
        # Alltagsworte ("lauter", "akku", "fenster") auf ihre Werkzeuge mappen.
        for key, names in _TOOL_ALIASES.items():
            if key in lowered:
                for name in names:
                    tool = self._tools.get(name)
                    if tool is not None:
                        selected[name] = tool
        if _MATH_RE.search(lowered) and "calculate" in self._tools:
            selected["calculate"] = self._tools["calculate"]
        for tool in all_tools:
            if not tokens or tool.name in selected:
                continue
            haystack = (tool.name + " " + (tool.description or "")).lower()
            if any(tok in haystack for tok in tokens):
                selected[tool.name] = tool
        extra = len(selected) - core_present
        # Sicherheitsnetz: passt kein einziges zusaetzliches Tool, war die
        # Anfrage zu unklar fuer eine Filterung -> Vollauswahl.
        if extra < MIN_FILTERED_TOOLS:
            return all_tools
        # Registrierte Reihenfolge beibehalten.
        return [t for t in all_tools if t.name in selected]

    @staticmethod
    def _spec_compact(t: "Tool") -> Dict[str, Any]:
        """Kompakte Tool-Beschreibung fuer Cloud-Modelle mit kleinem
        Anfrage-Budget (z.B. Groq-Free erlaubt nur ~8K Tokens pro Anfrage).

        Beschreibungen werden auf ~150 Zeichen begrenzt (NICHT auf den
        ersten Satz - dadrin stehen zentrale Anweisungen wie "Rufe IMMER
        dieses Tool auf"). Parameter-Beschreibungen bleiben erhalten,
        nur sehr lange werden gekuerzt; Enums bleiben vollstaendig.
        """
        text = (t.description or "").strip().replace("\n", " ")
        if len(text) > 150:
            cut = text[:150].rsplit(" ", 1)[0]
            text = (cut + "..") if cut else text[:147] + ".."
        props = {}
        for name, schema in t.parameters.items():
            entry: Dict[str, Any] = {"type": schema.get("type", "string")}
            desc = schema.get("description")
            if isinstance(desc, str) and desc.strip():
                d = desc.strip().replace("\n", " ")
                if len(d) > 90:
                    d = d[:90].rsplit(" ", 1)[0] + ".."
                entry["description"] = d
            if "enum" in schema:
                entry["enum"] = schema["enum"]
            if isinstance(schema.get("items"), dict):
                entry["items"] = {"type": schema["items"].get("type", "string")}
            props[name] = entry
        return {
            "name": t.name,
            "description": text,
            "parameters": {"required": list(t.required), "properties": props},
        }

    def validate(self, name: str, args: Any) -> Tuple[bool, str]:
        """Prueft und korrigiert Argumente IN PLACE (args wird mutiert!).

        Aufrufer muessen die KORRIGIERTE Liste weiterverwenden (siehe
        execute(): dort wird args nach dem validate direkt genutzt).
        """
        tool = self.get(name)
        if tool is None:
            try:
                import difflib
                close = difflib.get_close_matches(name, self._tools, n=3, cutoff=0.6)
                hint = f" Meintest du: {', '.join(close)}?" if close else ""
            except Exception:
                hint = ""
            return False, f"Unbekanntes Tool '{name}'.{hint}"
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return False, "'arguments' muss ein JSON-Objekt sein."
        for key in tool.required:
            value = args.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                return False, f"Fehlendes Pflichtargument '{key}' fuer Tool '{name}'."
        for key, value in list(args.items()):
            schema = tool.parameters.get(key)
            if schema is None:
                continue
            expected = schema.get("type")
            if expected == "number" and not isinstance(value, (int, float)):
                try:
                    args[key] = float(value)
                except (TypeError, ValueError):
                    return False, f"Argument '{key}' muss eine Zahl sein."
            elif expected == "integer":
                try:
                    args[key] = int(float(value))
                except (TypeError, ValueError):
                    return False, f"Argument '{key}' muss eine Ganzzahl sein."
            elif expected in ("boolean", "bool"):
                # bool("false") ist True - deshalb explizit mappen, sonst
                # wird z.B. "focus off" als AN ausgefuehrt.
                if isinstance(value, bool):
                    pass
                elif str(value).strip().lower() in ("true", "1", "ja", "an", "ein", "on", "yes"):
                    args[key] = True
                elif str(value).strip().lower() in ("false", "0", "nein", "aus", "off", "no"):
                    args[key] = False
                else:
                    return False, f"Argument '{key}' muss true oder false sein."
            elif expected == "string" and not isinstance(value, str):
                args[key] = str(value)
            # Enum-Pruefung: deutsche/alternative Wortformen tolerieren
            # (case-insensitive), damit "on"/"an"/"ein" nicht abgelehnt werden.
            enum = schema.get("enum")
            if enum and args[key] not in enum:
                as_str = str(args[key]).strip().lower()
                match = next((e for e in enum if str(e).lower() == as_str), None)
                if match is None:
                    return False, f"Argument '{key}' muss einer der Werte sein: {', '.join(map(str, enum))}"
                args[key] = match
        return True, ""


def _query_tokens(query: str) -> List[str]:
    """Zerlegt die Nutzeranfrage in relevante Stichworte.

    Sehr kurze Woerter und Fuellwoerter fliegen raus; einfache Singular-/
    Pluralformen werden ergaenzt, damit z.B. 'Nachrichten' auch 'nachricht'
    trifft.
    """
    text = (query or "").lower()
    if not text.strip():
        return []
    tokens: List[str] = []
    for raw in re.findall(r"[a-z0-9\u00e4\u00f6\u00fc\u00df]{3,}", text):
        if raw in _STOPWORDS:
            continue
        tokens.append(raw)
        if raw.endswith("en") and len(raw) > 5:
            tokens.append(raw[:-2])
        elif raw.endswith("n") and len(raw) > 5:
            tokens.append(raw[:-1])
        if raw.endswith("s") and len(raw) > 4:
            tokens.append(raw[:-1])
    return list(dict.fromkeys(tokens))
