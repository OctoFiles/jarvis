"""Testet den Tool-Fast-Path: Plauderei laeuft ohne Werkzeug-Liste, Aktionen nie.

Wichtig ist die Richtung "Aktion darf NIE ohne Tools laufen" - dort waere ein
Fehler ein kaputter Befehl. Umgekehrt kostet ein zu grosszuegiger Treffer nur
Tempo, deshalb pruefen wir beide Listen.
"""
import os
import sys

sys.path.insert(0, ".")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from jarvis.ai.system_prompt import build_system_prompt  # noqa: E402
from jarvis.config.settings import Settings  # noqa: E402
from jarvis.tools.registry import ToolRegistry  # noqa: E402

CHAT = [
    "Wie geht es dir?",
    "Erzaehl mir einen Witz.",
    "Was ist die Hauptstadt von Frankreich?",
    "Danke, das war super.",
    "Wer bist du?",
    "Guten Morgen!",
    "Ich bin muede heute.",
    "Wie war dein Tag?",
    "Schoen, dass du da bist.",
    "Was meinst du dazu?",
    "Erklaer mir Quantenphysik in einem Satz.",
    "Gute Nacht, Jarvis.",
    "Hast du Hobbys?",
    "Wie alt bist du?",
    "Alles klar bei dir?",
]

# Erwartetes Werkzeug je Anfrage: es MUSS in der gefilterten Liste stehen,
# sonst waere die Aktion fuer das Modell unmoeglich.
ERWARTET = {
    "Oeffne Chrome": "open_app",
    "Wie viel Uhr ist es?": "get_clock",
    "Mach mal lauter": "set_system_volume",
    "Spiel Bohemian Rhapsody": "play_music",
    "Was steht im Zwischenablage?": "read_clipboard",
    "Erinnere mich morgen an den Termin": "memory_save",
    "Suche nach Python Tutorials": "research",
    "Schliesse Discord": "close_app",
    "Was ist 17*4?": "calculate",
    "Mach einen Screenshot": "screenshot",
    "Wie ist das Wetter in Berlin?": "weather",
    "Merke dir: ich heisse Tim": "memory_save",
    "Zeig mir die letzte Datei": "get_latest_item",
    "Erzaehl mir die Nachrichten": "research",
    "Lies den Bildschirm vor": "read_screen",
    "Stell das Licht dunkler": "adjust_brightness",
    "Wie spaet ist es?": "get_clock",
    "Starte Spotify": "open_app",
    "Oeffne den Taschenrechner": "open_app",
    "Schreib eine Notiz": "take_note",
    "Was ist meine Akkulaufzeit?": "battery_status",
    "Starte den Fokus-Modus": "set_focus_mode",
    "Zeig mir die Prozesse": "list_processes",
    "Welche PID hat Chrome?": "find_processes",
    "Klicke auf Speichern": "click_ui_element",
    "Sperr den PC": "lock_computer",
    "Wie viel Prozent hat der Akku?": "battery_status",
    "Mach das Fenster gross": "maximize_window",
    "Schick eine Nachricht an Tim": "research",
    "Stopp die Musik": "media_control",
}

AKTIONEN = [
    "Oeffne Chrome",
    "Wie viel Uhr ist es?",
    "Mach mal lauter",
    "Spiel Bohemian Rhapsody",
    "Was steht im Zwischenablage?",
    "Erinnere mich morgen an den Termin",
    "Suche nach Python Tutorials",
    "Schliesse Discord",
    "Was ist 17*4?",
    "Mach einen Screenshot",
    "Wie ist das Wetter in Berlin?",
    "Merke dir: ich heisse Tim",
    "Zeig mir die letzte Datei",
    "Erzaehl mir die Nachrichten",
    "Lies den Bildschirm vor",
    "Stell das Licht dunkler",
    "Wie spaet ist es?",
    "Starte Spotify",
    "Oeffne den Taschenrechner",
    "Schreib eine Notiz",
    "Was ist meine Akkulaufzeit?",
    "Starte den Fokus-Modus",
    "Zeig mir die Prozesse",
    "Sperr den PC",
    "Wie viel Prozent hat der Akku?",
    "Mach das Fenster gross",
    "Schick eine Nachricht an Tim",
    "Stopp die Musik",
]

registry = ToolRegistry(Settings.load())

# Sicherheitskritisch: keine Aktion darf ohne Werkzeuge laufen.
for frage in AKTIONEN:
    assert registry.needs_tools(frage), f"Aktion ohne Tools: {frage!r}"

# ... und das passende Werkzeug muss in der gefilterten Liste stehen.
for frage, erwartet in ERWARTET.items():
    namen = {t.name for t in registry.select_tools(frage)}
    assert erwartet in namen, f"{erwartet!r} fehlt fuer {frage!r}: {sorted(namen)}"

# Die Filterung darf nicht in die Vollauswahl zurueckfallen (95 Tools).
for frage in ERWARTET:
    anzahl = len(registry.select_tools(frage))
    assert anzahl < len(registry.names), f"Vollauswahl fuer {frage!r}"

# Nutzen: der Groestteil der Plauderei laeuft im Fast-Path.
fast = [f for f in CHAT if not registry.needs_tools(f)]
assert len(fast) >= len(CHAT) - 2, f"Fast-Path greift zu selten: {set(CHAT) - set(fast)}"

# Fast-Path-Prompt ist deutlich kuerzer und enthaelt keine Tool-Liste.
small = build_system_prompt("", user_query="Wie geht es dir?", tools_enabled=False)
assert small and '"parameters"' not in small
assert len(small) < 1500, len(small) < 1500

full = build_system_prompt(registry.specs_json(), user_query="Oeffne Chrome")
assert '"open_app"' in full

print(f"OK - Fast-Path {len(fast)}/{len(CHAT)} Chat-Anfragen, "
      f"{len(AKTIONEN)} Aktionen mit Tools, Prompts {len(small)} vs {len(full)} Zeichen")
