"""Web-Suche im Browser und Stimmsteuerung fuer Discord."""
from __future__ import annotations

import re
import time
import webbrowser
from typing import Optional, Tuple
from urllib.parse import quote_plus

from jarvis.utils.helpers import LazyModule
from jarvis.utils.logger import log

# pyautogui erst bei erster Nutzung laden (schnellerer App-Start).
pyautogui = LazyModule("pyautogui")

_SEARCH_ENGINES = {
    "google": "https://www.google.com/search?q={}",
    "bing": "https://www.bing.com/search?q={}",
    "duckduckgo": "https://duckduckgo.com/?q={}",
    "wikipedia": "https://de.wikipedia.org/w/index.php?search={}",
    "youtube": "https://www.youtube.com/results?search_query={}",
    "amazon": "https://www.amazon.de/s?k={}",
    "ebay": "https://www.ebay.de/sch/i.html?_nkw={}",
    "maps": "https://www.google.com/maps/search/{}",
}

_SITE_WORDS = {
    "youtube": "youtube",
    "wikipedia": "wikipedia",
    "amazon": "amazon",
    "ebay": "ebay",
    "bing": "bing",
    "duckduckgo": "duckduckgo",
    "maps": "maps",
    "google maps": "maps",
    "google": "google",
}


def detect_site(text_norm: str) -> Optional[str]:
    """Erkennt eine Ziel-Site im Text (bereits normalisiert/klein)."""
    t = str(text_norm or "").lower()
    if "google maps" in t or re.search(r"\bmaps\b", t):
        return "maps"
    for word, key in _SITE_WORDS.items():
        if len(word) >= 4 and re.search(rf"\b{re.escape(word)}\b", t):
            return key
    return None


def clean_query(raw: str) -> str:
    """Entfernt Fuehrungswoerter wie 'suche nach', 'google', Fuellwoerter."""
    q = str(raw or "").strip()
    q = re.sub(
        r"^\s*(?:hey\s+jarvis[,\s]*)?"
        r"(?:suche|sucht|suchen|such|googl\w*|gugl\w*|finde|findet)\b"
        r"(?:\s*(?:mal|bitte))*"
        r"(?:\s+(?:im\s+internet|im\s+web|online)"
        r"|\s+bei\s+\w+|\s+auf\s+\w+|\s+in\s+\w+"
        r"|\s+(?:youtube|wikipedia|amazon|ebay|bing|duckduckgo|maps|google))*"
        r"(?:\s+(?:nach|fuer|f\u00fcr)\b)?",
        "", q, count=1, flags=re.IGNORECASE)
    q = re.sub(r"\s+(?:auf|bei|in)\s+(?:youtube|wikipedia|amazon|ebay|google|"
               r"bing|duckduckgo|maps)\b", "", q, flags=re.IGNORECASE)
    return q.lstrip(" ,.:").strip()


def web_search(query: str, site: str = "") -> Tuple[bool, str]:
    """Oeffnet eine Suchergebnis-Seite im Standardbrowser."""
    query = str(query or "").strip()
    if not query:
        return False, "Kein Suchbegriff angegeben."
    site_key = str(site or "").strip().lower()
    if site_key == "google_maps":
        site_key = "maps"
    template = _SEARCH_ENGINES.get(site_key)
    if template is None:
        template = _SEARCH_ENGINES["google"]
        site_key = "google"
    url = template.format(quote_plus(query))
    try:
        opened = webbrowser.open(url)
    except Exception as exc:
        log.exception("Web-Suche fehlgeschlagen")
        return False, f"Suche konnte nicht ge\u00f6ffnet werden: {exc}"
    if not opened:
        return False, f"Der Browser konnte die Suche nicht ge\u00f6ffnet werden ({site_key})."
    return True, f"Suche nach '{query}' auf {site_key} ge\u00f6ffnet."


_DISCORD_COMBOS = {
    "mute": ("ctrl", "shift", "m"),
    "unmute": ("ctrl", "shift", "m"),
    "toggle_mute": ("ctrl", "shift", "m"),
    "deafen": ("ctrl", "shift", "d"),
    "undeafen": ("ctrl", "shift", "d"),
    "toggle_deafen": ("ctrl", "shift", "d"),
}


def discord_voice(action: str = "mute") -> Tuple[bool, str]:
    """Schaltet Mikrofon/Ausgabe in Discord per Kurzbefehl um.

    Discord-Standardkurzbefehle: Mute = Strg+Umschalt+M,
    Deafen = Strg+Umschalt+D. Das Discord-Fenster wird zuvor in den
    Vordergrund geholt, damit der Shortcut sicher ankommt.
    """
    action = str(action or "").strip().lower()
    combo = _DISCORD_COMBOS.get(action)
    if combo is None:
        return False, ("Unbekannte Aktion. Erlaubt: mute, unmute, "
                       "deafen, undeafen.")
    try:
        from jarvis.tools import system_tools
        ok, msg = system_tools.focus_window("Discord")
        if not ok:
            return False, (
                "Discord l\u00e4uft gerade nicht oder hat kein sichtbares "
                "Fenster \u2013 ich kann nicht muten.")
        time.sleep(0.15)
        # Ueber input_control senden: nutzt unter Wayland ydotool, damit der
        # Kurzbefehl im fokussierten Discord-Fenster ankommt.
        from jarvis.tools import input_control

        ok_key, msg_key = input_control.press_key("+".join(combo))
        if not ok_key:
            return False, f"Discord-Aktion fehlgeschlagen: {msg_key}"
        target = "Mikrofon" if combo[-1] == "m" else "Mikrofon UND Audio-Ausgabe"
        return True, f"Discord: {target} umgeschaltet ({action})."
    except Exception as exc:
        log.exception("Discord-Stimmsteuerung fehlgeschlagen")
        return False, f"Discord-Aktion fehlgeschlagen: {exc}"
