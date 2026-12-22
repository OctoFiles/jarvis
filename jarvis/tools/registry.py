"""Kontrolliertes Tool-System: Jarvis fuehrt NUR registrierte Tools aus."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from jarvis.ocr.reader import OCRReader
from jarvis.tools import app_control, app_control_extra, browser_control, file_tools, image_tools, input_control, latest_item, media, memory_store, pc_control, presets, process_tools, screen_tools, self_diagnosis, settings_tools, system_tools, ui_automation, web_actions, web_info
from jarvis.tools import threed_viewer, context_pipeline, system_guardian, research, verify_tools
from jarvis.tools import document_tools, web_fetch, python_sandbox, schedule_tools, undo_tools
from jarvis.tools import clip_tool
from jarvis.tools import daily_tools
from jarvis.tools import ask as ask_tools
from jarvis.memory import profile as profile_store
from jarvis.tools.safety import is_dangerous_path, is_script_file
from jarvis.tools.task_plan import TaskPlan
from jarvis.utils.logger import log


def _open_app_verify_candidates(name: str) -> List[str]:
    """Kandidaten fuer die Fenstertitel-Verifikation nach open_app.

    Schritt 9: Die Logik lebt jetzt in ``verify_tools`` und wird auch vom
    neuen Tool ``verify`` genutzt; dieser Name bleibt fuer Kompatibilitaet.
    """
    return verify_tools.window_title_candidates(name)


def _verify_open_app_state(result_text: str, args: Dict[str, Any]) -> Tuple[bool, str]:
    """Prueft nach open_app, ob die App wirklich im Vordergrund ist."""
    return verify_tools.verify_open_app_state(result_text, args)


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
# Haeufige Modell-Fehlgriffe bei Werkzeugnamen -> echtes Werkzeug.
# Das Modell erfindet manchmal plausible Namen ("move_to_display", "take_screenshot",
# "run_shell_command"), obwohl das echte Werkzeug registriert ist. Statt die Aktion
# abzulehnen und "kann ich nicht" zu antworten, wird der Aufruf umgeschrieben.
TOOL_NAME_ALIASES: Dict[str, str] = {
    "run_shell_command": "run_command",
    "shell_command": "run_command",
    "execute_command": "run_command",
    "terminal": "run_command",
    "take_screenshot": "screenshot",
    "make_screenshot": "screenshot",
    "capture_screen": "screenshot",
    "click_element": "click_ui_element",
    "click_at": "click",
    "move_to_display": "move_window_to_monitor",
    "move_window_to_display": "move_window_to_monitor",
    "get_displays": "list_monitors",
    "get_monitors": "list_monitors",
    "get_screens": "list_monitors",
    "list_screens": "list_monitors",
    "list_displays": "list_monitors",
    "list_directory": "list_files",
    "list_dir": "list_files",
    "edit_file": "replace_in_file",
    "open_website": "open_url",
    "open_browser": "open_url",
    "move_this_window": "window_control",
    "browser": "browser_control",
    "tab_control": "browser_control",
    "maximize": "maximize_window",
    "minimize": "minimize_window",
    "restore": "restore_window",
    "karten": "maps",
    "karte": "maps",
    "get_location": "maps",
    "get_standort": "maps",
    "current_location": "maps",
    "list_running_apps": "list_windows",
    "list_apps": "list_windows",
    "running_apps": "list_windows",
    # Aufgabe N: vom Modell erfundene Namen fuer installierte Programme.
    "list_installed_applications": "list_installed",
    "list_installed_apps": "list_installed",
    "list_installed_programs": "list_installed",
    "list_installed_software": "list_installed",
    "installed_programs": "list_installed",
    "installed_apps": "list_installed",
    "list_programs": "list_installed",
    "find_installed_app": "find_installed",
    "check_installed": "find_installed",
    "is_installed": "find_installed",
    "fullscreen": "browser_control",
    "enter_fullscreen": "browser_control",
    "exit_fullscreen": "browser_control",
    "leave_fullscreen": "browser_control",
    "fullscreen_on": "browser_control",
    "fullscreen_off": "browser_control",
}

# Modell-Toolnamen, die eigentlich eine Aktion von browser_control meinen.
BROWSER_ACTION_ALIASES: Dict[str, str] = {
    "close_tab": "close_tab",
    "close_browser_tab": "close_tab",
    "tab_close": "close_tab",
    "new_tab": "new_tab",
    "open_tab": "new_tab",
    "next_tab": "next_tab",
    "previous_tab": "previous_tab",
    "prev_tab": "previous_tab",
    "reopen_tab": "reopen_tab",
    "switch_tab": "switch_tab",
    "play_pause_video": "play_pause",
    "play_video": "play_pause",
    "pause_video": "play_pause",
    "resume_video": "play_pause",
    "play_pause": "play_pause",
    "pausier": "play_pause",
    "pausiere": "play_pause",
    "pause": "play_pause",
    "toggle_fullscreen": "fullscreen",
    "fullscreen": "fullscreen",
    "enter_fullscreen": "enter_fullscreen",
    "exit_fullscreen": "exit_fullscreen",
    "leave_fullscreen": "exit_fullscreen",
    "fullscreen_on": "enter_fullscreen",
    "fullscreen_off": "exit_fullscreen",
    "youtube_latest": "open_newest_video",
    "open_latest_video": "open_newest_video",
    "play_latest_video": "open_newest_video",
    "open_youtube_latest": "open_newest_video",
}

# Erfundene Eingabe-Toolnamen -> Aktion von pc_control.
PC_ACTION_ALIASES: Dict[str, str] = {
    "keyboard_press": "press_key", "key_press": "press_key",
    "keyboard_key": "press_key", "press": "press_key",
    "keyboard_type": "type_text", "keyboard_write": "type_text",
    "write_text": "type_text", "type_keys": "type_text",
    "mouse_move": "move_mouse", "mouse_move_to": "move_mouse",
    "move_cursor": "move_mouse", "move_pointer": "move_mouse",
    "mouse_click": "click", "click_mouse": "click",
    "mouse_double_click": "double_click", "double_click_mouse": "double_click",
    "double_click": "double_click", "doppelklick": "double_click",
    "mouse_right_click": "right_click", "right_click_mouse": "right_click",
    "right_click": "right_click", "rechtsklick": "right_click",
    "mouse_middle_click": "middle_click", "middle_click": "middle_click",
    "mouse_scroll": "scroll", "scroll_mouse": "scroll",
    "mouse_drag": "drag", "drag_mouse": "drag",
    "mouse_down": "mouse_down", "mouse_up": "mouse_up",
    "type": "type_text", "tippe": "type_text", "schreibe": "type_text",
    "play_pause": "press_key", "pause_video": "press_key",
    "resume_video": "press_key", "mouse_move_relative": "move_mouse",
    "move_relative": "move_mouse", "move": "move_mouse",
    "klick": "click", "scrollen": "scroll",
    "keyboard_key_down": "key_down", "keyboard_key_up": "key_up",
    "hold_key": "key_down", "release_key": "key_up",
    "keyboard_hotkey": "press_key", "send_keys": "press_key",
    "computer_control": "", "input_control": "", "pc_input": "",
}

# Parameternamen, die das Modell statt der echten nutzt (pro Werkzeug).
TOOL_ARG_ALIASES: Dict[str, Dict[str, str]] = {
    "focus_window": {
        "query": "title", "app_name": "title", "window": "title",
        "window_title": "title", "name": "title", "application": "title",
        "display": "monitor", "screen": "monitor",
    },
    "move_window_to_monitor": {
        "query": "title", "app_name": "title", "window": "title",
        "window_title": "title", "name": "title", "application": "title",
        "display": "monitor", "screen": "monitor", "target_monitor": "monitor",
        "target": "monitor",
    },
    "close_window": {
        "query": "title", "app_name": "title", "window": "title",
        "window_title": "title", "name": "title",
    },
    "maximize_window": {
        "query": "title", "app_name": "title", "window": "title",
        "window_title": "title", "name": "title",
    },
    "minimize_window": {
        "query": "title", "app_name": "title", "window": "title",
        "window_title": "title", "name": "title",
    },
    "restore_window": {
        "query": "title", "app_name": "title", "window": "title",
        "window_title": "title", "name": "title",
    },
    "move_resize_window": {
        "query": "title", "app_name": "title", "window": "title",
        "window_title": "title", "name": "title",
    },
    "browser_control": {
        "browser": "title", "app": "title", "app_name": "title",
        "window": "title", "window_title": "title", "query": "title",
        "video_channel": "channel", "video_url": "url",
    },
    "run_command": {
        "cmd": "command", "shell_command": "command",
    },
    "open_url": {
        "query": "url", "address": "url", "link": "url",
        "website": "url",
    },
    "maps": {
        "query": "was", "suche": "was", "search": "was",
        "suchbegriff": "was", "address": "wo", "adresse": "wo",
        "location": "wo", "origin": "von", "start": "von",
        "startadresse": "von", "destination": "nach", "ziel": "nach",
        "zieladresse": "nach", "mode": "modus", "travelmode": "modus",
        "verkehrsmittel": "modus",
    },
    "screenshot": {
        "screen": "monitor", "display": "monitor", "monitor_number": "monitor",
    },
    "look_at_screen": {
        "screen": "monitor", "display": "monitor", "monitor_number": "monitor",
    },
    "replace_in_file": {
        "old_string": "find", "new_string": "replace", "old": "find",
        "new": "replace",
    },
    "pc_control": {
        "combo": "keys", "key": "keys", "key_combo": "keys",
        "keyboard": "keys", "shortcut": "keys",
        "x1": "x", "y1": "y", "from_x": "x", "from_y": "y",
        "to_x": "x2", "to_y": "y2", "end_x": "x2", "end_y": "y2",
        "delta_x": "dx", "delta_y": "dy", "delta": "amount",
        "wheel": "amount", "scroll": "amount", "content": "text",
        "message": "text", "button_name": "button", "mouse_button": "button",
    },
    "verify": {
        "type": "kind", "art": "kind", "title": "name", "titel": "name",
        "fenster": "name", "file": "path", "datei": "path",
        "ordner": "path", "erwartet": "expected", "soll": "expected",
        "level": "expected", "toleranz": "tolerance",
    },
    "wait_for": {
        "type": "kind", "art": "kind", "target": "name",
        "title": "name", "titel": "name", "element": "name",
        "timeout_s": "timeout", "sekunden": "timeout",
        "fenster": "window_title", "window": "window_title",
    },
    "plan": {
        "ziel": "goal", "title": "goal", "aufgabe": "goal",
        "schritte": "steps", "step_nummer": "step", "nummer": "step",
        "notiz": "note",
    },
    "python": {
        "source": "code", "code_text": "code", "script": "code",
        "timeout_seconds": "timeout", "time_limit": "timeout",
        "sekunden": "timeout",
    },
    "fetch_url": {
        "link": "url", "website": "url", "webseite": "url",
        "adresse": "url", "address": "url", "max_length": "max_chars",
    },
    "read_document": {
        "file": "path", "datei": "path", "document": "path",
        "dokument": "path", "pfad": "path", "max_length": "max_chars",
        "blatt": "sheet",
    },
    "schedule": {
        "message": "text", "note": "text", "nachricht": "text",
        "erinnerung": "text", "time": "when", "date": "when",
        "wann": "when", "zeit": "when", "seconds": "in_seconds",
        "delay": "in_seconds", "sekunden": "in_seconds",
        "reminder_id": "id", "wiederholung": "repeat",
    },
    "profile": {
        "schluessel": "key", "schl\u00fcssel": "key", "wert": "value",
        "aktion": "action", "fakt": "key",
    },
    "undo": {"aktion": "action"},
}


# Schritt 6: alte karten-Aktionen auf die vier maps-Aktionen abbilden.
MAPS_ACTION_ALIASES: Dict[str, str] = {
    "geocode": "geocode", "adresse": "geocode", "koordinaten": "geocode",
    "standort": "geocode", "location": "geocode", "position": "geocode",
    "wo": "geocode", "aktueller_standort": "geocode",
    "mein_standort": "geocode", "mein_handy": "geocode",
    "handy_standort": "geocode", "von_hier": "geocode",
    "wo_bin_ich": "geocode", "wo_befinde_ich_mich": "geocode",
    "wohnort": "geocode", "heimat": "geocode", "wohne": "geocode",
    "adresse_speichern": "geocode",
    "route": "route", "entfernung": "route", "strecke": "route",
    "navigation": "route", "weg": "route", "distanz": "route",
    "nearby": "nearby", "naehe": "nearby", "nähe": "nearby",
    "suche": "nearby", "finden": "nearby", "poi": "nearby",
    "open": "open", "oeffnen": "open", "öffnen": "open",
}
_MAPS_LIVE_ACTIONS = frozenset({
    "standort", "location", "position", "wo", "aktueller_standort",
    "mein_standort", "mein_handy", "handy_standort", "von_hier",
    "wo_bin_ich", "wo_befinde_ich_mich",
})
_MAPS_HOME_ACTIONS = frozenset({
    "wohnort", "heimat", "wohne", "adresse_speichern",
})

PC_ACTION_VALUE_ALIASES: Dict[str, str] = {
    "move": "move_mouse", "maus_bewegen": "move_mouse", "bewege_maus": "move_mouse",
    "mouse_move": "move_mouse", "move_cursor": "move_mouse", "move_pointer": "move_mouse",
    "move_relative": "move_mouse", "mouse_move_relative": "move_mouse",
    "klick": "click", "linksklick": "click", "mouse_click": "click",
    "left_click": "click", "click_mouse": "click",
    "doppelklick": "double_click", "doubleclick": "double_click",
    "mouse_double_click": "double_click",
    "rechtsklick": "right_click", "context_click": "right_click",
    "mittelklick": "middle_click",
    "tippe": "type_text", "tippen": "type_text", "type": "type_text",
    "write": "type_text", "schreibe": "type_text", "eingeben": "type_text",
    "taste": "press_key", "taste_druecken": "press_key", "drueck": "press_key",
    "press": "press_key", "key": "press_key", "hotkey": "press_key",
    "combo": "press_key", "keyboard_press": "press_key",
    "scrollen": "scroll", "mouse_scroll": "scroll", "wheel": "scroll",
    "ziehen": "drag", "drag_and_drop": "drag", "mouse_drag": "drag",
    "mausposition": "cursor_position", "position": "cursor_position",
    "get_cursor_position": "cursor_position",
    "taste_halten": "key_down", "hold_key": "key_down",
    "taste_loslassen": "key_up", "release_key": "key_up",
    "maustaste_halten": "mouse_down", "maustaste_loslassen": "mouse_up",
}
BROWSER_ACTION_VALUE_ALIASES: Dict[str, str] = {
    "leave_fullscreen": "exit_fullscreen", "fullscreen_off": "exit_fullscreen",
    "fullscreen_aus": "exit_fullscreen", "vollbild_aus": "exit_fullscreen",
    "fullscreen_on": "enter_fullscreen", "fullscreen_an": "enter_fullscreen",
    "vollbild_an": "enter_fullscreen",
    "pause_video": "play_pause", "resume_video": "play_pause",
    "video_pause": "play_pause", "toggle_fullscreen": "fullscreen",
}

# Alias-Layer (Schritt 3): alte Werkzeugnamen -> (Gruppe, action).
# Die Gruppen sind zunaechst nur intern (_groups) und nicht fuer das Modell
# sichtbar. Jede Action behaelt ihr eigenes Tool mit eigener Stufe, risky,
# Bestaetigung, Parametern, Verify und Funktion. Werkzeuge mit eigenem
# "action"-Parameter (z.B. pc_control, browser_control) werden dynamisch als
# (ihr Name, action) aufgeloest.
TOOL_GROUP_ALIASES: Dict[str, Tuple[str, str]] = {
    # App
    "open_app": ("app", "open"),
    "close_app": ("app", "close"),
    "start_program": ("app", "start"),
    "open_path": ("app", "open_path"),
    "open_url": ("app", "open_url"),
    "close_all_apps": ("app", "close_all"),
    # Dateien, Suche, Verlaeufe
    "list_files": ("files", "list"),
    "search_files": ("files", "search"),
    "read_file": ("files", "read"),
    "write_file": ("files", "write"),
    "append_file": ("files", "append"),
    "replace_in_file": ("files", "replace"),
    "create_folder": ("files", "create_folder"),
    "move_file": ("files", "move"),
    "delete_file": ("files", "delete"),
    "copy_file": ("files", "copy"),
    "rename_file": ("files", "rename"),
    "move_to_recycle_bin": ("files", "recycle"),
    "empty_recycle_bin": ("files", "empty_recycle"),
    "zip_files": ("files", "zip"),
    "unzip_file": ("files", "unzip"),
    "find_duplicates": ("files", "duplicates"),
    "binary_info": ("files", "binary_info"),
    "get_latest_item": ("files", "latest"),
    "open_clip_or_screenshot": ("files", "open_clip"),
    "add_search_location": ("files", "add_location"),
    "remove_search_location": ("files", "remove_location"),
    "list_search_locations": ("files", "list_locations"),
    # Lautstaerke
    "set_system_volume": ("volume", "set_volume"),
    "get_system_volume": ("volume", "get_volume"),
    "mute_system": ("volume", "mute"),
    "set_app_volume": ("volume", "set_app_volume"),
    "mute_app": ("volume", "mute_app"),
    "set_active_window_volume": ("volume", "set_active_volume"),
    "set_microphone_mute": ("volume", "microphone_mute"),
    "list_audio_apps": ("volume", "list_audio_apps"),
    # Medien (media_control-Aktionen werden in der Gruppe ergaenzt)
    "play_music": ("media", "play_music"),
    "play_local_music": ("media", "play_local"),
    "pause_local_music": ("media", "pause_local"),
    "resume_local_music": ("media", "resume_local"),
    "stop_local_music": ("media", "stop_local"),
    "next_local_music": ("media", "next_local"),
    "media_seek": ("media", "seek"),
    # Stimme (weiter versteckt, nicht Teil der Gruppen-Tools Schritt 4)
    "set_voice": ("voice", "set"),
    "list_voices": ("voice", "list"),
    # Fenster
    "get_active_window": ("window", "active"),
    "focus_window": ("window", "focus"),
    "move_window_to_monitor": ("window", "move_to_monitor"),
    "maximize_window": ("window", "maximize"),
    "minimize_window": ("window", "minimize"),
    "restore_window": ("window", "restore"),
    "move_resize_window": ("window", "move_resize"),
    "move_windows_to_monitor": ("window", "move_windows_to_monitor"),
    "close_window": ("window", "close"),
    "list_windows": ("window", "list"),
    "set_always_on_top": ("window", "always_on_top"),
    # Eingabe / UI-Automatisierung
    "type_text": ("input", "type_text"),
    "press_key": ("input", "press_key"),
    "click": ("input", "click"),
    "move_mouse": ("input", "move_mouse"),
    "scroll": ("input", "scroll"),
    # Windows-UI-Automation: eigene sichtbare Gruppe "ui" (nur Windows).
    "get_ui_state": ("ui", "get_ui_state"),
    "list_ui_elements": ("ui", "list_ui_elements"),
    "find_ui_element": ("ui", "find_ui_element"),
    "click_ui_element": ("ui", "click_ui_element"),
    "set_ui_text": ("ui", "set_ui_text"),
    # Bildschirm / Vision / 3D-Viewer
    "screenshot": ("screen", "screenshot"),
    "read_screen": ("screen", "read_screen"),
    "look_at_screen": ("screen", "look_at_screen"),
    "bild_analysieren": ("screen", "analyze_image"),
    "set_brightness": ("screen", "set_brightness"),
    "adjust_brightness": ("screen", "adjust_brightness"),
    "get_brightness": ("screen", "get_brightness"),
    "list_monitors": ("screen", "list_monitors"),
    "show_model": ("viewer3d", "show"),
    "explode_model": ("viewer3d", "explode"),
    "hide_part": ("viewer3d", "hide_part"),
    "isolate_part": ("viewer3d", "isolate_part"),
    "close_viewer": ("viewer3d", "close"),
    # Zwischenablage / Kontext (read/copy gehoeren zur Gruppe memory)
    "read_clipboard": ("memory", "read_clipboard"),
    "copy_text": ("memory", "copy_text"),
    "analyze_context": ("clipboard", "analyze"),
    # Gedaechtnis / Notizen
    "memory_save": ("memory", "save"),
    "memory_search": ("memory", "search"),
    "remember": ("memory", "remember"),
    "recall": ("memory", "recall"),
    "forget_memory": ("memory", "forget"),
    "take_note": ("memory", "take_note"),
    "show_notes": ("memory", "show_notes"),
    # System / Prozesse / Einstellungen (exakt die Schritt-5-Systemgruppe)
    "set_setting": ("system", "set_setting"),
    "cancel_shutdown": ("system", "cancel_shutdown"),
    "system_info": ("system", "info"),
    "battery_status": ("system", "battery"),
    "get_clock": ("system", "clock"),
    "self_check": ("system", "self_check"),
    "list_processes": ("system", "list_processes"),
    "find_processes": ("system", "find_processes"),
    "kill_process": ("system", "kill_process"),
    "lock_computer": ("system", "lock"),
    "power_action": ("system", "power"),
    "set_theme": ("system", "theme"),
    "set_wallpaper": ("system", "wallpaper"),
    "set_radio": ("system", "radio"),
    # Presets (Gruppenname singular: preset)
    "create_preset": ("preset", "create"),
    "apply_preset": ("preset", "apply"),
    "delete_preset": ("preset", "delete"),
    "add_to_preset": ("preset", "add"),
    "remove_from_preset": ("preset", "remove"),
    "show_preset": ("preset", "show"),
    "list_presets": ("preset", "list"),
    # Werkstatt / eigener Quellcode
    "create_tool": ("workshop", "create_tool"),
    "list_skills": ("workshop", "list_skills"),
    "delete_skill": ("workshop", "delete_skill"),
    "request_secret": ("workshop", "request_secret"),
    "list_secrets": ("workshop", "list_secrets"),
    "read_own_source": ("workshop", "read_own_source"),
    "write_own_source": ("workshop", "write_own_source"),
    # Suche / Web / Info / Assistent (Gruppenname: search)
    "web_search": ("search", "search"),
    "wiki_summary": ("search", "wiki"),
    "research": ("search", "research"),
    "weather": ("search", "weather"),
    "google_news": ("google", "news"),
    "ask_user": ("assistant", "ask"),
    "calculate": ("assistant", "calculate"),
}

# Alte Multi-Action-Werkzeuge, die in eine sichtbare Gruppe aufgehen: ihr Name
# bleibt dynamisch (das action-Argument waehlt die Gruppen-Action).
TOOL_GROUP_DYNAMIC_ALIASES: Dict[str, str] = {
    "window_control": "window",
    "media_control": "media",
}

# Unter Linux nicht nutzbare Werkzeuge (Windows-UIA): werden aus
# Modell-Listen und Gruppen-Enums gefiltert.
WINDOWS_ONLY_TOOLS = frozenset({
    "find_ui_element", "list_ui_elements", "click_ui_element",
    "get_ui_state", "set_ui_text",
})


def _tool_available_on_platform(tool_name: str) -> bool:
    """Plattformfilter fuer sichtbare Tool-Listen und Action-Enums."""
    try:
        from jarvis.utils import platform_compat as _pc
        if _pc.IS_LINUX and str(tool_name or "") in WINDOWS_ONLY_TOOLS:
            return False
    except Exception:
        pass
    return True


def _action_key(value: Any) -> str:
    """Normalisiert Gruppen-/Action-Namen (klein, Unterstriche)."""
    return re.sub(r"[\s-]+", "_", str(value or "").strip().lower())


def _apply_arg_aliases(tool_name: str, args: Any) -> Any:
    """Mappt bekannte Modell-Parameternamen auf die echten Parameter."""
    if not isinstance(args, dict):
        return args
    mapping = TOOL_ARG_ALIASES.get(str(tool_name or "").lower(), {})
    for old_key, new_key in mapping.items():
        if old_key not in args or old_key == new_key:
            continue
        value = args.pop(old_key)
        if new_key not in args or str(args.get(new_key) or "").strip() == "":
            args[new_key] = value
    return args


def _normalize_tool_call(name: str, args: Any) -> Tuple[str, Any]:
    """Wandelt haeufige Fehlgriffe des Modells in echte Tool-Aufrufe um."""
    raw = str(name or "").strip()
    low = raw.lower()
    work = dict(args) if isinstance(args, dict) else args
    action = BROWSER_ACTION_ALIASES.get(low)
    if action is not None:
        canonical = "browser_control"
        if isinstance(work, dict):
            if not str(work.get("action") or "").strip():
                work["action"] = action
    elif low in PC_ACTION_ALIASES:
        canonical = "pc_control"
        if isinstance(work, dict):
            if (PC_ACTION_ALIASES[low]
                    and not str(work.get("action") or "").strip()):
                work["action"] = PC_ACTION_ALIASES[low]
    else:
        canonical = TOOL_NAME_ALIASES.get(low, raw)
    if isinstance(work, dict):
        if low in ("get_location", "get_standort", "current_location"):
            if not str(work.get("action") or "").strip():
                work["action"] = "standort"
        work = _apply_arg_aliases(canonical, work)
        if canonical == "maps":
            act_raw = (str(work.get("action") or "").strip().lower()
                       .replace("-", "_").replace(" ", "_"))
            if act_raw:
                mapped = MAPS_ACTION_ALIASES.get(act_raw, act_raw)
                work["action"] = mapped
                if act_raw in _MAPS_LIVE_ACTIONS:
                    if not any(str(work.get(k) or "").strip() for k in (
                            "wo", "von", "was", "nach")):
                        work["wo"] = "mir"
                if act_raw in _MAPS_HOME_ACTIONS:
                    work["wohnort"] = True
            else:
                # Alte karten-Aufrufe ohne action: aus den Argumenten ableiten.
                if any(str(work.get(k) or "").strip() for k in ("von", "nach")):
                    work["action"] = "route"
                elif str(work.get("was") or "").strip():
                    work["action"] = "nearby"
                else:
                    work["action"] = "geocode"
        if canonical == "pc_control" and str(work.get("action") or "").strip():
            act_raw = str(work.get("action")).strip().lower().replace("-", "_").replace(" ", "_")
            work["action"] = PC_ACTION_VALUE_ALIASES.get(act_raw, act_raw)
        if canonical == "browser_control" and str(work.get("action") or "").strip():
            act_raw = str(work.get("action")).strip().lower().replace("-", "_").replace(" ", "_")
            work["action"] = BROWSER_ACTION_VALUE_ALIASES.get(act_raw, act_raw)
    return canonical, work


CORE_TOOL_NAMES = frozenset({
    # Bewusst klein: nur die Alltagswerkzeuge, die fast jede Runde braucht.
    # Alles andere kommt ueber Stichworte/Aliase dazu. Zehn Kern-Tools kosteten
    # bei JEDER Aktion mehrere Tausend Zeichen Prompt - und damit Zeit.
    "open_app", "open_url", "play_music", "window_control",
    # Maus/Tastatur muessen IMMER verfuegbar sein (auch bei kurzen Befehlen
    # wie "bewege mal die Maus"), sonst behauptet das Modell, es gaebe sie nicht.
    "pc_control", "press_key", "type_text", "move_mouse", "click",
    # Rueckfragen muessen immer verfuegbar sein - auch wenn die Anfrage
    # kein Stichwort enthaelt ("frag mich kurz was").
    "ask_user",
    # Auflegen im laufenden Telefonat und proaktiver Anruf bei Problemen
    # muessen immer verfuegbar sein (auch bei dynamischer Tool-Auswahl).
    "call_control", "call_user",
    # Schritt 9: Ergebnis pruefen, auf Fenster/UI warten und mehrstufige
    # Aufgaben planen - immer verfuegbar, damit der Agent nach Aktionen
    # wirklich verifiziert und Plaene fuehren kann.
    "verify", "wait_for", "plan",
})

# Schritt 7: Kern-Gruppen. Ist eine Anfrage unklar oder leer (kein Gruppen-,
# Alias- oder Rechen-Treffer), bekommt das Modell diese Gruppen statt der
# Vollauswahl. preset und viewer3d sind Spezialgruppen und nicht im Kern.
CORE_GROUP_NAMES = (
    "window", "app", "volume", "media", "screen",
    "files", "system", "memory", "search",
)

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
    # Anruf: Auflegen und proaktiver Anruf bei wichtigen Problemen.
    "auflegen": ("call_control",),
    "aufleg": ("call_control",),
    "anruf": ("call_control", "call_user"),
    "anrufen": ("call_control", "call_user"),
    "telefonat": ("call_control", "call_user"),
    "problem": ("call_user",),
    "dringend": ("call_user",),
    "wichtig": ("call_user",),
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
                "list_windows", "move_window_to_monitor", "move_resize_window",
                "move_windows_to_monitor", "close_all_apps", "set_always_on_top",
                "list_monitors", "browser_control", "screenshot", "look_at_screen"),
    "browser": ("browser_control", "open_url", "focus_window", "list_windows"),
    "brave": ("browser_control", "open_url", "focus_window", "list_windows"),
    "chrome": ("browser_control", "open_url", "focus_window", "list_windows"),
    "firefox": ("browser_control", "open_url", "focus_window", "list_windows"),
    "tab": ("browser_control", "close_window", "window_control"),
    "tabs": ("browser_control", "close_window", "window_control"),
    "youtube": ("browser_control", "open_url", "media_control", "play_music"),
    "video": ("browser_control", "media_control", "play_music", "open_url"),
    "website": ("open_url", "browser_control", "web_search", "fetch_url"),
    "webseite": ("open_url", "browser_control", "web_search", "fetch_url"),
    "vollbild": ("browser_control", "window_control"),
    "fullscreen": ("browser_control", "window_control"),
    "monitor": ("list_monitors", "move_window_to_monitor", "focus_window",
                "move_windows_to_monitor", "screenshot", "look_at_screen"),
    "bildschirm": ("list_monitors", "screenshot", "look_at_screen",
                   "move_window_to_monitor", "focus_window", "send_screen_to_phone"),
    "screen": ("list_monitors", "screenshot", "look_at_screen",
               "send_screen_to_phone"),
    "minimier": ("minimize_window", "window_control"),
    "maximier": ("maximize_window", "window_control"),
    "groesse": ("move_resize_window", "window_control"),
    "verschieb": ("move_window_to_monitor", "move_resize_window", "window_control"),
    "notiz": ("take_note", "show_notes"),
    "notizen": ("show_notes", "take_note"),
    # Google-Dienste: ohne diese Zuordnung fehlte das fertige Werkzeug in der
    # Liste, sobald die Spracherkennung "Termine" verstuemmelte.
    "kalender": ("google_kalender",),
    "termin": ("schedule", "google_kalender"),
    "termine": ("schedule", "google_kalender"),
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
    "erinner": ("schedule", "memory_save", "memory_search", "take_note"),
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
    "pause": ("browser_control", "media_control"),
    "pausier": ("browser_control", "media_control", "pc_control"),
    "pausiere": ("browser_control", "media_control", "pc_control"),
    "lies": ("read_screen", "look_at_screen"),
    "bildschirm": ("read_screen", "look_at_screen", "screenshot"),
    "finde": ("search_files", "list_files"),
    "datei": ("search_files", "list_files", "read_file", "write_file", "replace_in_file"),
    "dateien": ("search_files", "list_files", "read_file", "write_file", "replace_in_file"),
    "ersetze": ("replace_in_file", "write_file"),
    "bearbeite": ("replace_in_file", "read_file"),
    "aendere": ("replace_in_file",), "ändere": ("replace_in_file",),
    "refactor": ("replace_in_file",), "schnipsel": ("replace_in_file",),
    "befehl": ("run_command",), "systembefehl": ("run_command",),
    "shell": ("run_command",), "terminal": ("run_command",),
    "ordner": ("list_files", "search_files", "create_folder", "open_path"),
    "verzeichnis": ("list_files", "search_files", "open_path"),
    "recherch": ("research", "web_search"),
    "nachricht": ("research", "web_search", "wiki_summary"),
    "wiki": ("wiki_summary", "research"),
    "wikipedia": ("wiki_summary", "research"),
    # Karten & Routen (OpenStreetMap, ohne Key): Entfernung, Route, naechster Ort.
    "karte": ("maps", "web_search"),
    "karten": ("maps", "web_search"),
    "maps": ("maps", "web_search"),
    "google maps": ("maps", "web_search"),
    "entfernung": ("maps",),
    "entfernt": ("maps",),
    "wie weit": ("maps",),
    "route": ("maps",),
    "routen": ("maps",),
    "wie komme": ("maps",),
    "komme ich": ("maps",),
    "komm ich": ("maps",),
    "anfahrt": ("maps",),
    "navigier": ("maps",),
    "adresse": ("maps", "memory_save"),
    "wohnort": ("maps", "memory_save"),
    "standort": ("maps",),
    "mein standort": ("maps",),
    "handy standort": ("maps",),
    "handy-standort": ("maps",),
    "wo bin ich": ("maps",),
    "wo befinde ich": ("maps",),
    "wo ich bin": ("maps",),
    "von hier": ("maps",),
    "von mir": ("maps",),
    "naehe": ("maps",),
    "nähe": ("maps",),
    "supermarkt": ("maps",),
    "edeka": ("maps",),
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
    "papierkorb": ("undo", "empty_recycle_bin"),
    "modell": ("show_model", "explode_model", "hide_part", "isolate_part",
               "close_viewer"),
    "fokus": ("set_focus_mode",),
    "focus": ("set_focus_mode",),
    "guardian": ("start_guardian", "stop_guardian"),
    "clip": ("clip",),
    "clips": ("clip",),
    "clippe": ("clip",),
    "zwischenablage": ("read_clipboard", "copy_text"),
    "screenshot": ("screenshot", "send_screen_to_phone", "list_monitors"),
    "bildschirmfoto": ("screenshot", "send_screen_to_phone", "list_monitors"),
    "siehst": ("look_at_screen", "send_screen_to_phone"),
    "sieht": ("look_at_screen", "send_screen_to_phone"),
    "schick": ("send_screen_to_phone",),
    "tippe": ("pc_control", "type_text"),
    "tippen": ("pc_control", "type_text"),
    "schreib": ("type_text", "pc_control", "write_file", "append_file", "take_note"),
    "klick": ("pc_control", "click_ui_element", "find_ui_element", "list_ui_elements",
              "click", "move_mouse"),
    "klicke": ("pc_control", "click", "click_ui_element", "move_mouse"),
    "doppelklick": ("pc_control", "click"),
    "rechtsklick": ("pc_control", "click"),
    "maus": ("pc_control", "move_mouse", "click", "scroll", "drag"),
    "bewege": ("pc_control", "move_mouse", "move_window_to_monitor",
                "move_resize_window"),
    "cursor": ("pc_control", "move_mouse"),
    "tastatur": ("pc_control", "press_key", "type_text", "key_down", "key_up"),
    "taste": ("pc_control", "press_key", "key_down", "key_up"),
    "tasten": ("pc_control", "press_key", "type_text"),
    "steuer": ("pc_control", "browser_control", "window_control"),
    "steuern": ("pc_control", "browser_control", "window_control"),
    "eingabe": ("pc_control", "type_text", "press_key"),
    "hotkey": ("pc_control", "press_key"),
    "button": ("click_ui_element", "find_ui_element", "list_ui_elements"),
    "schaltflaeche": ("click_ui_element", "find_ui_element"),
    "schaltfläche": ("click_ui_element", "find_ui_element"),
    "ui": ("get_ui_state", "list_ui_elements", "find_ui_element",
           "click_ui_element", "set_ui_text"),
    "element": ("get_ui_state", "list_ui_elements", "find_ui_element",
                "click_ui_element", "set_ui_text"),
    "eingabefeld": ("set_ui_text", "find_ui_element", "list_ui_elements"),
    "textfeld": ("set_ui_text", "find_ui_element", "list_ui_elements"),
    # Eigenstaendige Tools ohne Gruppen-Stichwort sicher ausloesen.
    "benachrichtig": ("notify",),
    "benachrichtigung": ("notify",),
    "discord": ("discord_voice",),
    "werkzeug": ("list_skills", "create_tool", "request_secret",
                 "read_own_source", "write_own_source"),
    "werkstatt": ("list_skills", "create_tool", "request_secret",
                  "read_own_source", "write_own_source"),
    "skill": ("list_skills", "create_tool", "delete_skill"),
    "skills": ("list_skills", "create_tool", "delete_skill"),
    # Schritt 10: python, fetch_url, read_document, schedule, profile, undo
    "fetch_url": ("fetch_url",),
    "fetch": ("fetch_url",),
    "url": ("fetch_url", "open_url"),
    "artikel": ("fetch_url", "research"),
    "python": ("python",),
    "sandbox": ("python",),
    "code": ("python",),
    "dokument": ("read_document",),
    "dokumente": ("read_document",),
    "pdf": ("read_document",),
    "docx": ("read_document",),
    "word": ("read_document",),
    "excel": ("read_document",),
    "xlsx": ("read_document",),
    "zusammenfass": ("read_document", "research"),
    "schedule": ("schedule",),
    "timer": ("schedule",),
    "wecker": ("schedule",),
    "countdown": ("schedule",),
    "wiederhol": ("schedule",),
    "taeglich": ("schedule",),
    "t\u00e4glich": ("schedule",),
    "woechentlich": ("schedule",),
    "w\u00f6chentlich": ("schedule",),
    "zeitgesteuert": ("schedule",),
    "profil": ("profile", "memory_save", "memory_search"),
    "nutzerprofil": ("profile",),
    "ueber mich": ("profile", "memory_search"),
    "\u00fcber mich": ("profile", "memory_search"),
    "undo": ("undo",),
    "rueckgaengig": ("undo",),
    "r\u00fcckg\u00e4ngig": ("undo",),
    "widerruf": ("undo",),
    "zurueckholen": ("undo",),
    "zur\u00fcckholen": ("undo",),
}

# Schritt 4: Stichworte fuer die sichtbaren Gruppen-Tools. Getrennt von
# _TOOL_ALIASES und ohne generisches Token-Matching der Wrapper, damit
# Erwaehnungen in "Wann nicht"-Texten keine falschen Gruppen ausloesen.
# Schluessel sind kleingeschrieben und Umlaute auf ae/oe/ue/ss gefaltet.
_GERMAN_FOLD = str.maketrans({
    "\u00e4": "ae", "\u00f6": "oe", "\u00fc": "ue", "\u00df": "ss",
})


def _fold_german(text: str) -> str:
    return str(text or "").lower().translate(_GERMAN_FOLD)


_GROUP_ALIASES: Dict[str, tuple] = {
    # window
    "fenster": ("window",),
    "window": ("window",),
    "vollbild": ("window",),
    "fullscreen": ("window",),
    "minimier": ("window",),
    "maximier": ("window",),
    "wiederherstell": ("window",),
    "verschieb": ("window",),
    "vordergrund": ("window",),
    "desktop": ("window",),
    "monitor": ("window", "screen"),
    # app
    "app": ("app",),
    "apps": ("app",),
    "programm": ("app",),
    "starte": ("app",),
    "starten": ("app",),
    "start": ("app",),
    "oeffne": ("app",),
    "schliess": ("app",),
    "beende": ("app",),
    "beenden": ("app",),
    "url": ("app",),
    "webseite": ("app",),
    "website": ("app",),
    "link": ("app",),
    "spotify": ("app", "media"),
    # Aufgabe N: installierte Programme / Alltag
    "programme": ("app",),
    "installiert": ("app",),
    "installierte": ("app",),
    "software": ("app",),
    "applikation": ("app",),
    "applikationen": ("app",),
    # volume
    "laut": ("volume",),
    "lautstaerke": ("volume",),
    "leise": ("volume",),
    "leiser": ("volume",),
    "stumm": ("volume",),
    "mute": ("volume",),
    "volume": ("volume",),
    "ton": ("volume",),
    "audio": ("volume",),
    "mikrofon": ("volume",),
    "microphone": ("volume",),
    # Aufgabe N: Audio-Geraete / Standardgeraet
    "audiogeraet": ("volume",),
    "audiogeraete": ("volume",),
    "ausgabegeraet": ("volume",),
    "eingabegeraet": ("volume",),
    "lautsprecher": ("volume",),
    "kopfhoerer": ("volume",),
    # media
    "musik": ("media",),
    "music": ("media",),
    "song": ("media",),
    "lied": ("media",),
    "track": ("media",),
    "spiel": ("media",),
    "abspiel": ("media",),
    "play": ("media",),
    "pause": ("media",),
    "pausier": ("media",),
    "stopp": ("media",),
    "stop": ("media",),
    "next": ("media",),
    "titel": ("media",),
    "spul": ("media",),
    "seek": ("media",),
    "media": ("media",),
    "youtube": ("media",),
    "playlist": ("media",),
    # screen
    "screenshot": ("screen",),
    "bildschirmfoto": ("screen",),
    "screen": ("screen",),
    "bildschirm": ("screen",),
    "display": ("screen",),
    "helligkeit": ("screen",),
    "brightness": ("screen",),
    "heller": ("screen",),
    "dunkler": ("screen",),
    "hell": ("screen",),
    "dunkel": ("screen",),
    "ocr": ("screen",),
    "bild": ("screen",),
    "analysier": ("screen",),
    # files
    "datei": ("files",),
    "dateien": ("files",),
    "ordner": ("files",),
    "verzeichnis": ("files",),
    "papierkorb": ("files",),
    "zip": ("files",),
    "entpack": ("files",),
    "duplikat": ("files",),
    "umbenenn": ("files",),
    "open_clip": ("files",),
    "letzte": ("files",),
    "letzter": ("files",),
    "letztes": ("files",),
    "pdf": ("files",),
    "dokument": ("files",),
    "dokumente": ("files",),
    # Aufgabe N: recent / Downloads / Download
    "downloads": ("files",),
    "heruntergeladen": ("files",),
    "herunterladen": ("files",),
    "runterladen": ("files",),
    "zuletzt": ("files",),
    "geaendert": ("files",),
    "geändert": ("files",),
    # system
    "system": ("system",),
    "systeminfo": ("system",),
    "pc": ("system",),
    "computer": ("system",),
    "akku": ("system",),
    "batterie": ("system",),
    "battery": ("system",),
    "uhr": ("system",),
    "uhrzeit": ("system",),
    "datum": ("system",),
    "wochentag": ("system",),
    "prozess": ("system",),
    "prozesse": ("system",),
    "taskmanager": ("system",),
    "pid": ("system",),
    "sperr": ("system",),
    "herunterfahren": ("system",),
    "neustart": ("system",),
    "standby": ("system",),
    "ruhezustand": ("system",),
    "radio": ("system",),
    "wlan": ("system",),
    "wifi": ("system",),
    "bluetooth": ("system",),
    "flugmodus": ("system",),
    "theme": ("system",),
    "hintergrund": ("system",),
    "wallpaper": ("system",),
    "einstellung": ("system",),
    "settings": ("system",),
    "selbsttest": ("system",),
    "selfcheck": ("system",),
    # Aufgabe N: Netzwerk, Speicher, Updates, Dienste, Drucker
    "netzwerk": ("system",),
    "speicherplatz": ("system",),
    "festplatte": ("system",),
    "laufwerk": ("system",),
    "laufwerke": ("system",),
    "updates": ("system",),
    "update": ("system",),
    "aktualisier": ("system",),
    "dienste": ("system",),
    "services": ("system",),
    "autostart": ("system",),
    "drucker": ("system",),
    "printer": ("system",),
    "bluetooth": ("system",),
    # memory
    "merke": ("memory",),
    "erinner": ("memory",),
    "gedaechtnis": ("memory",),
    "notiz": ("memory",),
    "notizen": ("memory",),
    "clip": ("clip",),
    "clips": ("clip",),
    "clippe": ("clip",),
    "clipboard": ("memory",),
    "zwischenablage": ("memory",),
    "weisst": ("memory",),
    # preset
    "preset": ("preset",),
    "presets": ("preset",),
    "makro": ("preset",),
    # viewer3d
    "modell": ("viewer3d",),
    "model": ("viewer3d",),
    "viewer": ("viewer3d",),
    "3d": ("viewer3d",),
    "explodier": ("viewer3d",),
    "isolier": ("viewer3d",),
    # search
    "suche": ("search",),
    "such": ("search",),
    "recherch": ("search",),
    "web": ("search",),
    "internet": ("search",),
    "wiki": ("search",),
    "wikipedia": ("search",),
    "wetter": ("search",),
    "weather": ("search",),
    "news": ("search",),
    "nachricht": ("search",),
    # ui (nur Windows; unter Linux fehlt der Wrapper)
    "ui": ("ui",),
    "element": ("ui",),
    "button": ("ui",),
    "schaltflaeche": ("ui",),
    "eingabefeld": ("ui",),
    "textfeld": ("ui",),
}

# Kurze/mehrdeutige Gruppen-Stichworte nur am Wortanfang zaehlen
# (z.B. "app" nicht in "klappt", "start" nicht in "Neustart").
_GROUP_WORD_START_KEYS = frozenset({
    "app", "apps", "ton", "hell", "play", "stop", "start", "lied",
    "song", "link", "bild", "track", "mute", "seek", "media", "next",
    "ocr", "pc", "ui", "3d", "such", "element", "button", "clip",
    "clips", "clippe", "titel",
})

# Findet die Anfrage nicht mindestens so viele Tools ueber den Kern hinaus,
# ist sie zu unklar fuer eine Filterung -> Vollauswahl (Sicherheitsnetz).
MIN_FILTERED_TOOLS = 1

# Kurze Alias-Stichworte, die als Teilstring in Alltagsworten stecken und dort
# nichts ausloesen duerfen ("schnell" -> hell, "Programm" -> ram,
# "Beispiel" -> spiel). Sie zaehlen nur am Wortanfang.
_ALIAS_WORD_START_KEYS = frozenset({"ram", "hell", "spiel"})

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
    "screenshot", "bildschirmfoto", "bildschirm", "screen", "siehst", "sieht",
    "schick", "sieh ",
    "clip", "zwischenablage", "clipboard", "kopier", "fenster", "window",
    "minimier", "maximier", "verschieb", "monitor", "tastatur", "tippe",
    "schreib", "drueck", "drück", "klick", "maus", "scroll", "datei",
    "beweg", "cursor", "doppelklick", "rechtsklick", "taste", "tasten",
    "hotkey", "tastenkombination", "zieh", "drag", "steuer", "eingabe",
    "ordner", "verzeichnis", "speicher", "loesch", "lösch", "benenne",
    "rechne", "berechne", "rechen", "wetter", "uhr", "uhrzeit", "spaet",
    "spät", "datum", "wochentag", "akku", "batterie", "battery", "system",
    "cpu", "ram", "arbeitsspeicher", "festplatte", "netzwerk", "ip ",
    "prozess", "prozesse", "pid", "taskmanager", "erinner", "merke",
    "gemerkt", "notiz", "notizen", "note",
    "recherch", "such", "suche", "wikipedia", "wiki", "google", "internet",
    "karte", "karten", "maps", "google maps", "entfernung", "entfernt",
    "route", "adresse", "naehe", "nähe", "supermarkt", "edeka", "wie weit",
    "wie komme", "komme ich", "komm ich", "anfahrt", "navigier", "wohnort",
    "standort", "mein standort", "handy standort", "wo bin ich", "wo befinde ich",
    "von hier", "von mir", "position",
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
    # Schritt 9: verify / wait_for / plan
    "prüf", "pruef", "verifizier", "warte", "wart ", "timeout",
    "plane", "plan ", "planen", "mehrstufig", "abhak",
    # Schritt 10: python / fetch_url / read_document / schedule / profile / undo
    "python", "sandbox", "code", "fetch", "webseite", "artikel", "url",
    "pdf", "docx", "xlsx", "word", "excel", "dokument", "zusammenfass",
    "schedule", "timer", "wecker", "wiederhol", "taeglich", "t\u00e4glich",
    "woechentlich", "w\u00f6chentlich", "undo", "rueckgaengig",
    "r\u00fcckg\u00e4ngig", "widerruf", "zurueckholen", "zur\u00fcckholen", "profil",
    # Aufgabe N: Alltags-Tools
    "programme", "installiert", "installierte", "software", "applikation",
    "speicherplatz", "laufwerk", "laufwerke", "groesste", "netzwerk", "ip ",
    "wlan", "verbindungsstatus", "updates", "update", "aktualisier", "dienste",
    "services", "autostart", "drucker", "printer", "bluetooth", "audiogeraet",
    "audiogeraete", "ausgabegeraet", "eingabegeraet", "lautsprecher", "kopfhoerer",
    "downloads", "zuletzt", "geaendert", "herunterladen", "runterladen",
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
    # Begruessungen stehen in Tool-Beispieltexten und machten sonst aus
    # "Hallo" eine Tool-Anfrage (das 9B-Modell rief dann ein Zufallswerkzeug).
    "hallo", "halloe", "hallö", "hallöchen", "hi", "hey", "moin", "servus",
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
    if args is None:
        return red
    items = args.items() if isinstance(args, dict) else (("arguments", args),)
    for key, value in items:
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
                      tier: Optional[int] = None,
                      group: Optional[str] = None,
                      tool_action: Optional[str] = None) -> bool:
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
    # Alias-Layer: Audit gilt pro Action (Gruppe + konkrete Action).
    if group:
        entry["group"] = str(group)
    if tool_action:
        entry["tool_action"] = str(tool_action)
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
    # Text mit {platzhaltern} oder Callable(args) -> str (z.B. ohne Code/Inhalt).
    confirm_template: Optional[Any] = None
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
    # Alias-Layer (Schritt 3): Gruppe/Action fuer Audit und Aufloesung.
    # Rechte, Stufe, Bestaetigung usw. bleiben am Action-Tool selbst.
    group: str = ""
    action: str = ""
    # Schritt 4: sichtbarer Gruppen-Wrapper (Prompt/Compact-Serialisierung).
    is_group_wrapper: bool = False
    # Schritt 10: immer bestaetigungspflichtig (z.B. python-Sandbox), auch
    # wenn 'Vor Aktionen nachfragen' ausgeschaltet ist.
    force_confirm: bool = False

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
        # Gruppenaufruf system/power: der Zielzustand steckt in power_mode
        # (oder mode) und muss im Bestaetigungstext als action erscheinen,
        # damit der Nutzer den echten Zielzustand sieht.
        prompt_args = dict(args or {})
        if (self.name == "power_action" and self.group == "system"
                and self.action == "power"):
            target = prompt_args.pop("power_mode", None)
            if target is None or not str(target).strip():
                target = prompt_args.pop("mode", None)
            if target is not None and str(target).strip():
                prompt_args["action"] = str(target).strip().lower()
        if self.confirm_template:
            try:
                if callable(self.confirm_template):
                    return str(self.confirm_template(dict(prompt_args)))
                return self.confirm_template.format(**prompt_args)
            except Exception:
                pass
        pretty = json.dumps(prompt_args, ensure_ascii=False, indent=2)
        return (
            f"Jarvis moechte folgende Aktion ausfuehren:\n\n"
            f"Tool: {self.name}\n{pretty}\n\nAusfuehren?"
        )


@dataclass
class ResolvedTool:
    """Ergebnis der Alias-Aufloesung: Action-Tool + (Gruppe, action)."""
    tool: Optional[Tool]
    group: Optional[str] = None
    action: Optional[str] = None
    args: Any = None
    name: str = ""
    error: str = ""


# ---------------------------------------------------------------------------
# Rechte-Stufen (Job 4.1): Jedes Werkzeug gehoert fest zu einer von drei
# Stufen. Der Enforcement (Quellen-Politik GUI/Web/Telegram/Satellit) folgt
# in Job 4.2 - hier wird nur klassifiziert. Unklassifizierte Werkzeuge
# erben eine konservative Stufe: risky -> 3, sonst 2. Damit kann ein neues
# Werkzeug nie versehentlich tier 1 (freigeschaltet) sein.
# ---------------------------------------------------------------------------
from jarvis.permissions import (
    TIER_READ, TIER_MODIFY, TIER_DESTRUCTIVE,
    REMOTE_SOURCES, KNOWN_SOURCES,
    effective_tier_limit, permission_denied_message, tier_label,
)

# Rechte-Stufen und Quellen kommen zentral aus jarvis.permissions. Die
# globale Einstellung 'permission_max_tier' gilt fuer ALLE Quellen; fuer
# web/telegram/satellite gilt zusaetzlich die remote_*_max_tier-Grenze.
# Unbekannte Quellen bleiben sicherheitshalber nur lesend.

# Direkte Eingabe- und Steuerungswerkzeuge: laufen aus JEDER bekannten Quelle
# sofort ohne Bestaetigungsfrage (Nutzerwunsch 19.12.2026: volle Kontrolle ueber
# Maus, Tastatur, Fenster, Browser und Bildschirme).
NO_CONFIRM_TOOLS = frozenset({
    "pc_control", "move_mouse", "click", "press_key", "type_text", "scroll",
    "browser_control", "window_control", "focus_window", "move_window_to_monitor",
    "maximize_window", "minimize_window", "restore_window", "close_window",
    "move_resize_window", "move_windows_to_monitor", "list_monitors",
    "screenshot", "look_at_screen", "open_url", "open_app", "open_path",
    "media_control", "media_seek", "play_music",
    "set_always_on_top", "set_system_volume", "set_app_volume",
    "set_active_window_volume", "mute_system", "mute_app",
    "lock_computer",
})

# Quellen-Kontext fuer verschachtelte Aufrufe (Presets fuehren weitere
# execute()-Aufrufe innerhalb eines Werkzeuglaufs aus). Der Kontext wird an
# jeden Thread gebunden, damit ein Preset die Quelle SEINES Aufrufs erbt
# und nichts ausserhalb eines konkreten Werkzeuglaufs haengen bleibt.
import threading as _threading

_SOURCE_CONTEXT = _threading.local()

TOOL_TIERS: Dict[str, int] = {
    # --- Stufe 1: Lesen/Sicher (kein Zustandswechsel) ---
    "screenshot": TIER_READ, "send_screen_to_phone": TIER_READ,
    "read_screen": TIER_READ,
    "look_at_screen": TIER_READ, "get_latest_item": TIER_READ,
    "list_search_locations": TIER_READ, "memory_search": TIER_READ,
    "recall": TIER_READ, "read_clipboard": TIER_READ,
    "self_check": TIER_READ, "ask_user": TIER_READ,
    "get_active_window": TIER_READ, "list_files": TIER_READ,
    "verify": TIER_READ, "wait_for": TIER_READ, "plan": TIER_READ,  # Schritt 9
    "fetch_url": TIER_READ, "read_document": TIER_READ,  # Schritt 10
    "search_files": TIER_READ, "read_file": TIER_READ,
    "find_duplicates": TIER_READ,
    "binary_info": TIER_READ,
    "list_audio_apps": TIER_READ,    "get_system_volume": TIER_READ, "system_info": TIER_READ,
    "list_processes": TIER_READ, "find_processes": TIER_READ,
    "get_ui_state": TIER_READ, "list_ui_elements": TIER_READ,
    "find_ui_element": TIER_READ, "battery_status": TIER_READ,
    "get_clock": TIER_READ, "show_preset": TIER_READ,
    "list_presets": TIER_READ, "list_voices": TIER_READ,
    "list_windows": TIER_READ, "list_monitors": TIER_READ, "calculate": TIER_READ,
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
    "pc_control": TIER_MODIFY,
    "click": TIER_MODIFY, "move_mouse": TIER_MODIFY, "scroll": TIER_MODIFY,
    "set_voice": TIER_MODIFY, "open_clip_or_screenshot": TIER_MODIFY,
    "clip_save": TIER_MODIFY, "clip_status": TIER_READ,
    "clip_last": TIER_READ, "clip_open": TIER_MODIFY,
    "clip_list": TIER_READ,
    "add_search_location": TIER_MODIFY, "remove_search_location": TIER_MODIFY,
    "set_brightness": TIER_MODIFY, "adjust_brightness": TIER_MODIFY,
    "get_brightness": TIER_READ,
    "play_local_music": TIER_MODIFY, "pause_local_music": TIER_MODIFY,
    "resume_local_music": TIER_MODIFY, "stop_local_music": TIER_MODIFY,
    "next_local_music": TIER_MODIFY,
    "memory_save": TIER_MODIFY, "remember": TIER_MODIFY,
    "write_file": TIER_MODIFY, "append_file": TIER_MODIFY,
    "replace_in_file": TIER_MODIFY,
    "create_folder": TIER_MODIFY, "move_file": TIER_MODIFY,
    "copy_file": TIER_MODIFY, "rename_file": TIER_MODIFY,
    "zip_files": TIER_MODIFY, "unzip_file": TIER_MODIFY,
    "set_app_volume": TIER_MODIFY, "mute_app": TIER_MODIFY,
    "set_active_window_volume": TIER_MODIFY, "set_system_volume": TIER_MODIFY,
    "mute_system": TIER_MODIFY, "media_control": TIER_MODIFY,
    "window_control": TIER_MODIFY, "focus_window": TIER_MODIFY,
    "browser_control": TIER_MODIFY,
    "move_window_to_monitor": TIER_MODIFY, "move_resize_window": TIER_MODIFY,
    "maximize_window": TIER_MODIFY,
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
    "call_control": TIER_MODIFY,  # Anruf auflegen
    "call_user": TIER_MODIFY,     # proaktiver Anruf ans Handy
    "schedule": TIER_MODIFY, "profile": TIER_MODIFY, "undo": TIER_MODIFY,  # Schritt 10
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
    "run_command": TIER_DESTRUCTIVE,      # fuehrt Shell-Befehl aus (mit Bestaetigung)
    "set_focus_mode": TIER_DESTRUCTIVE,   # beendet Hintergrundprozesse
    "write_own_source": TIER_DESTRUCTIVE, # eigene Quelldatei aendern (lokal bestaetigungspflichtig)
    "create_tool": TIER_DESTRUCTIVE,      # neues Werkzeug dauerhaft speichern
    "python": TIER_DESTRUCTIVE,           # sandboxed Code (Schritt 10)
}


class ToolRegistry:
    def __init__(self, settings, ocr_reader: Optional[OCRReader] = None) -> None:
        self.settings = settings
        self.ocr_reader = ocr_reader or OCRReader(settings.ocr_language)
        self._tools: Dict[str, Tool] = {}
        # Alias-Layer: versteckte Gruppen (action -> Action-Tool) und
        # alte Namen -> (Gruppe, action). Nichts davon steht in specs_json,
        # solange kein Gruppen-Wrapper in _tools registriert wird.
        self._groups: Dict[str, Dict[str, Tool]] = {}
        self._aliases: Dict[str, Tuple[str, str]] = {}
        # Schritt 9: Plan-Zustand fuer das Tool 'plan' (neutrales Modul).
        self._task_plan = TaskPlan()
        # Schritt 10: Undo-Stack (nur sicher umkehrbare Aktionen, max. 20).
        self._undo_stack: List[Dict[str, Any]] = []
        self._undo_lock = _threading.Lock()
        self._register_all()
        self._register_workshop()
        self._apply_builtin_aliases()
        self._register_builtin_group_tools()

    def _add(self, tool: Tool) -> None:
        # Rechte-Stufe bestimmen (Job 4.1): explizite Tabelle vorrangig,
        # sonst konservative Herleitung aus dem risky-Flag. Neue Werkzeuge
        # ohne Eintrag landen damit nie auf Tier 1 (freigeschaltet).
        if tool.tier == 0:
            tool.tier = TOOL_TIERS.get(
                tool.name, TIER_DESTRUCTIVE if tool.risky else TIER_MODIFY)
        self._tools[tool.name] = tool

    def tier_of(self, name: str, args: Any = None) -> int:
        """Rechte-Stufe des aufgeloesten Action-Tools; 2 fuer unbekannte Namen."""
        res = self._resolve_call(name, args)
        return res.tool.tier if res.tool is not None else TIER_MODIFY

    def audit(self, action: str, source: str = "", tool: str = "",
              args: Optional[Dict[str, Any]] = None, ok: bool = False,
              error: Optional[str] = None, confirm: Optional[bool] = None,
              verified: Optional[str] = None,
              tier: Optional[int] = None,
              group: Optional[str] = None,
              tool_action: Optional[str] = None) -> bool:
        """Schreibt einen Audit-Eintrag; Gruppe/Action gelten pro Action."""
        if tool and (group is None or tool_action is None or tier is None):
            res = self._resolve_call(str(tool), args)
            if res.tool is not None and not res.error:
                if group is None:
                    group = res.group
                if tool_action is None:
                    tool_action = res.action
                if tier is None:
                    tier = res.tool.tier
        return write_action_audit(action, source, tool, args, ok, error,
                                  confirm, verified, tier,
                                  group=group, tool_action=tool_action)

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

    def _source_tier_limit(self, source: str) -> int:
        """Hoechste erlaubte Stufe einer Quelle (harte Obergrenze).

        Fuer ALLE Quellen gilt ``permission_max_tier`` (1..3). Fuer web,
        telegram und satellite gilt zusaetzlich die jeweilige remote-Grenze.
        Unbekannte Quellen sind nur lesend. Eine Bestaetigung hebt diese
        Grenze niemals auf.
        """
        return effective_tier_limit(self.settings, source)

    def tier_denial(self, tier: int, source: str = "gui") -> "str | None":
        """Zentrale Stufenpruefung fuer Pfade ausserhalb von execute()."""
        src = (source or "").strip().lower()
        try:
            need = int(tier)
        except (TypeError, ValueError):
            need = TIER_MODIFY
        if src not in KNOWN_SOURCES:
            if need != TIER_READ:
                return (
                    "Die Quelle dieser Anfrage ist nicht eindeutig zuordenbar. "
                    "Aus Sicherheitsgruenden fuehre ich nur Aktionslose/lesende "
                    f"Aufrufe aus; diese Aktion (Stufe {need}) wurde verweigert."
                )
            return None
        limit = effective_tier_limit(self.settings, src)
        if need > limit:
            return permission_denied_message(self.settings, need, src)
        return None

    def requires_confirmation(
            self, name: str, args: Dict[str, Any], source: str = "") -> bool:
        """Bestaetigung noetig?

        * Direkteingabe/-steuerung (NO_CONFIRM_TOOLS) fragen nie.
        * Hauptschalter 'Vor Aktionen nachfragen' aus -> nichts fragen.
        * An: risky-/risk_check-Werkzeuge, Stufe 3 ab PC und alle Stufe-2/3-
          Aktionen entfernter Quellen (web/telegram/satellit) fragen nach.
          Bestaetigungen koennen die harte Rechte-Grenze (permission_max_tier /
          remote_*_max_tier) nie freigeben.
        """
        res = self._resolve_call(name, args)
        tool = res.tool
        if tool is None or res.error:
            return False
        src = (source or "").strip().lower()
        tier = int(getattr(tool, "tier", TIER_MODIFY) or TIER_MODIFY)
        # Gesperrte Aktionen werden nie per Rueckfrage 'freigegeben': execute
        # lehnt sie zentral mit der Rechte-Begruendung ab.
        if src not in KNOWN_SOURCES or tier > self._source_tier_limit(src):
            return False
        # Direkteingabe (Maus/Tastatur/Fenster/Browser) nie mit Rueckfrage -
        # pro Action-Tool (bisheriger Name oder konkrete Action).
        if self._is_no_confirm(tool, res.action):
            return False
        # Schritt 10: Werkzeuge mit force_confirm fragen IMMER - unabhaengig
        # vom Hauptschalter (z.B. python-Sandbox).
        if bool(getattr(tool, "force_confirm", False)):
            return True
        # Hauptschalter: "Vor Aktionen nachfragen" aus -> nichts fragen.
        # Vorher wurden Stufe 3 (und Fernzugriff) unabhaengig von dieser
        # Einstellung immer bestaetigt - der Schalter tat also nichts.
        if not bool(getattr(self.settings, "require_confirmation", True)):
            return False
        check_args = res.args if isinstance(res.args, dict) else dict(args or {})
        if tool.is_risky(check_args):
            return True
        if src in REMOTE_SOURCES and tier >= TIER_MODIFY:
            return True
        if tier >= TIER_DESTRUCTIVE:
            return True
        return False

    def _permission_denial(
            self, tool: Tool, source: str, confirm_approved: bool,
            action: Optional[str] = None
    ) -> "str | None":
        """Quellen-/Stufen-Enforcement. None = erlaubt.

        Regel:
        * Die Einstellung 'Jarvis-Rechte' (permission_max_tier) ist eine harte
          Obergrenze fuer ALLE Quellen (gui, call, web, telegram, satellite)
          und alle Tools (auch direkte Steuerung und Gruppen-Actions).
        * web/telegram/satellite sind zusaetzlich auf remote_*_max_tier
          begrenzt; wirksam ist der kleinere Wert.
        * Eine Bestaetigung (confirm_approved=True) hebt die Stufe NIE auf.
        * 'Vor Aktionen nachfragen' steuert nur, ob erlaubte Stufe-2/3-
          Aktionen zusaetzlich bestaetigt werden muessen.
        * Direkteingabe/-steuerung (NO_CONFIRM_TOOLS) laeuft ohne Rueckfrage,
          aber nur innerhalb der erlaubten Stufe.
        * Unbekannte/nicht zuordenbare Quellen: nur lesen.
        """
        tier = int(getattr(tool, "tier", TIER_MODIFY) or TIER_MODIFY)
        src = (source or "").strip().lower()
        if src not in KNOWN_SOURCES:
            if tier != TIER_READ:
                return (
                    "Die Quelle dieser Anfrage ist nicht eindeutig zuordenbar. "
                    "Aus Sicherheitsgruenden fuehre ich nur Aktionslose/lesende "
                    "Aufrufe aus; diese Aktion (Stufe "
                    f"{tier}) wurde verweigert.")
            return None
        gate = bool(getattr(self.settings, "require_confirmation", True))
        limit = self._source_tier_limit(src)
        if tier > limit:
            return permission_denied_message(self.settings, tier, src)
        if self._is_no_confirm(tool, action):
            return None
        if bool(getattr(tool, "force_confirm", False)) and not confirm_approved:
            return ("Dieses Werkzeug verlangt immer eine ausdrueckliche "
                    "Bestaetigung (Stufe "
                    f"{tier}). Bitte zuerst bestaetigen lassen.")
        if gate and not confirm_approved:
            if src in REMOTE_SOURCES and tier >= TIER_MODIFY:
                return (
                    f"Stufe {tier} ueber '{src}' braucht eine Bestaetigung. "
                    "Abschaltbar ueber 'Vor Aktionen nachfragen'.")
            if tier >= TIER_DESTRUCTIVE:
                return (
                    "Diese Aktion (Stufe 3 - zerstoerend/systemkritisch) "
                    "braucht eine Bestaetigung. Abschaltbar in den "
                    "Einstellungen unter 'Vor Aktionen nachfragen'.")
        return None

    def execute(self, name: str, args: Dict[str, Any],
                source: str = "", confirm_approved: bool = False) -> Tuple[bool, str]:
        # Quelle bestimmen: explizit uebergeben ODER vom aufrufenden
        # Werkzeuglauf vererbt (Presets). Fehlt beides, gilt die Anfrage
        # als nicht zuordenbar -> strengste Stufe (nur lesen).
        src = ((source or "").strip().lower()
               or (getattr(_SOURCE_CONTEXT, "source", "") or ""))
        # Alias-Layer: alten Namen/Gruppenaufruf zu (Gruppe, action) aufloesen.
        # Rechte, Stufe, Bestaetigung, Verify und Audit gelten pro Action-Tool.
        call_args = args if args is not None else {}
        res = self._resolve_call(name, call_args)
        work = dict(res.args) if isinstance(res.args, dict) else res.args
        if work is None:
            work = {}
        if res.tool is None:
            if res.group is not None:
                wrapper = self._tools.get(res.group)
                self.audit(action="failed", source=src, tool=res.group,
                           args=work, ok=False, error=res.error,
                           confirm=bool(confirm_approved),
                           tier=wrapper.tier if wrapper is not None else None,
                           group=res.group, tool_action=res.action)
                return False, res.error or f"Unbekanntes Tool '{name}'."
            return False, res.error or f"Unbekanntes Tool '{name}'."
        tool = res.tool
        group = res.group
        action = res.action
        if res.error:
            self.audit(action="failed", source=src, tool=tool.name, args=work,
                       ok=False, error=res.error, confirm=bool(confirm_approved),
                       tier=tool.tier, group=group, tool_action=action)
            return False, res.error
        denial = self._permission_denial(tool, src, confirm_approved, action=action)
        if denial is not None:
            self.audit(action="denied", source=src, tool=tool.name, args=work,
                       ok=False, error=denial, confirm=bool(confirm_approved),
                       tier=tool.tier, group=group, tool_action=action)
            log.info("Tool '%s' verweigert (Quelle='%s', Stufe=%d)",
                     tool.name, src or "unbekannt", tool.tier)
            return False, denial
        # WICHTIG: validate mutiert args (Typkorrekturen) - deshalb das
        # ERGEBNIS weiterverwenden, nicht das Original.
        ok, message = self.validate(name, work)
        if not ok:
            self.audit(action="failed", source=src, tool=tool.name, args=work,
                       ok=False, error=message, confirm=bool(confirm_approved),
                       tier=tool.tier, group=group, tool_action=action)
            return False, message
        # Gruppenaufruf system/power: power_mode ist der Zielzustand des alten
        # Handlers power_action(action=...). Alte Aufrufe von power_action
        # (ohne Gruppenselektor) bleiben unveraendert.
        if (str(name or "").strip().lower() == "system"
                and group == "system" and action == "power"
                and isinstance(work, dict) and "power_mode" in work):
            work["action"] = str(work.pop("power_mode")).strip().lower()
        filtered = ({k: v for k, v in work.items() if k in tool.parameters}
                    if isinstance(work, dict) else {})
        # Job 4.3: kritische Aktionen duerfen erst nach erfolgreichem Audit-
        # Start ausgefuehrt werden (Sicherheitsregel: nichts unbemerkt laeuft).
        started_ok = self.audit(action="started", source=src, tool=tool.name,
                                args=work, ok=True, confirm=bool(confirm_approved),
                                tier=tool.tier, group=group, tool_action=action)
        if not started_ok:
            return False, (
                "Audit-Log konnte nicht geschrieben werden - "
                "Aktion aus Sicherheitsgruenden verweigert.")
        parent_source = getattr(_SOURCE_CONTEXT, "source", "")
        _SOURCE_CONTEXT.source = src
        undo_snapshot = self._make_undo_snapshot(tool.name, work, src)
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
                       tool=tool.name, args=work, ok=final_ok, error=final_error,
                       confirm=bool(confirm_approved), verified=final_verify_state,
                       tier=tool.tier, group=group, tool_action=action)
            if final_ok and undo_snapshot is not None and tool.name != "undo":
                self._push_undo(undo_snapshot)
            return final_ok, final_result
        except TypeError as exc:
            self.audit(action="failed", source=src, tool=tool.name, args=work,
                       ok=False, error=str(exc), confirm=bool(confirm_approved),
                       verified=None, tier=tool.tier, group=group,
                       tool_action=action)
            log.exception("Falsche Tool-Argumente: %s", tool.name)
            return False, f"Falsche Argumente fuer '{tool.name}': {exc}"
        except Exception as exc:
            self.audit(action="failed", source=src, tool=tool.name, args=work,
                       ok=False, error=str(exc), confirm=bool(confirm_approved),
                       verified=None, tier=tool.tier, group=group,
                       tool_action=action)
            log.exception("Tool-Ausfuehrung fehlgeschlagen: %s", tool.name)
            return False, f"Ausfuehrung von '{tool.name}' fehlgeschlagen: {exc}"
        finally:
            _SOURCE_CONTEXT.source = parent_source

    def _make_undo_snapshot(self, tool_name: str, args: Dict[str, Any],
                            source: str) -> Optional[Dict[str, Any]]:
        """Schritt 10: Undo-Snapshot vor einer sicher umkehrbaren Aktion."""
        if tool_name == "undo":
            return None
        try:
            snapshot = undo_tools.snapshot_for_tool(tool_name, dict(args or {}))
        except Exception:
            log.debug("Undo-Snapshot fuer %s nicht moeglich", tool_name, exc_info=True)
            return None
        if not snapshot:
            return None
        entry = dict(snapshot)
        entry["tool"] = tool_name
        entry["source"] = source
        entry["created"] = datetime.now().astimezone().isoformat(timespec="seconds")
        return entry

    def _push_undo(self, snapshot: Dict[str, Any]) -> None:
        with self._undo_lock:
            self._undo_stack.append(dict(snapshot))
            if len(self._undo_stack) > 20:
                self._undo_stack = self._undo_stack[-20:]

    def _undo_tool(self, action: str = "") -> Tuple[bool, str]:
        """Tool 'undo': letzte sichere Aktion rueckgaengig machen."""
        act = re.sub(r"[\s-]+", "_", str(action or "").strip().lower())
        if act in ("", "undo", "last", "pop", "rueckgaengig", "rückgängig",
                   "widerruf", "zurueck", "zurück"):
            with self._undo_lock:
                if not self._undo_stack:
                    return False, "Es gibt nichts, was sicher rueckgaengig gemacht werden kann."
                entry = self._undo_stack.pop()
            ok, message = undo_tools.perform_undo(entry)
            if not ok:
                # Fehlgeschlagener Versuch bleibt erhalten (erneut versuchbar).
                with self._undo_lock:
                    self._undo_stack.append(entry)
                return False, message
            tool = entry.get("tool") or "?"
            return True, f"Rueckgaengig gemacht ({tool}): {message}"
        if act in ("list", "status", "show", "anzeigen"):
            with self._undo_lock:
                entries = list(reversed(self._undo_stack))
            if not entries:
                return True, "Keine rueckgaengig machbaren Aktionen gespeichert."
            lines = [f"Rueckgaengig moeglich ({len(entries)}):"]
            for index, entry in enumerate(entries, start=1):
                desc = entry.get("description") or entry.get("tool") or "Aktion"
                lines.append(f"{index}. {desc} [{entry.get('tool') or '?'}]")
            return True, "\n".join(lines)
        if act in ("clear", "reset", "leeren"):
            with self._undo_lock:
                count = len(self._undo_stack)
                self._undo_stack.clear()
            return True, f"Undo-Verlauf geleert ({count} Eintrag/Eintraege)."
        return False, (f"Unbekannte Aktion '{action}' fuer undo. "
                       "Erlaubt: undo, list, clear.")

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
            verify_check=_verify_open_app_state,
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
                "Bricht einen geplanten Herunterfahren-Countdown ab "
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
                "laufen soll: 'in Spotify' (Linux: Spotube), 'in Brave', 'in Chrome', 'in Edge', "
                "'in Firefox', 'in Opera', 'in Vivaldi', 'in YouTube' oder "
                "'in YouTube Music'. Ohne 'source' waehlt Jarvis automatisch "
                "(Spotify/Spotube, sonst YouTube)."
            ),
            parameters={
                "query": {"type": "string", "description": "Songname und/oder Kuenstler, z.B. 'Paparazzi Lady Gaga'"},
                "source": {"type": "string", "description": "Ziel-App: 'spotify' (bedeutet auf Linux Spotube), 'brave', 'chrome', 'edge', 'firefox', 'opera', 'vivaldi', 'youtube' oder 'youtube music'. Leer = automatisch."},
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
            # input_control.press_key erwartet den Parameter 'combo' -
            # ohne Wrapper lief jeder press_key-Aufruf in einen TypeError.
            func=lambda keys: input_control.press_key(
                pc_control._keys_string(keys)),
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
            name="pc_control",
            description=(
                "Steuert Maus UND Tastatur vollstaendig: move_mouse (x,y oder "
                "dx,dy relativ), click/double_click/right_click/middle_click, "
                "mouse_down, mouse_up, drag (x,y,x2,y2), scroll (amount, horizontal?), "
                "press_key (keys, z.B. 'ctrl+c' oder 'super'), key_down/key_up, "
                "type_text (text), cursor_position. Fuer JEDE Maus-/Tastatur-Aktion "
                "dieses Tool nutzen; es hat volle Rechte und funktioniert auf allen Monitoren."
            ),
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["move_mouse", "click", "double_click", "right_click",
                             "middle_click", "mouse_down", "mouse_up", "drag",
                             "scroll", "press_key", "key_down", "key_up",
                             "type_text", "cursor_position"],
                    "description": ("Aktion; move_mouse ohne Koordinaten bewegt die Maus "
                                   "ca. 80 Pixel nach rechts."),
                },
                "x": {"type": "number", "description": "X-Ziel in Bildschirm-Pixeln (alle Monitore)"},
                "y": {"type": "number", "description": "Y-Ziel in Bildschirm-Pixeln"},
                "x2": {"type": "number", "description": "Ziel-X bei drag"},
                "y2": {"type": "number", "description": "Ziel-Y bei drag"},
                "dx": {"type": "number", "description": "Relative X-Bewegung in Pixeln (move_mouse/drag)"},
                "dy": {"type": "number", "description": "Relative Y-Bewegung in Pixeln"},
                "button": {"type": "string", "enum": ["left", "right", "middle"], "description": "Maustaste (Standard left)"},
                "clicks": {"type": "integer", "description": "Anzahl Klicks (Standard 1)"},
                "amount": {"type": "integer", "description": "Scroll-Betrag: positiv hoch, negativ runter (z.B. -300)"},
                "horizontal": {"type": "integer", "description": "Waagerechter Scroll-Betrag (optional)"},
                "keys": {
                    "type": "array", "items": {"type": "string"},
                    "description": "Taste(n) oder Kombination, z.B. ['ctrl','c'] oder ['super']; auch 'strg+s' moeglich",
                },
                "text": {"type": "string", "description": "Text fuer type_text"},
                "duration": {"type": "number", "description": "Dauer in Sekunden fuer drag (Standard 0.3)"},
            },
            required=[],
            func=pc_control.pc_control,
            risk_check=lambda a: False,
        ))
        self._add(Tool(
            name="screenshot",
            description="Erstellt einen Screenshot und speichert ihn als PNG.",
            parameters={
                "monitor": {
                    "type": "string",
                    "description": ("Optional: Bildschirm-Nummer ('1' = Hauptbildschirm, "
                                   "'2' = zweiter Bildschirm). Leer = ganzer Desktop."),
                },
            },
            required=[],
            func=lambda monitor=None: screen_tools.take_screenshot(monitor),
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
                "monitor": {
                    "type": "string",
                    "description": ("Optional: '1' = Hauptbildschirm, '2' = zweiter "
                                   "Bildschirm. Weglassen = ganzer Desktop."),
                },
            },
            required=["question"],
            func=lambda question="Beschreibe den Bildschirminhalt.", monitor=None: (
                screen_tools.capture_for_vision(question, monitor)),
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
                "Setzt die Bildschirmhelligkeit auf 0-100%. Ohne monitor gilt der Wert "
                "fuer ALLE Monitore (Linux: DDC/CI ueber ddcutil). Nutze das sofort, "
                "wenn der Nutzer die Helligkeit aendern will, z.B. 'Helligkeit auf 60%'. "
                "Nennt er einen Monitor ('zweiter Monitor', 'SB243Y'), gib ihn in monitor an. "
                "Kuendige nicht nur an, sondern rufe das Tool auf."
            ),
            parameters={
                "level": {"type": "integer", "description": "Zielhelligkeit in Prozent (0-100), z.B. 60"},
                "monitor": {"type": "string", "description": "Optional: Monitor-Nummer ('1', '2') oder Name/Anschluss ('SB243Y', 'HDMI', 'intern'). Leer = alle Monitore."},
            },
            required=["level"],
            func=screen_tools.set_brightness,
        ))
        self._add(Tool(
            name="adjust_brightness",
            description=(
                "Aendert die Bildschirmhelligkeit relativ, z.B. 'mache es heller' (+15) "
                "oder 'dunkler' (-15). Ohne monitor gilt es fuer alle Monitore. "
                "Auch hier sofort aufrufen, nicht nur ankuendigen."
            ),
            parameters={
                "delta": {"type": "integer", "description": "Relative Aenderung in Prozent, positiv = heller, negativ = dunkler, z.B. +10 oder -15"},
                "monitor": {"type": "string", "description": "Optional: Monitor-Nummer ('1', '2') oder Name/Anschluss ('SB243Y', 'HDMI', 'intern'). Leer = alle Monitore."},
            },
            required=["delta"],
            func=screen_tools.adjust_brightness,
        ))
        self._add(Tool(
            name="get_brightness",
            description=(
                "Liest die aktuelle Bildschirmhelligkeit (0-100) je Monitor."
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
                "ext": {"type": "string", "description": "Optionale Dateierweiterung fuer Treffer, z.B. 'pdf' (ohne Punkt)"},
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
                "ext": {"type": "string", "description": "Optionale Dateierweiterung fuer Treffer, z.B. 'pdf' (ohne Punkt)"},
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
            name="replace_in_file",
            description=(
                "Aendert gezielt einen Text-/Code-Schnipsel in einer bestehenden "
                "Textdatei (ersetzen, einfuegen, umbenennen), ohne die ganze Datei "
                "neu zu schreiben. 'find' muss exakt vorkommen; ohne all=true nur "
                "wenn die Stelle eindeutig ist. Vorher mit read_file pruefen."
            ),
            parameters={
                "path": {"type": "string", "description": "Dateipfad, z.B. 'projekte/app.py'"},
                "find": {"type": "string", "description": "Exakter vorhandener Text/Schnipsel"},
                "replace": {"type": "string", "description": "Neuer Text (darf leer sein zum Entfernen)"},
                "all": {"type": "boolean", "description": "true = alle Vorkommen ersetzen (Standard: nur ein eindeutiges Vorkommen)"},
            },
            required=["path", "find", "replace"],
            func=file_tools.replace_in_file,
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
                "Verschiebt eine Datei in den Papierkorb (sicher, kein "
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
            description="Setzt die SYSTEM-Master-Lautstaerke (0-100) des Systems, also ALLES - nicht nur eine App. Z.B. 'mache den PC leiser' oder 'stelle Systemlautstaerke auf 30%'.",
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
                "Steuert Musik/Medien in jedem laufenden Player (Spotify, Browser, "
                "VLC ...): Wiedergabe starten/pausieren/stoppen, Song ueberspringen "
                "(next), vorheriger Song (previous), vorspulen/zurueckspulen "
                "(forward/back mit amount in Sekunden), Lautstaerke."
            ),
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["play_pause", "play", "pause", "stop", "next", "previous",
                             "forward", "back", "volume_up", "volume_down", "mute"],
                    "description": ("Aktion: 'play'/'pause'/'stop' = gezielt starten/anhalten/"
                                    "stoppen, 'play_pause' = umschalten, 'next' = Song "
                                    "ueberspringen, 'previous' = vorheriger Song, "
                                    "'forward'/'back' = spulen"),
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
            description="Steuert das aktive Fenster: Vollbild, maximieren, minimieren, wiederherstellen, Fensterwechsel, Desktop anzeigen oder schliessen.",
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["fullscreen", "maximize", "minimize", "restore", "switch_window", "show_desktop", "close"],
                    "description": "Aktion: 'fullscreen', 'maximize', 'minimize', 'restore' (normal wiederherstellen), 'switch_window', 'show_desktop', 'close'",
                },
            },
            required=["action"],
            func=system_tools.window_control,
            # Nur das Schliessen braucht eine Rueckfrage (das confirm_template
            # unten war vorher tote Konfiguration, weil risky immer False war).
            risk_check=lambda a: str(a.get("action", "")).strip().lower() == "close",
            confirm_template="Das aktive Fenster soll geschlossen werden ({action}). Fortfahren?",
        ))
        self._add(Tool(
            name="focus_window",
            description=(
                "Holt ein bestimmtes Programmfenster in den Vordergrund (anhand eines "
                "Titelteils), z.B. 'hol Chrome nach vorne' oder 'zeig Spotify'. "
                "Wenn der Nutzer einen Bildschirm nennt (z.B. 'Bildschirm 2'), wird das "
                "Fenster optional zuerst auf diesen Bildschirm verschoben und dann in "
                "den Vordergrund geholt (monitor angeben)."
            ),
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Chrome', 'Spotify'"},
                "monitor": {
                    "type": "string",
                    "description": (
                        "Nur wenn der Nutzer einen Bildschirm nennt: '1'/'primary' oder "
                        "'2'/'secondary' (z.B. 'Bildschirm 2'). Sonst weglassen."
                    ),
                },
                "fullscreen": {
                    "type": "boolean",
                    "description": "Optional: true = Vollbild an, false = Vollbild aus (leer = unveraendert).",
                },
            },
            required=[],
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
                "monitor": {"type": "string", "description": "Zielmonitor: '1'/'primary' (Haupt) oder '2'/'secondary'"},
                "fullscreen": {
                    "type": "boolean",
                    "description": "Optional: true = Vollbild an, false = Vollbild aus (leer = unveraendert).",
                },
            },
            required=["monitor"],
            func=system_tools.move_window_to_monitor,
            risk_check=lambda a: False,
        ))
        self._add(Tool(
            name="browser_control",
            description=(
                "Steuert den Browser (Brave/Chrome/Firefox): Tabs schliessen "
                "(close_tab), neuen Tab, Tab wechseln, Vollbild (fullscreen), "
                "Wiedergabe play_pause, Vollbild, zurueck/vor, neu laden, "
                "URL oeffnen und neuestes YouTube-Video starten "
                "(open_newest_video mit channel)."
            ),
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["close_tab", "new_tab", "next_tab", "previous_tab",
                             "reopen_tab", "switch_tab", "close_window", "back",
                             "forward", "reload", "address_bar", "fullscreen",
                             "enter_fullscreen", "exit_fullscreen", "play_pause",
                             "mute_tab", "open_url", "open_newest_video", "focus"],
                    "description": ("Aktion: close_tab = aktiven Tab schliessen (Strg+W), "
                                   "open_newest_video = neuestes YouTube-Video oeffnen/starten, "
                                   "fullscreen = F11-Toggle, enter_fullscreen/fullscreen_on = Vollbild an, "
                                   "exit_fullscreen/fullscreen_off = Vollbild aus, "
                                   "play_pause = Video play/pause."),
                },
                "title": {"type": "string", "description": "Browser-Fenster, z.B. 'Brave' (leer = automatisch)"},
                "url": {"type": "string", "description": "URL bei open_url/new_tab"},
                "tab": {"type": "integer", "description": "Tab-Nummer bei switch_tab (1-9)"},
                "channel": {"type": "string", "description": "YouTube-Kanal bei open_newest_video, z.B. '@Papaplatte' oder Name"},
            },
            required=[],
            func=browser_control.browser_control,
            risk_check=lambda a: False,
        ))
        self._add(Tool(
            name="maximize_window",
            description=(
                "Maximiert ein bestimmtes Programmfenster (anhand eines Titelteils), "
                "z.B. 'maximiere Chrome' oder 'mach Spotify gross'."
            ),
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Chrome'. Leer = aktives Fenster."},
            },
            required=[],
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
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Discord'. Leer = aktives Fenster."},
            },
            required=[],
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
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Chrome'. Leer = aktives Fenster."},
            },
            required=[],
            func=system_tools.restore_window,
            risk_check=lambda a: False,
        ))
        self._add(Tool(
            name="move_resize_window",
            description=(
                "Verschiebt ein Fenster (Titelteil) an eine Position und/oder aendert "
                "seine Groesse, z.B. 'mach das Browserfenster 1000x700' oder 'verschiebe "
                "Spotify nach rechts'. Mindestens x, y, width oder height angeben; "
                "nicht genannte Werte bleiben. Fuer ganzen Bildschirm: move_window_to_monitor."
            ),
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Brave', 'Spotify'"},
                "x": {"type": "integer", "description": "Neue linke Position in Pixeln"},
                "y": {"type": "integer", "description": "Neue obere Position in Pixeln"},
                "width": {"type": "integer", "description": "Neue Fensterbreite in Pixeln"},
                "height": {"type": "integer", "description": "Neue Fensterhoehe in Pixeln"},
            },
            required=["title"],
            func=system_tools.move_resize_window,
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
            description="Sperrt den PC sofort (Bildschirmsperre).",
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
            description="Stellt das System-Design auf Hell oder Dunkel um.",
            parameters={
                "mode": {"type": "string", "enum": ["light", "dark"],
                         "description": "'light' (hell) oder 'dark' (dunkel)"},
            },
            required=["mode"],
            func=system_tools.set_theme,
        ))
        self._add(Tool(
            name="set_wallpaper",
            description="Setzt ein Bild als Desktop-Hintergrund.",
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
            description=("Schliesst ein Fenster (Titelteil). Leer = aktives Fenster. "
                         "Fuer einen Browser-Tab browser_control(action='close_tab') nutzen."),
            parameters={
                "title": {"type": "string", "description": "Titelteil des Fensters, z.B. 'Chrome' (leer = aktives Fenster)"},
            },
            required=[],
            func=system_tools.close_window,
            risk_check=lambda a: False,
            risky=False,
        ))
        self._add(Tool(
            name="list_windows",
            description="Listet alle aktuell sichtbaren Fenster auf (Titel).",
            parameters={},
            required=[],
            func=system_tools.list_windows,
        ))
        self._add(Tool(
            name="list_monitors",
            description=("Listet alle Bildschirme mit Nummer (1 = Hauptbildschirm, "
                         "2 = zweiter), Groesse, Position und den Fenstern darauf auf. "
                         "Vor Fenster-Verschieben oder Bildschirm-Fragen nutzen."),
            parameters={},
            required=[],
            func=system_tools.list_monitors,
        ))
        # ---------------- Prozessverwaltung / UI-Automation ----------------
        self._add(Tool(
            name="list_processes",
            description=(
                "Listet laufende Prozesse mit PID, Prozessname, CPU-Last, "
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
            description="Leert den Papierkorb des Systems.",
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
        self._add(Tool(
            name="run_command",
            description=(
                "Fuehrt einen Systembefehl (Linux-Shell/bash, Windows cmd) auf dem PC "
                "aus und liefert Ausgabe und Exit-Code. Fuer Systemabfragen, Prozess-/"
                "Dateioperationen oder Programme ohne eigenes Werkzeug. Braucht immer "
                "eine Bestaetigung durch den Nutzer. Keine interaktiven Befehle."
            ),
            parameters={
                "command": {"type": "string", "description": "Auszufuehrender Befehl, z.B. 'uptime' oder 'systemctl --user status ...'"},
                "timeout": {"type": "integer", "description": "Maximale Laufzeit in Sekunden (1-120, Standard 30)"},
            },
            required=["command"],
            func=system_tools.run_command,
            risky=True,
            confirm_template="Dieser Befehl wird auf deinem PC ausgefuehrt:\n{command}\nFortfahren?",
        ))
        # Schritt 9: Ergebnis pruefen, auf Fenster/UI-Element warten und
        # mehrstufige Aufgaben planen. Alle drei sind reine Lese-/Hilfs-Tools
        # (Stufe 1) und bauen auf vorhandenen Bausteinen auf.
        self._add(Tool(
            name="verify",
            description=(
                "Prueft ein Ergebnis (Fenster offen, Datei da, Lautstaerke). "
                "Wann benutzen: nach Aktionen. Wann nicht: statt der Aktion."
            ),
            parameters={
                "kind": {
                    "type": "string",
                    "enum": ["window", "file", "volume"],
                    "description": (
                        "Was pruefen: 'window' = Fenster offen, 'file' = Datei/Ordner da, "
                        "'volume' = Systemlautstaerke."
                    ),
                },
                "name": {"type": "string", "description": "Fenster-Titelteil/App-Name (bei kind='window')."},
                "path": {"type": "string", "description": "Datei- oder Ordnerpfad (bei kind='file')."},
                "active": {"type": "boolean", "description": "true = Fenster muss im Vordergrund sein (kind='window', Standard false)."},
                "expected": {"type": "number", "description": "Erwartete Systemlautstaerke 0-100 (bei kind='volume')."},
                "tolerance": {"type": "number", "description": "Erlaubte Abweichung in Prozent (kind='volume', Standard 2)."},
            },
            required=["kind"],
            func=verify_tools.verify,
        ))
        self._add(Tool(
            name="wait_for",
            description=(
                "Wartet mit Timeout auf Fenster oder UI-Element. "
                "Wann benutzen: nach Start/Wechsel. Wann nicht: sofortiger Check (verify)."
            ),
            parameters={
                "kind": {
                    "type": "string",
                    "enum": ["window", "ui_element"],
                    "description": "'window' = Fenster offen, 'ui_element' = UI-Element sichtbar.",
                },
                "name": {"type": "string", "description": "Fenster-Titelteil/App-Name bzw. Elementname."},
                "timeout": {"type": "number", "description": "Maximale Wartezeit in Sekunden (0-60, Standard 10)."},
                "window_title": {"type": "string", "description": "Optional: Fenster fuer die UI-Element-Suche."},
            },
            required=["kind", "name"],
            func=verify_tools.wait_for,
        ))

        def _plan_tool(action: str = "", goal: str = "", steps=None,
                       step=None, note: str = ""):
            return self._task_plan.apply(action, goal=goal, steps=steps,
                                         step=step, note=note)

        self._add(Tool(
            name="plan",
            description=(
                "Legt fuer mehrstufige Aufgaben einen Plan an und hakt Schritte ab. "
                "Wann benutzen: ab 2 Schritten. Wann nicht: Einzelbefehl."
            ),
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["create", "start", "done", "fail", "skip", "status", "reset"],
                    "description": (
                        "Aktion: 'create' (Plan anlegen), 'start'/'done'/'fail'/'skip' "
                        "(Schritt markieren), 'status' (anzeigen), 'reset' (loeschen)."
                    ),
                },
                "goal": {"type": "string", "description": "Ziel der Aufgabe (bei create)."},
                "steps": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Schritte in Reihenfolge (bei create).",
                },
                "step": {"type": "integer", "description": "Schritt-Nummer 1-basiert (bei start/done/fail/skip)."},
                "note": {"type": "string", "description": "Optionale Notiz zum Schritt."},
            },
            required=["action"],
            func=_plan_tool,
        ))

        # ------------------------------------------------------------------
        # Schritt 10: python, fetch_url, read_document, schedule, profile, undo
        # ------------------------------------------------------------------
        self._add(Tool(
            name="python",
            description=(
                "Fuehrt Python-Code sandboxed aus (Zeitlimit, kein Netz/System). "
                "Wann benutzen: Rechnen/Logik. Wann nicht: Dateien/Apps."
            ),
            parameters={
                "code": {"type": "string", "description": "Kurzer Python-Code (max. 20000 Zeichen)."},
                "timeout": {"type": "number", "description": "Zeitlimit in Sekunden (Standard 5, max. 30)."},
            },
            required=["code"],
            func=python_sandbox.run_python,
            tier=TIER_DESTRUCTIVE,
            risky=True,
            force_confirm=True,
            confirm_template=lambda a: (
                "Jarvis moechte Python-Code in der Sandbox ausfuehren:\n\n"
                + str((a or {}).get("code") or "")[:900]
                + "\n\nAusfuehren?"
            ),
        ))
        self._add(Tool(
            name="fetch_url",
            description=(
                "Liest Webseite (http/https) als Text. Wann benutzen: Artikel lesen. "
                "Wann nicht: Suchen (research) oder Browser (open_url)."
            ),
            parameters={
                "url": {"type": "string", "description": "Webadresse (http:// oder https://)."},
                "max_chars": {"type": "number", "description": "Maximale Textlaenge (Standard 6000)."},
            },
            required=["url"],
            func=web_fetch.fetch_url,
            tier=TIER_READ,
        ))
        self._add(Tool(
            name="read_document",
            description=(
                "Liest PDF/Word/Excel/Text mit Kurzfassung + Auszug. Wann benutzen: "
                "Dokument zusammenfassen. Wann nicht: bearbeiten/schreiben."
            ),
            parameters={
                "path": {"type": "string", "description": "Pfad zu PDF/DOCX/DOC/XLSX/TXT."},
                "max_chars": {"type": "number", "description": "Maximale Auszuglaenge (Standard 6000)."},
                "sheet": {"type": "string", "description": "Optional: Tabellenblatt-Name oder Nummer (Excel)."},
            },
            required=["path"],
            func=document_tools.read_document,
            tier=TIER_READ,
        ))

        def _schedule_tool(action: str = "", text: str = "", when: str = "",
                           in_seconds=None, repeat: str = "none", id: str = ""):
            source = getattr(_SOURCE_CONTEXT, "source", "") or "gui"
            return schedule_tools.schedule_call(
                action=action, text=text, when=when, in_seconds=in_seconds,
                repeat=repeat, id=id, source=source)

        self._add(Tool(
            name="schedule",
            description=(
                "Erinnerungen (add/list/cancel/clear). Wann benutzen: 'erinnere mich "
                "morgen 8'. Wann nicht: Timer in 5 Minuten (Fast-Path)."
            ),
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["add", "create", "list", "status", "cancel", "delete", "remove", "clear", "reset"],
                    "description": "Aktion: add (Standard), list, cancel, clear.",
                },
                "text": {"type": "string", "description": "Erinnerungstext/Notiz."},
                "when": {"type": "string", "description": "Zeit: 'morgen 08:00', 'heute 18:30', 'in 10 Minuten', ISO/Datum."},
                "in_seconds": {"type": "number", "description": "Alternative: Verzoegerung in Sekunden."},
                "repeat": {
                    "type": "string",
                    "enum": ["none", "daily", "weekly"],
                    "description": "Wiederholung: none (Standard), daily, weekly.",
                },
                "id": {"type": "string", "description": "ID der Erinnerung (bei cancel)."},
            },
            required=[],
            func=_schedule_tool,
            tier=TIER_MODIFY,
        ))
        self._add(Tool(
            name="profile",
            description=(
                "Feste Fakten ueber den Nutzer (set/get/list/delete/clear). Wann "
                "benutzen: Name/Beruf/Vorlieben. Wann nicht: Notizen/Gedaechtnis."
            ),
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["set", "get", "list", "delete", "clear"],
                    "description": "Aktion: set (Standard), get, list, delete, clear.",
                },
                "key": {"type": "string", "description": "Schluessel, z.B. 'Name' oder 'Beruf'."},
                "value": {"type": "string", "description": "Wert des Fakts (bei set)."},
            },
            required=[],
            func=profile_store.profile_call,
            tier=TIER_MODIFY,
        ))
        self._add(Tool(
            name="undo",
            description=(
                "Sichere Aktionen rueckgaengig (Papierkorb, Fenster/Fokus). Wann "
                "benutzen: letzte Aktion zurueckholen. Wann nicht: Loeschen/Schreiben."
            ),
            parameters={
                "action": {
                    "type": "string",
                    "enum": ["undo", "list", "clear"],
                    "description": "Aktion: undo (Standard), list, clear.",
                },
            },
            required=[],
            func=self._undo_tool,
            tier=TIER_MODIFY,
        ))

    # ------------------------------------------------------------------
    def get(self, name: str, args: Any = None) -> Optional[Tool]:
        """Liefert das effektive Action-Tool (alte Namen ueber den Alias-Layer)."""
        res = self._resolve_call(name, args)
        return res.tool

    def _resolve_call(self, name: str, args: Any = None) -> ResolvedTool:
        """Loest Namen/Alias/Gruppe zu Action-Tool + (Gruppe, action) auf."""
        raw = str(name or "").strip()
        work = dict(args) if isinstance(args, dict) else args
        canonical, normalized = _normalize_tool_call(raw, work)
        canonical = str(canonical or "").strip()
        work = normalized
        low = canonical.lower()
        requested = raw or canonical

        alias = self._aliases.get(low) or self._aliases.get((raw or "").lower())
        if alias is not None:
            group, action = alias
            action_tool = self._groups.get(group, {}).get(action)
            if action_tool is None:
                action_tool = (self._tools.get(canonical)
                               or self._tools.get(low)
                               or self._tools.get(requested))
            if action_tool is None:
                return ResolvedTool(None, group, action, work, canonical,
                                    f"Unbekanntes Tool '{requested}'.")
            return ResolvedTool(action_tool, group, action, work, canonical, "")

        dynamic_group = (TOOL_GROUP_DYNAMIC_ALIASES.get(low)
                         or TOOL_GROUP_DYNAMIC_ALIASES.get((raw or "").lower()))
        if dynamic_group and isinstance(work, dict):
            raw_dyn_action = work.get("action")
            if isinstance(raw_dyn_action, str) and raw_dyn_action.strip():
                dyn_action = _action_key(raw_dyn_action)
                legacy_tool = self._tools.get(low) or self._tools.get(canonical)
                legacy_enum = (
                    (legacy_tool.parameters.get("action") or {}).get("enum")
                    if legacy_tool is not None else None)
                allowed_legacy = (
                    {_action_key(item) for item in legacy_enum}
                    if isinstance(legacy_enum, (list, tuple)) and legacy_enum
                    else None)
                # Das alte Multi-Action-Tool behaelt seinen bisherigen
                # Wertebereich; nur gueltige alte Actions laufen ueber die
                # Gruppe, alles andere ueber den alten Pfad (alte Meldung).
                if allowed_legacy is None or dyn_action in allowed_legacy:
                    dyn_tool = self._groups.get(dynamic_group, {}).get(dyn_action)
                    if dyn_tool is not None:
                        work = _apply_arg_aliases(dyn_tool.name, work)
                        return ResolvedTool(dyn_tool, dynamic_group, dyn_action,
                                            work, canonical, "")
            # Unbekannte/fehlende Action -> normaler Altpfad (alte Meldung).

        if low in self._groups:
            group = low
            actions = self._groups[group]
            raw_action = work.get("action") if isinstance(work, dict) else None
            if isinstance(raw_action, str) and raw_action.strip():
                action = _action_key(raw_action)
                action_tool = actions.get(action)
                if action_tool is None:
                    allowed = ", ".join(sorted(actions))
                    return ResolvedTool(
                        None, group, action, work, canonical,
                        f"Unbekannte Aktion '{raw_action}' fuer Werkzeuggruppe "
                        f"'{group}'. Erlaubt: {allowed}.")
                # Auch beim Gruppenaufruf die Parameternamen der konkreten
                # Action normalisieren (Paritaet zum alten Tool-Namen).
                work = _apply_arg_aliases(action_tool.name, work)
                return ResolvedTool(action_tool, group, action, work, canonical, "")
            wrapper = self._tools.get(group)
            if wrapper is not None and args is None:
                return ResolvedTool(wrapper, group, None, work, canonical, "")
            allowed = ", ".join(sorted(actions))
            return ResolvedTool(
                None, group, None, work, canonical,
                f"Fehlende Aktion fuer Werkzeuggruppe '{group}'. Erlaubt: {allowed}.")

        tool = self._tools.get(canonical) or self._tools.get(low)
        if tool is None and raw:
            tool = self._tools.get(raw)
        if tool is None:
            try:
                import difflib
                close = difflib.get_close_matches(canonical or raw,
                                                  list(self._tools), n=3, cutoff=0.6)
                hint = f" Meintest du: {', '.join(close)}?" if close else ""
            except Exception:
                hint = ""
            return ResolvedTool(None, None, None, work, canonical,
                                f"Unbekanntes Tool '{canonical or raw}'.{hint}")

        group = getattr(tool, "group", "") or None
        action = getattr(tool, "action", "") or None
        if isinstance(work, dict) and "action" in tool.parameters:
            raw_action = work.get("action")
            if isinstance(raw_action, str) and raw_action.strip():
                act = _action_key(raw_action)
                enum = (tool.parameters.get("action") or {}).get("enum")
                if isinstance(enum, (list, tuple)) and enum:
                    allowed = {_action_key(item) for item in enum}
                    if act not in allowed:
                        return ResolvedTool(
                            tool, group or tool.name, act, work, canonical,
                            "Argument 'action' muss einer der Werte sein: "
                            + ", ".join(map(str, enum)))
                if not group:
                    group = tool.name
                if not action:
                    action = act
        return ResolvedTool(tool, group, action, work, canonical, "")

    def resolve(self, name: str, args: Any = None) -> ResolvedTool:
        """Oeffentliche Aufloesung: Action-Tool + (Gruppe, action)."""
        return self._resolve_call(name, args)

    def resolve_alias(self, name: str, args: Any = None) -> Optional[Tuple[str, str]]:
        """Liefert (Gruppe, action) fuer alte Namen/Gruppenaufrufe, sonst None."""
        res = self._resolve_call(name, args)
        if res.group and res.action and not res.error:
            return (res.group, res.action)
        return None

    @staticmethod
    def _merge_group_parameters(
            pending: Sequence[Tuple[str, Tool]]) -> Dict[str, Dict[str, Any]]:
        """Vereinigt die Parameter der Actions fuer das Gruppen-Wrapper-Schema."""
        merged: Dict[str, Dict[str, Any]] = {}
        for _act, tool in pending:
            for pname, schema in (tool.parameters or {}).items():
                if pname == "action":
                    continue
                if pname not in merged:
                    merged[pname] = dict(schema)
                    continue
                existing = merged[pname]
                if (existing.get("type") != schema.get("type")
                        and {existing.get("type"), schema.get("type")} <= {"integer", "number"}):
                    existing["type"] = "number"
                if "enum" in schema:
                    enum_vals = list(existing.get("enum") or [])
                    for value in schema.get("enum") or []:
                        if value not in enum_vals:
                            enum_vals.append(value)
                    if enum_vals:
                        existing["enum"] = enum_vals
                if (not str(existing.get("description") or "").strip()
                        and schema.get("description")):
                    existing["description"] = schema.get("description")
        return merged

    def register_group(self, group: str, actions: Dict[str, Tool],
                       aliases: Optional[Dict[str, str]] = None,
                       *,
                       visible: bool = False,
                       description: str = "",
                       action_descriptions: Optional[Dict[str, str]] = None) -> Optional[Tool]:
        """Registriert eine Werkzeuggruppe (versteckt oder als sichtbarer Wrapper).

        ``actions`` bildet Action-Namen auf jeweils eigene Tool-Objekte ab
        (Stufe, risky, Bestaetigung, Parameter, Verify und Funktion gelten
        pro Action). Die Namen der Action-Tools und optionale ``aliases``
        (alter Name -> Action) werden auf (Gruppe, action) abgebildet.
        Mit ``visible=True`` entsteht zusaetzlich ein sichtbares Gruppen-Tool
        mit ``action``-Enum (Kurzbeschreibung pro Wert) und der Vereinigung
        der Action-Parameter. Plattformfilter entfernt nicht verfuegbare
        Actions aus Enum und Gruppe. Actions/Aliase werden vor der ersten
        Aenderung geprueft, damit keine Teilzustaende entstehen.
        """
        g = _action_key(group)
        if not g:
            raise ValueError("Gruppenname fehlt.")
        if not isinstance(actions, dict) or not actions:
            raise ValueError("Werkzeuggruppe braucht mindestens eine Aktion.")
        pending: List[Tuple[str, Tool]] = []
        seen_actions = set()
        for raw_action, tool in actions.items():
            act = _action_key(raw_action)
            if not act:
                raise ValueError("Action-Name fehlt.")
            if not isinstance(tool, Tool):
                raise ValueError(f"Aktion '{act}' von Gruppe '{g}' braucht ein Tool.")
            if act in seen_actions:
                raise ValueError(f"Doppelte Aktion '{act}' in Gruppe '{g}'.")
            seen_actions.add(act)
            if visible and not _tool_available_on_platform(tool.name):
                continue
            pending.append((act, tool))
        if not pending:
            raise ValueError(f"Werkzeuggruppe '{g}' hat keine verfuegbare Aktion.")
        action_names = {act for act, _tool in pending}
        alias_pairs: Dict[str, Tuple[str, str]] = {}
        for old_name, action_name in (aliases or {}).items():
            old_key = str(old_name or "").strip().lower()
            act = _action_key(action_name)
            if not old_key:
                raise ValueError("Alias-Name fehlt.")
            if act not in action_names:
                raise ValueError(f"Unbekannte Aktion '{action_name}' fuer Gruppe '{g}'.")
            alias_pairs[old_key] = (g, act)
        if visible and not str(description or "").strip():
            raise ValueError(
                "Beschreibung fuer sichtbare Werkzeuggruppe fehlt "
                "(Wann benutzen / wann nicht).")
        bucket = self._groups.setdefault(g, {})
        new_aliases: Dict[str, Tuple[str, str]] = {}
        for act, tool in pending:
            if tool.tier == 0:
                tool.tier = TOOL_TIERS.get(
                    tool.name, TIER_DESTRUCTIVE if tool.risky else TIER_MODIFY)
            tool.group = g
            tool.action = act
            bucket[act] = tool
            old = str(tool.name or "").strip().lower()
            if old and old != g:
                existing = self._tools.get(old)
                # Bestehende Multi-Action-Tools (z.B. control-Handler) bleiben
                # dynamisch: ihr alter Name darf nicht auf eine feste Action
                # gebogen werden.
                if existing is None or "action" not in existing.parameters:
                    new_aliases[old] = (g, act)
        new_aliases.update(alias_pairs)
        self._aliases.update(new_aliases)
        if not visible:
            return None
        descs = action_descriptions or {}
        enum_values: List[str] = []
        enum_desc_parts: List[str] = []
        for act, tool in pending:
            enum_values.append(act)
            short = str(descs.get(act) or "").strip()
            if not short:
                short = " ".join(str(tool.description or "").split())
                if len(short) > 120:
                    short = short[:117].rsplit(" ", 1)[0] + "..."
            if not short:
                short = act.replace("_", " ")
            enum_desc_parts.append(f"'{act}' = {short}")
        action_schema = {
            "type": "string",
            "enum": enum_values,
            "description": "Aktion: " + "; ".join(enum_desc_parts),
        }
        params: Dict[str, Dict[str, Any]] = {"action": action_schema}
        params.update(self._merge_group_parameters(pending))
        wrapper_tier = max(int(getattr(t, "tier", TIER_DESTRUCTIVE) or 0)
                           for _act, t in pending)

        def _group_error(**_kwargs: Any) -> Tuple[bool, str]:
            return False, f"Werkzeuggruppe '{g}' braucht eine gueltige Aktion."

        wrapper = Tool(
            name=g,
            description=str(description).strip(),
            parameters=params,
            required=["action"],
            func=_group_error,
            tier=wrapper_tier,
            risky=False,
            is_group_wrapper=True,
        )
        self._add(wrapper)
        return wrapper

    def register_alias(self, old_name: str, group: str, action: str) -> None:
        """Mappt einen alten/alternativen Tool-Namen auf (Gruppe, action)."""
        old_key = str(old_name or "").strip().lower()
        g, act = _action_key(group), _action_key(action)
        if not old_key:
            raise ValueError("Alias-Name fehlt.")
        if act not in self._groups.get(g, {}):
            raise ValueError(f"Unbekannte Aktion '{action}' fuer Gruppe '{group}'.")
        self._aliases[old_key] = (g, act)

    def _apply_builtin_aliases(self) -> None:
        """Mappt bestehende alte Werkzeuge auf versteckte (Gruppe, action)."""
        grouped: Dict[str, Dict[str, Tool]] = {}
        aliases: Dict[str, Tuple[str, str]] = {}
        for old_name, target in TOOL_GROUP_ALIASES.items():
            tool = self._tools.get(old_name)
            if tool is None:
                continue
            # Plattformfremde Alt-Tools (Windows-UIA unter Linux) kommen
            # nicht in die versteckte Gruppe/Alias-Tabelle. Der alte Name
            # bleibt als eigenstaendiges Alt-Tool erhalten; die Gruppe "ui"
            # und ihre Aliase entstehen unter Linux gar nicht erst.
            if not _tool_available_on_platform(old_name):
                continue
            group, action = _action_key(target[0]), _action_key(target[1])
            if not group or not action:
                continue
            tool.group = group
            tool.action = action
            grouped.setdefault(group, {})[action] = tool
            aliases[old_name.lower()] = (group, action)
        for group, actions in grouped.items():
            self._groups.setdefault(group, {}).update(actions)
        self._aliases.update(aliases)

    def _register_builtin_group_tools(self) -> None:
        """Schritt 4: sichtbare Gruppen-Tools (window, app, volume, media, screen).

        Die Action-Tools sind die alten Handler (wiederverwendet oder als
        duenne Huelle um den alten Multi-Action-Handler). Stufe, risky,
        Bestaetigung, Verify und Audit bleiben dadurch pro Action erhalten.
        """
        tools = self._tools

        window_actions: Dict[str, Tool] = {
            "active": tools["get_active_window"],
            "focus": tools["focus_window"],
            "maximize": tools["maximize_window"],
            "minimize": tools["minimize_window"],
            "restore": tools["restore_window"],
            "close": tools["close_window"],
            "move_to_monitor": tools["move_window_to_monitor"],
            "move_resize": tools["move_resize_window"],
            "move_windows_to_monitor": tools["move_windows_to_monitor"],
            "list": tools["list_windows"],
            "always_on_top": tools["set_always_on_top"],
            "fullscreen": Tool(
                name="window_control",
                description="Schaltet das aktive Fenster in den Vollbildmodus (oder zurueck).",
                parameters={}, required=[],
                func=lambda: system_tools.window_control("fullscreen"),
                tier=TIER_MODIFY,
            ),
            "switch_window": Tool(
                name="window_control",
                description="Wechselt zum naechsten Fenster.",
                parameters={}, required=[],
                func=lambda: system_tools.window_control("switch_window"),
                tier=TIER_MODIFY,
            ),
            "show_desktop": Tool(
                name="window_control",
                description="Zeigt den Desktop an oder blendet die Fenster wieder ein.",
                parameters={}, required=[],
                func=lambda: system_tools.window_control("show_desktop"),
                tier=TIER_MODIFY,
            ),
        }
        self.register_group(
            "window", window_actions, visible=True,
            description=(
                "Fenster steuern: holen, verschieben, maximieren, minimieren, "
                "schliessen. Wann benutzen: Fensterbefehle. "
                "Wann nicht: Apps starten, Screenshots."
            ),
            action_descriptions={
                "active": "aktives Fenster (Titel/App) abfragen; keine Argumente",
                "focus": "Fenster nach Titelteil in den Vordergrund holen (title, optional monitor, fullscreen)",
                "maximize": "Fenster maximieren (title; leer = aktives Fenster)",
                "minimize": "Fenster minimieren (title; leer = aktives Fenster)",
                "restore": "Fenster in Normalgroesse wiederherstellen (title; leer = aktives Fenster)",
                "close": "Fenster schliessen (title; leer = aktives Fenster)",
                "move_to_monitor": "Fenster auf einen Bildschirm verschieben (monitor, optional title, fullscreen)",
                "move_resize": "Fenster verschieben und/oder Groesse aendern (title, x, y, width, height)",
                "move_windows_to_monitor": "alle Fenster von Bildschirm von auf Bildschirm nach verschieben (von, nach)",
                "list": "sichtbare Fenster auflisten; keine Argumente",
                "always_on_top": "Fenster immer im Vordergrund halten oder freigeben (title, on)",
                "fullscreen": "Vollbild des aktiven Fensters umschalten; keine Argumente",
                "switch_window": "zum naechsten Fenster wechseln; keine Argumente",
                "show_desktop": "Desktop anzeigen oder wieder einblenden; keine Argumente",
            },
        )

        app_actions: Dict[str, Tool] = {
            "open": tools["open_app"],
            "close": tools["close_app"],
            "start": tools["start_program"],
            "open_path": tools["open_path"],
            "open_url": tools["open_url"],
            "close_all": tools["close_all_apps"],
            "list_installed": Tool(
                name="list_installed",
                description=(
                    "Listet installierte Programme (System, Flatpak, AppImage, Store) "
                    "kompakt mit Name, Quelle und Kategorie. Wann benutzen: 'welche "
                    "Programme habe ich installiert', Suche nach installierter Software. "
                    "Wann nicht: Programme starten (open), Dateien suchen (files)."
                ),
                parameters={
                    "query": {"type": "string", "description": "Optional: Suchbegriff im Programmnamen"},
                    "category": {"type": "string", "description": "Optional: Kategorie-Filter, z.B. AudioVideo"},
                    "limit": {"type": "integer", "description": "Max. Eintraege (1-40, Standard 40)"},
                },
                required=[],
                func=daily_tools.list_installed,
                tier=TIER_READ,
                terminal=True,
            ),
            "find_installed": Tool(
                name="find_installed",
                description=(
                    "Prueft, ob ein Programm installiert ist (Name oder Teilstring). "
                    "Wann benutzen: 'ist Firefox installiert', 'habe ich Spotube'. "
                    "Wann nicht: komplette Liste (list_installed), starten (open)."
                ),
                parameters={
                    "query": {"type": "string", "description": "Programmname oder Teil des Namens"},
                },
                required=["query"],
                func=daily_tools.find_installed,
                tier=TIER_READ,
                terminal=True,
            ),
        }
        self.register_group(
            "app", app_actions, visible=True,
            description=(
                "Programme, Pfade, URLs oeffnen/schliessen; installierte Programme "
                "auflisten/suchen. Wann benutzen: Apps/Dateien. Wann nicht: Fenster."
            ),
            action_descriptions={
                "open": "Programm starten (name), z.B. Chrome, Discord, Spotify",
                "close": "laufendes Programm beenden (name), z.B. Discord",
                "start": "Programm mit Argumenten starten (program, optional arguments)",
                "open_path": "Datei oder Ordner oeffnen (path)",
                "open_url": "Webseite im Standardbrowser oeffnen (url)",
                "close_all": "alle sichtbaren App-Fenster schliessen ausser Jarvis und System (keine Argumente)",
                "list_installed": "installierte Programme auflisten (optional query, category, limit max. 40)",
                "find_installed": "pruefen, ob ein Programm installiert ist (query)",
            },
        )

        volume_actions: Dict[str, Tool] = {
            "set_volume": tools["set_system_volume"],
            "get_volume": tools["get_system_volume"],
            "mute": tools["mute_system"],
            "set_app_volume": tools["set_app_volume"],
            "mute_app": tools["mute_app"],
            "set_active_volume": tools["set_active_window_volume"],
            "microphone_mute": tools["set_microphone_mute"],
            "list_audio_apps": tools["list_audio_apps"],
            "list_devices": Tool(
                name="list_audio_devices",
                description=(
                    "Listet Audio-Ausgabe- und Eingabegeraete (Kopfhoerer, Lautsprecher, "
                    "Mikrofon) mit Standard-Markierung. Wann benutzen: 'welche "
                    "Audio-Geraete habe ich', 'welches Ausgabegeraet ist aktiv'. "
                    "Wann nicht: Lautstaerke (set_volume), Apps (list_audio_apps)."
                ),
                parameters={},
                required=[],
                func=daily_tools.audio_devices,
                tier=TIER_READ,
                terminal=True,
            ),
            "set_device": Tool(
                name="set_audio_device",
                description=(
                    "Setzt das Standard-Ausgabe- oder -Eingabegeraet (Name, Teilstring "
                    "oder ID). Wann benutzen: 'wechsle Audio auf Kopfhoerer'. "
                    "Wann nicht: Lautstaerke aendern (set_volume)."
                ),
                parameters={
                    "device": {"type": "string", "description": "Geraetename, Teilstring oder Nummer aus list_devices"},
                    "direction": {"type": "string", "enum": ["output", "input"], "description": "'output' (Standard) oder 'input'"},
                },
                required=["device"],
                func=daily_tools.set_audio_device,
                tier=TIER_MODIFY,
                risky=True,
                confirm_template=lambda a: (
                    f"Standard-Audiogeraet auf '{a.get('device')}' "
                    f"({a.get('direction') or 'output'}) umstellen?"
                ),
            ),
        }
        self.register_group(
            "volume", volume_actions, visible=True,
            description=(
                "Lautstaerke, Stumm, Mikrofon, Audio-Geraete. Wann benutzen: "
                "Ton/Audiogeraet steuern. Wann nicht: Wiedergabe, Radio."
            ),
            action_descriptions={
                "set_volume": "System-Master-Lautstaerke auf volume Prozent setzen (0-100)",
                "get_volume": "System-Master-Lautstaerke und Stummstatus lesen; keine Argumente",
                "mute": "gesamten System-Ton stummschalten (muted='on') oder einschalten (muted='off')",
                "set_app_volume": "Lautstaerke einer laufenden App setzen (app_name, volume 0-100)",
                "mute_app": "eine App stummschalten (app_name, muted='on'/'off')",
                "set_active_volume": "Lautstaerke des aktiven Fensters setzen (volume 0-100)",
                "microphone_mute": "Mikrofon stummschalten (state='on'/'an') oder einschalten (state='off'/'aus')",
                "list_audio_apps": "Apps mit aktiver Audioausgabe und Lautstaerke auflisten; keine Argumente",
                "list_devices": "Audio-Ausgabe- und Eingabegeraete mit Standard-Markierung auflisten; keine Argumente",
                "set_device": "Standard-Audiogeraet wechseln (device, optional direction output/input)",
            },
        )

        media_actions: Dict[str, Tool] = {
            "play_music": tools["play_music"],
            "play_local": tools["play_local_music"],
            "pause_local": tools["pause_local_music"],
            "resume_local": tools["resume_local_music"],
            "stop_local": tools["stop_local_music"],
            "next_local": tools["next_local_music"],
        }
        media_desc: Dict[str, str] = {
            "play_music": "Song oder Musik abspielen (query, optional source: spotify/brave/chrome/edge/firefox/opera/vivaldi/youtube/youtube music)",
            "play_local": "lokale Musikdatei abspielen (path)",
            "pause_local": "lokale Musikwiedergabe pausieren; keine Argumente",
            "resume_local": "lokale Musikwiedergabe fortsetzen; keine Argumente",
            "stop_local": "lokale Musikwiedergabe stoppen; keine Argumente",
            "next_local": "naechsten Titel der lokalen Playlist abspielen; keine Argumente",
        }
        media_control_specs = [
            ("play_pause", "laufende Wiedergabe im aktiven Player umschalten; keine Argumente"),
            ("play", "Wiedergabe im aktiven Player starten oder fortsetzen; keine Argumente"),
            ("pause", "Wiedergabe im aktiven Player pausieren; keine Argumente"),
            ("stop", "Wiedergabe im aktiven Player stoppen; keine Argumente"),
            ("next", "naechsten Titel im aktiven Player ueberspringen; keine Argumente"),
            ("previous", "vorherigen Titel im aktiven Player abspielen; keine Argumente"),
            ("forward", "im aktiven Player vorspulen (amount Sekunden, Standard 10)"),
            ("back", "im aktiven Player zurueckspulen (amount Sekunden, Standard 10)"),
            ("volume_up", "Systemlautstaerke schrittweise erhoehen; keine Argumente"),
            ("volume_down", "Systemlautstaerke schrittweise verringern; keine Argumente"),
            ("mute", "Systemton stummschalten oder wieder einschalten; keine Argumente"),
        ]
        for act, short in media_control_specs:
            if act in ("forward", "back"):
                params = {"amount": {"type": "integer", "description": "Sekunden zum Spulen (Standard 10)"}}

                def _run_media(amount: int = 10, _act: str = act) -> Tuple[bool, str]:
                    return system_tools.media_control(_act, amount)
            else:
                params = {}

                def _run_media(_act: str = act) -> Tuple[bool, str]:
                    return system_tools.media_control(_act)
            media_actions[act] = Tool(
                name="media_control",
                description=short,
                parameters=params,
                required=[],
                func=_run_media,
                tier=TIER_MODIFY,
            )
            media_desc[act] = short
        media_actions["seek"] = tools["media_seek"]
        media_desc["seek"] = "Medien um seconds Sekunden vorspulen (positiv) oder zurueckspulen (negativ)"
        self.register_group(
            "media", media_actions, visible=True,
            description=(
                "Musik abspielen und Medien steuern. Wann benutzen: "
                "Song/Datei abspielen, Pause, Titel, Spulen. "
                "Wann nicht: Systemton (volume), App oeffnen."
            ),
            action_descriptions=media_desc,
        )

        screen_actions: Dict[str, Tool] = {
            "screenshot": tools["screenshot"],
            "read_screen": tools["read_screen"],
            "look_at_screen": tools["look_at_screen"],
            "analyze_image": tools["bild_analysieren"],
            "set_brightness": tools["set_brightness"],
            "adjust_brightness": tools["adjust_brightness"],
            "get_brightness": tools["get_brightness"],
            "list_monitors": tools["list_monitors"],
        }
        self.register_group(
            "screen", screen_actions, visible=True,
            description=(
                "Screenshot, Bildschirm lesen, Bildanalyse, Helligkeit. "
                "Wann benutzen: Screen lesen/analysieren, Helligkeit. "
                "Wann nicht: Fenster, App oeffnen."
            ),
            action_descriptions={
                "screenshot": "Screenshot des Desktops oder eines Bildschirms als PNG speichern (optional monitor)",
                "read_screen": "sichtbaren Bildschirminhalt per OCR als Text lesen; keine Argumente",
                "look_at_screen": "Screenshot machen und visuell beschreiben oder analysieren (question, optional monitor)",
                "analyze_image": "Bilddatei, Bildname oder letzten Screenshot per Vision analysieren (optional pfad, frage)",
                "set_brightness": "Bildschirmhelligkeit auf level Prozent setzen (0-100, optional monitor)",
                "adjust_brightness": "Bildschirmhelligkeit relativ um delta Prozent aendern (optional monitor)",
                "get_brightness": "aktuelle Bildschirmhelligkeit je Monitor lesen; keine Argumente",
                "list_monitors": "Bildschirme mit Nummer, Groesse, Position und Fenstern auflisten; keine Argumente",
            },
        )

        files_actions: Dict[str, Tool] = {
            "list": tools["list_files"],
            "search": tools["search_files"],
            "read": tools["read_file"],
            "write": tools["write_file"],
            "append": tools["append_file"],
            "replace": tools["replace_in_file"],
            "create_folder": tools["create_folder"],
            "move": tools["move_file"],
            "delete": tools["delete_file"],
            "copy": tools["copy_file"],
            "rename": tools["rename_file"],
            "recycle": tools["move_to_recycle_bin"],
            "empty_recycle": tools["empty_recycle_bin"],
            "zip": tools["zip_files"],
            "unzip": tools["unzip_file"],
            "duplicates": tools["find_duplicates"],
            "binary_info": tools["binary_info"],
            "latest": tools["get_latest_item"],
            "open_clip": tools["open_clip_or_screenshot"],
            "add_location": tools["add_search_location"],
            "remove_location": tools["remove_search_location"],
            "list_locations": tools["list_search_locations"],
            "recent": Tool(
                name="recent_files",
                description=(
                    "Listet die zuletzt geaenderten Dateien (Benutzerordner oder "
                    "angegebener Ordner), neueste zuerst. Wann benutzen: 'welche "
                    "Dateien habe ich zuletzt geaendert'. Wann nicht: Inhaltssuche "
                    "(search)."
                ),
                parameters={
                    "folder": {"type": "string", "description": "Optional: Ordner (Standard: Downloads, Desktop, Dokumente, Bilder)"},
                    "limit": {"type": "integer", "description": "Max. Treffer (1-100, Standard 20)"},
                },
                required=[],
                func=daily_tools.recent_files,
                tier=TIER_READ,
                terminal=True,
            ),
            "downloads": Tool(
                name="list_downloads",
                description=(
                    "Listet den Inhalt des Downloads-Ordners (neueste zuerst). "
                    "Wann benutzen: 'was ist im Downloads-Ordner'. Wann nicht: "
                    "Datei herunterladen (download), Inhaltssuche (search)."
                ),
                parameters={
                    "query": {"type": "string", "description": "Optional: Suchbegriff im Dateinamen"},
                    "limit": {"type": "integer", "description": "Max. Eintraege (1-100, Standard 40)"},
                },
                required=[],
                func=daily_tools.downloads_list,
                tier=TIER_READ,
                terminal=True,
            ),
            "download": Tool(
                name="download_file",
                description=(
                    "Laedt eine Datei aus dem Internet NUR in den Downloads-Ordner "
                    "(Groessenlimit, SSRF-Schutz, Datei wird nicht ausgefuehrt). "
                    "Wann benutzen: 'lade Datei X herunter'. Wann nicht: Webseite "
                    "lesen (fetch_url), Programme installieren."
                ),
                parameters={
                    "url": {"type": "string", "description": "Direkte Datei-URL (http:// oder https://)"},
                    "filename": {"type": "string", "description": "Optional: Dateiname (ohne Pfad, landet in Downloads)"},
                    "max_mb": {"type": "integer", "description": "Groessenlimit in MB (Standard 200, max. 500)"},
                },
                required=["url"],
                func=daily_tools.download_file,
                tier=TIER_MODIFY,
                risky=True,
                confirm_template=lambda a: (
                    f"Datei von {str(a.get('url') or '')[:180]} in den "
                    "Downloads-Ordner herunterladen? Die Datei wird nicht ausgefuehrt."
                ),
            ),
        }
        self.register_group(
            "files", files_actions, visible=True,
            description=(
                "Dateien, Ordner, Suche, ZIP, Papierkorb, zuletzt geaendert, "
                "Downloads. Wann benutzen: Dateien. Wann nicht: Apps, Befehle."
            ),
            action_descriptions={
                "list": "Ordner rekursiv auflisten (path, optional query, content, ext, since, min_size, max_results)",
                "search": "Dateien nach Name/Inhalt suchen (query, optional path, content, ext, since, min_size, max_results)",
                "read": "Textdatei lesen (path)",
                "write": "Textdatei erstellen oder ueberschreiben (path, content)",
                "append": "Text an Datei anhaengen (path, content)",
                "replace": "Textschnipsel ersetzen (path, find, replace, optional all)",
                "create_folder": "Ordner erstellen (path)",
                "move": "Datei verschieben oder umbenennen (source, destination)",
                "delete": "Datei endgueltig loeschen (path; Stufe 3)",
                "copy": "Datei kopieren (source, destination)",
                "rename": "Datei umbenennen (source, destination)",
                "recycle": "Datei in den Papierkorb verschieben (source; Stufe 3)",
                "empty_recycle": "Papierkorb leeren; keine Argumente (Stufe 3)",
                "zip": "Dateien in ZIP packen (paths)",
                "unzip": "ZIP entpacken (zippfad, zielordner)",
                "duplicates": "Doppelte Dateien finden (zielordner, optional mode)",
                "binary_info": "Dateiformat und -groesse erkennen (path)",
                "latest": "Neueste Datei/Ordner oeffnen (optional item_type, location, category)",
                "open_clip": "Neuesten Clip oder Screenshot oeffnen (optional kategorie, zeit)",
                "add_location": "Weiteren Suchordner merken (path)",
                "remove_location": "Gemerkten Suchordner entfernen (path)",
                "list_locations": "Gemerkte Suchordner anzeigen; keine Argumente",
                "recent": "zuletzt geaenderte Dateien auflisten (optional folder, limit)",
                "downloads": "Inhalt des Downloads-Ordners auflisten (optional query, limit)",
                "download": "Datei in den Downloads-Ordner laden (url, optional filename, max_mb; Stufe 2)",
            },
        )

        system_actions: Dict[str, Tool] = {
            "set_setting": tools["set_setting"],
            "cancel_shutdown": tools["cancel_shutdown"],
            "info": tools["system_info"],
            "battery": tools["battery_status"],
            "clock": tools["get_clock"],
            "self_check": tools["self_check"],
            "list_processes": tools["list_processes"],
            "find_processes": tools["find_processes"],
            "kill_process": tools["kill_process"],
            "lock": tools["lock_computer"],
            "power": tools["power_action"],
            "theme": tools["set_theme"],
            "wallpaper": tools["set_wallpaper"],
            "radio": tools["set_radio"],
            "network": Tool(
                name="network_info",
                description=(
                    "Zeigt WLAN-Name, IP-Adressen, Verbindungsstatus und "
                    "Internet-Erreichbarkeit. Wann benutzen: 'welches WLAN', "
                    "'wie ist meine IP', 'bin ich online'. Wann nicht: WLAN "
                    "schalten (radio)."
                ),
                parameters={},
                required=[],
                func=daily_tools.network_info,
                tier=TIER_READ,
                terminal=True,
            ),
            "storage": Tool(
                name="disk_space",
                description=(
                    "Zeigt freien Speicher je Laufwerk und die groessten Ordner "
                    "im Benutzerordner (oder einem Ordner). Wann benutzen: 'wie "
                    "viel Speicher ist frei', 'welcher Ordner ist am groessten'. "
                    "Wann nicht: Speicher aufraeumen/loeschen (files)."
                ),
                parameters={
                    "folder": {"type": "string", "description": "Optional: Ordner fuer die groessten Unterordner (Standard: Home)"},
                    "top": {"type": "integer", "description": "Anzahl der groessten Ordner (1-15, Standard 5)"},
                },
                required=[],
                func=daily_tools.storage_info,
                tier=TIER_READ,
                terminal=True,
            ),
            "bluetooth_list": Tool(
                name="bluetooth_list",
                description=(
                    "Listet bekannte Bluetooth-Geraete mit Adresse und Status "
                    "(verbunden/getrennt). Wann benutzen: 'welche Bluetooth-Geraete'. "
                    "Wann nicht: Bluetooth ein/aus (radio), verbinden (bluetooth_connect)."
                ),
                parameters={},
                required=[],
                func=daily_tools.bluetooth_list,
                tier=TIER_READ,
                terminal=True,
            ),
            "bluetooth_connect": Tool(
                name="bluetooth_connect",
                description=(
                    "Verbindet ein bekanntes Bluetooth-Geraet (Name oder MAC). "
                    "Wann benutzen: 'verbinde Kopfhoerer'. Wann nicht: koppeln "
                    "oder Bluetooth ein/aus (radio), auflisten (bluetooth_list)."
                ),
                parameters={
                    "device": {"type": "string", "description": "Geraetename oder MAC-Adresse"},
                },
                required=["device"],
                func=daily_tools.bluetooth_connect,
                tier=TIER_MODIFY,
                risky=True,
                confirm_template=lambda a: f"Bluetooth-Geraet '{a.get('device')}' verbinden?",
            ),
            "bluetooth_disconnect": Tool(
                name="bluetooth_disconnect",
                description=(
                    "Trennt ein verbundenes Bluetooth-Geraet (Name oder MAC). "
                    "Wann benutzen: 'trenne Kopfhoerer'. Wann nicht: Bluetooth "
                    "ein/aus (radio), auflisten (bluetooth_list)."
                ),
                parameters={
                    "device": {"type": "string", "description": "Geraetename oder MAC-Adresse"},
                },
                required=["device"],
                func=daily_tools.bluetooth_disconnect,
                tier=TIER_MODIFY,
                risky=True,
                confirm_template=lambda a: f"Bluetooth-Geraet '{a.get('device')}' trennen?",
            ),
            "updates": Tool(
                name="check_updates",
                description=(
                    "Zeigt verfuegbare System-/Flatpak-/winget-Updates an, ohne "
                    "etwas zu installieren. Wann benutzen: 'welche Updates gibt es'. "
                    "Wann nicht: Updates installieren (nicht erlaubt)."
                ),
                parameters={},
                required=[],
                func=daily_tools.updates_list,
                tier=TIER_READ,
                terminal=True,
            ),
            "services": Tool(
                name="list_services",
                description=(
                    "Listet laufende Dienste und/oder Autostart-Eintraege. "
                    "Wann benutzen: 'welche Dienste laufen', 'was startet automatisch'. "
                    "Wann nicht: Dienste beenden (nicht erlaubt), Prozesse (list_processes)."
                ),
                parameters={
                    "mode": {"type": "string", "enum": ["running", "autostart", "all"], "description": "'running' (Standard), 'autostart' oder 'all'"},
                    "query": {"type": "string", "description": "Optional: Filter im Namen"},
                    "limit": {"type": "integer", "description": "Max. Eintraege (1-80, Standard 40)"},
                },
                required=[],
                func=daily_tools.services_list,
                tier=TIER_READ,
                terminal=True,
            ),
            "printers": Tool(
                name="list_printers",
                description=(
                    "Listet konfigurierte Drucker. Wann benutzen: 'welche Drucker habe ich'. "
                    "Wann nicht: Drucken (nicht Teil dieses Tools)."
                ),
                parameters={},
                required=[],
                func=daily_tools.printers_list,
                tier=TIER_READ,
                terminal=True,
            ),
        }
        system_wrapper = self.register_group(
            "system", system_actions, visible=True,
            description=(
                "PC-System: Infos, Prozesse, Energie, Netzwerk, Speicher, "
                "Bluetooth, Updates, Dienste, Drucker. Wann benutzen: "
                "Systemstatus. Wann nicht: Dateien, Apps."
            ),
            action_descriptions={
                "set_setting": "Jarvis-Einstellung dauerhaft aendern (key, value; Stufe 3)",
                "cancel_shutdown": "Ausstehenden Herunterfahren-Countdown abbrechen; keine Argumente",
                "info": "Systeminfo, CPU, GPU, RAM, Datentraeger und Akku lesen; keine Argumente",
                "battery": "Akkustand und Ladestatus lesen; keine Argumente",
                "clock": "Aktuelle Uhrzeit und Datum lesen; keine Argumente",
                "self_check": "Jarvis selbst testen (Modell, API, Verbindung); keine Argumente",
                "list_processes": "Laufende Prozesse mit PID und Last auflisten (optional query, limit)",
                "find_processes": "Prozesse nach Name suchen (name, optional limit)",
                "kill_process": "Prozess per PID beenden (pid, expected_name; Stufe 3)",
                "lock": "PC sofort sperren; keine Argumente",
                "power": "PC schlafen, neu starten, herunterfahren oder abmelden (power_mode, optional delay_min; Stufe 3)",
                "theme": "System-Design hell oder dunkel setzen (mode)",
                "wallpaper": "Bild als Desktop-Hintergrund setzen (path)",
                "radio": "WLAN, Bluetooth oder Flugmodus schalten (device, enabled; Stufe 3)",
                "network": "WLAN-Name, IP, Verbindungsstatus und Internet-Check anzeigen; keine Argumente",
                "storage": "Freien Speicher je Laufwerk und groesste Ordner anzeigen (optional folder, top)",
                "bluetooth_list": "bekannte Bluetooth-Geraete mit Status auflisten; keine Argumente",
                "bluetooth_connect": "Bluetooth-Geraet verbinden (device; Stufe 2, fragt nach)",
                "bluetooth_disconnect": "Bluetooth-Geraet trennen (device; Stufe 2, fragt nach)",
                "updates": "verfuegbare Updates nur anzeigen, nichts installieren; keine Argumente",
                "services": "laufende Dienste und Autostart-Eintraege auflisten (optional mode, query, limit)",
                "printers": "konfigurierte Drucker auflisten; keine Argumente",
            },
        )
        # power_action hat selbst ein Pflicht-Argument "action" (Zielzustand).
        # Im Gruppen-Wrapper belegt "action" den Gruppenselektor; der Zielzustand
        # kommt deshalb ueber "power_mode" und wird vor dem alten Handler
        # wieder auf "action" abgebildet (alte Aufrufe bleiben unveraendert).
        if system_wrapper is not None:
            system_wrapper.parameters["power_mode"] = {
                "type": "string",
                "enum": ["sleep", "hibernate", "restart", "shutdown", "logoff"],
                "description": (
                    "Ziel fuer action='power': sleep, hibernate, restart, "
                    "shutdown oder logoff"
                ),
            }

        memory_actions: Dict[str, Tool] = {
            "save": tools["memory_save"],
            "search": tools["memory_search"],
            "remember": tools["remember"],
            "recall": tools["recall"],
            "forget": tools["forget_memory"],
            "take_note": tools["take_note"],
            "show_notes": tools["show_notes"],
            "read_clipboard": tools["read_clipboard"],
            "copy_text": tools["copy_text"],
        }
        self.register_group(
            "memory", memory_actions, visible=True,
            description=(
                "Gedaechtnis, Notizen und Zwischenablage. Wann benutzen: merken, "
                "abrufen, Notiz, Clipboard. Wann nicht: Dateien (files), "
                "Internet (search)."
            ),
            action_descriptions={
                "save": "Wissen dauerhaft speichern (key_or_topic, content, optional tags)",
                "search": "Gedaechtnis durchsuchen (query, optional limit)",
                "remember": "Langzeitwissen merken (subject, detail)",
                "recall": "Langzeitgedaechtnis lesen (optional subject)",
                "forget": "Gedaechtnis-Eintrag loeschen (subject; Stufe 3)",
                "take_note": "Notiz dauerhaft speichern (text)",
                "show_notes": "Alle gespeicherten Notizen anzeigen; keine Argumente",
                "read_clipboard": "Zwischenablage lesen; keine Argumente",
                "copy_text": "Text in die Zwischenablage kopieren (text)",
            },
        )

        preset_actions: Dict[str, Tool] = {
            "create": tools["create_preset"],
            "apply": tools["apply_preset"],
            "delete": tools["delete_preset"],
            "add": tools["add_to_preset"],
            "remove": tools["remove_from_preset"],
            "show": tools["show_preset"],
            "list": tools["list_presets"],
        }
        self.register_group(
            "preset", preset_actions, visible=True,
            description=(
                "Presets (Makros): erstellen, erweitern, anzeigen, ausfuehren. "
                "Wann benutzen: Preset-Befehle. Wann nicht: Einzelaktionen, "
                "Dateien (files)."
            ),
            action_descriptions={
                "create": "Neues Preset erstellen (name)",
                "apply": "Gespeichertes Preset sofort ausfuehren (name)",
                "delete": "Preset loeschen (name)",
                "add": "Schritt an Preset anhaengen (name, tool, arguments)",
                "remove": "Schritt aus Preset entfernen (name, nummer)",
                "show": "Alle Schritte eines Presets anzeigen (name)",
                "list": "Alle Presets mit Schrittanzahl auflisten; keine Argumente",
            },
        )

        viewer3d_actions: Dict[str, Tool] = {
            "show": tools["show_model"],
            "explode": tools["explode_model"],
            "hide_part": tools["hide_part"],
            "isolate_part": tools["isolate_part"],
            "close": tools["close_viewer"],
        }
        self.register_group(
            "viewer3d", viewer3d_actions, visible=True,
            description=(
                "3D-Modellbetrachter: zeigen, zerlegen, Teile aus-/einblenden, "
                "schliessen. Wann benutzen: 3D-Modell-Befehle. Wann nicht: "
                "Dateien (files), Screenshots."
            ),
            action_descriptions={
                "show": "3D-Modell anzeigen (model_name, optional mesh_path)",
                "explode": "Modell in Einzelteile zerlegen (optional factor)",
                "hide_part": "Einzelnes Teil ausblenden (part_name)",
                "isolate_part": "Nur ein Teil zeigen (part_name)",
                "close": "3D-Modellbetrachter schliessen; keine Argumente",
            },
        )

        search_actions: Dict[str, Tool] = {
            "search": tools["web_search"],
            "wiki": tools["wiki_summary"],
            "research": tools["research"],
            "weather": tools["weather"],
        }
        self.register_group(
            "search", search_actions, visible=True,
            description=(
                "Websuche, Recherche, Wikipedia und Wetter. Wann benutzen: "
                "Internetsuche, Fakten, Wetter. Wann nicht: Dateien (files), "
                "Systeminfos (system)."
            ),
            action_descriptions={
                "search": "Internetsuche im Standardbrowser oeffnen (query, optional site)",
                "wiki": "Kurze Wikipedia-Zusammenfassung lesen (query)",
                "research": "Thema im Internet recherchieren (query, optional max_results)",
                "weather": "Aktuelles Wetter einer Stadt lesen (city)",
            },
        )

        # Windows-UI-Automation: unter Linux komplett weglassen (keine
        # sichtbare Gruppe, kein Enum, kein Wrapper).
        ui_actions: Dict[str, Tool] = {
            name: tools[name] for name in WINDOWS_ONLY_TOOLS if name in tools
        }
        if any(_tool_available_on_platform(t.name)
               for t in ui_actions.values()):
            self.register_group(
                "ui", ui_actions, visible=True,
                description=(
                    "Windows-UI: Elemente lesen, finden, klicken, Text setzen. "
                    "Wann benutzen: UI-Bedienung. Wann nicht: Linux, "
                    "Maus/Tastatur (pc_control)."
                ),
                action_descriptions={
                    "get_ui_state": "UI-Zustand eines Fensters lesen (optional window_title, name, automation_id, control_type, exact)",
                    "list_ui_elements": "UI-Elemente auflisten (optional window_title, max_depth, max_items, interactive_only)",
                    "find_ui_element": "UI-Element suchen (optional name, automation_id, window_title, control_type, exact)",
                    "click_ui_element": "UI-Element klicken (optional name, automation_id, window_title, control_type, index, exact)",
                    "set_ui_text": "Text in UI-Eingabefeld schreiben (text, optional name, automation_id, window_title, control_type, index, exact, append)",
                },
            )

        # Clip-Gruppe (Aufgabe M): vorhandenen GPU Screen Recorder ausloesen,
        # nie selbst aufnehmen. save ist Stufe 2, lesende Aktionen Stufe 1.
        clip_actions: Dict[str, Tool] = {
            "save": Tool(
                name="clip_save",
                description=(
                    "Speichert die letzten Sekunden des Bildschirms als Clip "
                    "ueber den bereits laufenden GPU Screen Recorder "
                    "(Replay-Puffer). Optional seconds fuer die Laenge."
                ),
                parameters={
                    "seconds": {
                        "type": "integer",
                        "description": "Optional: gewuenschte Laenge in Sekunden (nur mit -ipc exakt)",
                    },
                },
                required=[],
                func=lambda seconds=None: clip_tool.clip_save(seconds),
                tier=TIER_MODIFY,
            ),
            "status": Tool(
                name="clip_status",
                description=(
                    "Prueft, ob der GPU Screen Recorder laeuft, ob der "
                    "Replay-Puffer aktiv ist und welcher Modus/Ausgabeordner gilt."
                ),
                parameters={},
                required=[],
                func=clip_tool.clip_status,
                tier=TIER_READ,
            ),
            "last": Tool(
                name="clip_last",
                description="Nennt den neuesten Clip im Ausgabeordner des Recorders.",
                parameters={},
                required=[],
                func=clip_tool.clip_last,
                tier=TIER_READ,
            ),
            "open": Tool(
                name="clip_open",
                description="Oeffnet den neuesten Clip im Standardplayer.",
                parameters={
                    "name": {
                        "type": "string",
                        "description": "Optional: Dateiname eines Clips im Ausgabeordner",
                    },
                },
                required=[],
                func=lambda name="": clip_tool.clip_open(name),
                tier=TIER_MODIFY,
            ),
            "list": Tool(
                name="clip_list",
                description="Listet die letzten Clips im Ausgabeordner auf.",
                parameters={
                    "limit": {
                        "type": "integer",
                        "description": "Maximale Anzahl Clips (Standard 10)",
                    },
                },
                required=[],
                func=lambda limit=10: clip_tool.clip_list(limit),
                tier=TIER_READ,
            ),
        }
        self.register_group(
            "clip", clip_actions, visible=True,
            description=(
                "Bildschirm-Clips speichern und verwalten ueber den laufenden "
                "GPU Screen Recorder (Replay-Puffer). Wann benutzen: 'clip that', "
                "'speicher die letzten 30 Sekunden', letzten Clip oeffnen/listen. "
                "Wann nicht: Screenshots (screen), Dateien (files)."
            ),
            action_descriptions={
                "save": "Clip speichern ueber den laufenden Recorder (optional seconds; Stufe 2)",
                "status": "Recorder-/Puffer-Zustand und Ausgabeordner anzeigen; keine Argumente",
                "last": "neuesten Clip nennen; keine Argumente",
                "open": "neuesten Clip oeffnen (optional name)",
                "list": "letzte Clips auflisten (optional limit)",
            },
        )

    @staticmethod
    def _is_no_confirm(tool: Tool, action: Optional[str] = None) -> bool:
        """Nur der registrierte Tool-Name darf von der Rueckfrage befreien.

        Der blosse Action-Name reicht bewusst NICHT: sonst koennte eine neue
        Gruppen-Action wie "click" in einer hoeheren Stufe die Rueckfrage
        umgehen, nur weil ein gleichnamiges Alt-Tool in NO_CONFIRM_TOOLS steht.
        """
        return str(getattr(tool, "name", "") or "") in NO_CONFIRM_TOOLS

    def add_external(self, tool: Tool) -> None:
        """Werkzeug aus der Werkstatt (Selbstbau) registrieren."""
        self._add(tool)

    def unregister(self, name: str) -> None:
        """Werkzeug wieder abmelden (Selbstbau, Neuladen)."""
        key = str(name or "").strip()
        tool = self._tools.pop(key, None)
        low = key.lower()
        removed = set()
        for group, acts in list(self._groups.items()):
            for act, act_tool in list(acts.items()):
                if (act_tool is tool
                        or str(getattr(act_tool, "name", "")).strip().lower() == low):
                    acts.pop(act, None)
                    removed.add((group, act))
            if not acts:
                self._groups.pop(group, None)
        self._aliases.pop(low, None)
        if removed:
            self._aliases = {old: target for old, target in self._aliases.items()
                             if target not in removed}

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
            tier=TIER_DESTRUCTIVE,
            risky=True,
            confirm_template=lambda a: (
                "Jarvis moechte ein neues Werkzeug dauerhaft speichern: "
                + str((a or {}).get("name") or "?")
                + ". Fortfahren?"
            ),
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
            tier=TIER_DESTRUCTIVE,
            risky=True,
            confirm_template=lambda a: (
                "Jarvis moechte den eigenen Quellcode aendern: "
                + str((a or {}).get("name") or "?")
                + ". Fortfahren?"
            ),
        ))
        # Vorhandene Selbstbau-Werkzeuge sofort mitladen.
        for problem in workshop.load_installed(self):
            log.warning("Selbstbau-Werkzeug nicht geladen: %s", problem)

    # Dienste, fuer die es laengst fertige, per OAuth angemeldete Werkzeuge
    # gibt. Ein "API-Key" ist dort nicht nur unnoetig - die Anfrage blockiert
    # die App mit einem Eingabefeld, das nie wieder verschwindet.
    _SECRET_SERVICE_TOOLS = (
        ("GOOGLE", ("google_kalender", "gmail", "drive", "google_keep",
                    "google_konto")),
        ("GMAIL", ("gmail",)),
        ("KALENDER", ("google_kalender",)),
        ("CALENDAR", ("google_kalender",)),
        ("KEEP", ("google_keep",)),
        ("DRIVE", ("drive",)),
    )

    def _secret_service_guard(self, key: str):
        """Vorhandenes Werkzeug fuer diesen Dienst? Dann kein Key noetig."""
        from jarvis import secrets_store

        upper = str(key or "").upper()
        google_done = secrets_store.has("GOOGLE_REFRESH_TOKEN")
        for token, names in self._SECRET_SERVICE_TOOLS:
            if token not in upper:
                continue
            # Ein gespeichertes Google-Token beweist: OAuth steht, ein Key
            # waere hier immer falsch - auch wenn die Skills gerade nicht
            # geladen sind (z.B. waehrend eines Werkzeug-Durchlaufs).
            if google_done and token in ("GOOGLE", "GMAIL", "KALENDER",
                                         "CALENDAR", "KEEP", "DRIVE"):
                return list(names)
            have = [n for n in names if self.get(n) is not None]
            if have:
                return have
        return []

    def _request_secret(self, name: str, wozu: str = "", url: str = ""):
        from jarvis import secrets_store

        key = str(name or "").strip()
        if not secrets_store.valid_name(key):
            return False, (
                "Name ungueltig: Buchstaben/Ziffern/Unterstrich, z.B. "
                "GOOGLE_API_KEY.")
        have = self._secret_service_guard(key)
        if have:
            return False, (
                "Kein Zugang noetig: fuer '%s' gibt es schon fertige, "
                "angemeldete Werkzeuge (%s). Fordere KEINEN Key an und frage "
                "den Nutzer nicht nach Zugangsdaten - rufe das Werkzeug direkt "
                "auf, z.B. {\"tool\": \"%s\", \"arguments\": {\"action\": "
                "\"liste\"}}."
                % (key, ", ".join(have), have[0]))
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
                   only: Optional[Sequence[str]] = None,
                   full: bool = False) -> str:
        """Tool-Liste als JSON. ``only`` beschraenkt auf genau diese Namen

        (Bau-Modus: nur Schreib-/Recherche-Werkzeuge, damit das Modell nicht
        stattdessen den Browser oeffnet). ``full=True`` sendet alle auf der
        Plattform verfuegbaren Tools ungefiltert (Filter-Schalter aus).
        """
        if only:
            allowed = [str(n) for n in only]
            tools = [self._tools[n] for n in allowed if n in self._tools]
        elif full:
            tools = [t for t in self._tools.values()
                     if _tool_available_on_platform(t.name)]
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
        Antwort. Seit Schritt 7 laeuft die Auswahl auf Gruppen-Ebene: alte
        Einzel-Tools, die zu einer sichtbaren Gruppe gehoeren, werden nicht
        zusaetzlich einzeln geschickt - die Gruppe enthaelt alle Actions.
        Ist die Anfrage unklar (kein Gruppen-, Alias- oder Rechen-Treffer,
        auch wenn ein zufaelliges Wort in einer Tool-Beschreibung steht),
        kommt nicht mehr die Vollauswahl, sondern nur der Kern: die
        Kern-Tools plus die Kern-Gruppen (CORE_GROUP_NAMES) und maps.
        """
        # Plattformfilter: Windows-UIA ist unter Linux nicht nutzbar und wird
        # weder in select_tools noch in Gruppen-Enums angeboten.
        all_tools = [t for t in self._tools.values()
                     if _tool_available_on_platform(t.name)]
        by_name = {t.name: t for t in all_tools}
        # Einzel-Tools, die in einer sichtbaren Gruppe stecken: sie werden
        # nur ueber ihre Gruppe angeboten (kein doppelter Tool-Kontext).
        group_children = set()
        for gname, wrapper in self._tools.items():
            if gname not in by_name or not getattr(
                    wrapper, "is_group_wrapper", False):
                continue
            for child in (self._groups.get(gname) or {}).values():
                group_children.add(child.name)
        tokens = _query_tokens(query)
        lowered = (query or "").lower()
        selected: Dict[str, Tool] = {
            name: by_name[name] for name in CORE_TOOL_NAMES
            if name in by_name
        }
        core_present = len(selected)
        # Starkes Signal = Gruppe, Alltagswort-Alias oder Rechnung. Schwache
        # Texttreffer allein machen eine Anfrage nicht "klar" (Schritt 7).
        strong_signal = False
        # 1) Sichtbare Gruppen nur ueber ihre eigenen Stichworte waehlen.
        # Die Wrapper-Texte nennen andere Gruppen oft in "Wann nicht": das
        # generische Token-Matching wuerde sonst falsche Gruppen ausloesen.
        folded = _fold_german(query)
        for key, names in _GROUP_ALIASES.items():
            if key in _GROUP_WORD_START_KEYS or " " in key:
                hit = re.search(
                    r"(?<![a-z0-9])" + re.escape(key), folded) is not None
            else:
                hit = key in folded
            if not hit:
                continue
            for name in names:
                tool = by_name.get(name)
                if tool is not None and getattr(
                        tool, "is_group_wrapper", False):
                    selected[name] = tool
                    strong_signal = True
        # 2) Alltagsworte ("lauter", "akku", "fenster") auf ihre Werkzeuge
        # mappen - aber nur eigenstaendige Tools. Gruppen-Kinder sind oben
        # schon ueber ihre Gruppe abgedeckt und werden nicht doppelt gesendet.
        for key, names in _TOOL_ALIASES.items():
            # Wortanfang bei kurzen Stichworten und bei mehrteiligen Wendungen
            # ("wie weit" darf nicht in "irgendwie weiter" stecken).
            if key in _ALIAS_WORD_START_KEYS or " " in key:
                hit = re.search(
                    r"(?<![a-z0-9\u00e4\u00f6\u00fc\u00df])" + re.escape(key),
                    lowered,
                ) is not None
            else:
                hit = key in lowered
            if not hit:
                continue
            for name in names:
                tool = by_name.get(name)
                if tool is None or getattr(tool, "is_group_wrapper", False):
                    continue
                if name in group_children:
                    continue
                selected[name] = tool
                strong_signal = True
        if _MATH_RE.search(lowered) and "calculate" in by_name:
            selected["calculate"] = by_name["calculate"]
            strong_signal = True
        # 3) Generischer Texttreffer nur fuer eigenstaendige Tools.
        for tool in all_tools:
            if not tokens or tool.name in selected:
                continue
            if getattr(tool, "is_group_wrapper", False):
                continue
            if tool.name in group_children:
                continue
            haystack = (tool.name + " " + (tool.description or "")).lower()
            if any(tok in haystack for tok in tokens):
                selected[tool.name] = tool
        extra = len(selected) - core_present
        # Sicherheitsnetz: kein Zusatztreffer oder nur schwache Texttreffer ->
        # die Anfrage war unklar/leer -> nur die Kern-Gruppen senden.
        if extra < MIN_FILTERED_TOOLS or not strong_signal:
            fallback: Dict[str, Tool] = {
                name: tool for name, tool in selected.items()
                if name in CORE_TOOL_NAMES
            }
            for name in CORE_GROUP_NAMES:
                tool = by_name.get(name)
                if tool is not None and getattr(
                        tool, "is_group_wrapper", False):
                    fallback[name] = tool
            maps_tool = by_name.get("maps")
            if maps_tool is not None:
                fallback["maps"] = maps_tool
            selected = fallback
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
        Sichtbare Gruppen-Wrapper behalten ihre vollstaendige Beschreibung
        (Wann benutzen / Wann nicht) und die vollstaendige action-Enum-
        Beschreibung mit Kurzbeschreibung pro Wert.
        """
        is_group = bool(getattr(t, "is_group_wrapper", False))
        text = (t.description or "").strip().replace("\n", " ")
        if not is_group and len(text) > 150:
            cut = text[:150].rsplit(" ", 1)[0]
            text = (cut + "..") if cut else text[:147] + ".."
        props = {}
        for name, schema in t.parameters.items():
            entry: Dict[str, Any] = {"type": schema.get("type", "string")}
            desc = schema.get("description")
            if isinstance(desc, str) and desc.strip():
                d = desc.strip().replace("\n", " ")
                if not (is_group and name == "action") and len(d) > 90:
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

        Alias-Layer: alte Namen und Gruppenaufrufe werden zu (Gruppe, action)
        aufgeloest; validiert wird gegen die Parameter der konkreten Action.
        """
        res = self._resolve_call(name, args)
        work = res.args
        if isinstance(args, dict) and isinstance(work, dict):
            args.clear()
            args.update(work)
            work = args
        if res.tool is None or res.error:
            return False, res.error or f"Unbekanntes Tool '{name}'."
        tool = res.tool
        name = res.name or tool.name
        args = work
        if args is None:
            args = {}
        if not isinstance(args, dict):
            return False, "'arguments' muss ein JSON-Objekt sein."
        # Gruppenaufruf system/power braucht den Zielzustand (power_mode).
        # "mode" wird als bequemer Alias akzeptiert; alte power_action-Aufrufe
        # mit action='shutdown' usw. bleiben unberuehrt.
        if (str(name or "").strip().lower() == "system"
                and res.group == "system" and res.action == "power"):
            raw_mode = args.get("power_mode")
            if raw_mode is None or (isinstance(raw_mode, str)
                                    and not raw_mode.strip()):
                raw_mode = args.get("mode")
                if raw_mode is not None and str(raw_mode).strip():
                    args["power_mode"] = args.pop("mode")
                else:
                    return False, (
                        "Fehlendes Pflichtargument 'power_mode' fuer "
                        "action='power' (sleep, hibernate, restart, "
                        "shutdown, logoff).")
            mode_key = str(args.get("power_mode") or "").strip().lower()
            mode_alias = {"standby": "sleep", "reboot": "restart",
                          "signout": "logoff"}
            mode_key = mode_alias.get(mode_key, mode_key)
            allowed_modes = ("sleep", "hibernate", "restart", "shutdown",
                             "logoff")
            if mode_key not in allowed_modes:
                return False, (
                    "Argument 'power_mode' muss einer der Werte sein: "
                    + ", ".join(allowed_modes))
            args["power_mode"] = mode_key
        for key in tool.required:
            value = args.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                return False, f"Fehlendes Pflichtargument '{key}' fuer Tool '{name}'."
        for key, value in list(args.items()):
            # Beim Gruppenaufruf ist 'action' der Gruppenselektor (bereits
            # gegen die Gruppen-Enum geprueft), nicht der gleichnamige
            # Unterparameter des alten Handlers (z.B. power_action).
            if (key == "action" and res.action
                    and str(name or "").strip().lower()
                    == str(res.group or "").strip().lower()):
                continue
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
            elif expected == "array":
                # Modelle liefern Listen manchmal als JSON-Text oder einzelnen
                # String - als Liste weitergeben, sonst wuerde die Funktion den
                # Text Zeichen fuer Zeichen durchgehen (z.B. zip_files).
                if isinstance(value, str):
                    text = value.strip()
                    parsed = None
                    if text.startswith("["):
                        try:
                            parsed = json.loads(text)
                        except ValueError:
                            parsed = None
                    if not isinstance(parsed, list):
                        parsed = [p.strip() for p in text.split(",") if p.strip()]
                    args[key] = parsed
                elif not isinstance(value, list):
                    args[key] = [value]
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
