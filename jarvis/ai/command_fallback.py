"""Direkte Befehlserkennung als Sicherheitsnetz fuer schwache Modelle.

Wenn das LLM statt eines Tool-Aufrufs nur mit Text antwortet ('Ich kann keine
Apps oeffnen'), erkennt dieses Modul klare Aktions-Befehle selbst und der
Agent fuehrt das passende Tool direkt aus.
"""
from __future__ import annotations

import os
import re
import urllib.parse
from typing import List, Optional, Tuple

# Optionale Anreden/Fuellwoerter vor dem eigentlichen Befehl.
_PREFIX = r"^\s*(?:hey\s+)?(?:jarvis[,:\s]+)?(?:bitte\s+)?"

_OPEN_RE = re.compile(_PREFIX + r"(?:oeffne|öffne|offne|starte|open|launch)\s+(?P<target>.+?)\s*[.!]?\s*$", re.I)
_AUF_RE = re.compile(_PREFIX + r"(?:mach[e]?(?:\s+mal)?)\s+(?P<target>.+?)\s+auf\s*[.!]?\s*$", re.I)
_PLAY_RE = re.compile(_PREFIX + r"(?:spiele|spiel|play)\s+(?P<target>.+?)(?:\s+ab)?\s*[.!]?\s*$", re.I)
_CLOSE_RE = re.compile(
    _PREFIX + r"(?:schliess\w*|schließ\w*|beend(?:e|en|et)|close)\s+(?P<target>.+?)\s*[.!]?\s*$",
    re.I,
)
_INVERTED_RE = re.compile(
    _PREFIX + r"(?:kannst du mir\s+|kannst du\s+|koenntest du\s+|würdest du\s+)?"
    r"(?P<target>.+?)\s+(?P<verb>öffnen|oeffnen|starten|abspielen|aufmachen)\s*[.!?]?\s*$",
    re.I,
)
_SCREEN_RE = re.compile(
    _PREFIX + r"(?:lies|lese)\s+(?:mir\s+)?(?:den\s+)?bildschirm\s+(?:vor|ein)\s*[.!]?\s*$", re.I
)
_SHOT_RE = re.compile(
    _PREFIX + r"(?:mach[e]?(?:\s+mal)?|erstelle)\s+(?:ein(?:en)?\s+)?(?:screenshot|bildschirmfoto)\s*[.!]?\s*$",
    re.I,
)

# Explizite Ziel-App/Quelle: "im Browser", "in Brave", "in Spotify",
# "auf YouTube". Die Angabe des Nutzers ist verbindlich und wird nie durch
# eine andere App oder Quelle ersetzt.
_EXPLICIT_BROWSER_WORDS = (
    r"browser|standardbrowser|standard[- ]browser|web[- ]?browser|"
    r"brave(?:\s+browser)?|chrome|google\s+chrome|chromium|"
    r"firefox(?:\s+browser)?|mozilla(?:\s+firefox)?|"
    r"edge|microsoft\s+edge|opera|vivaldi"
)
_PLAY_SOURCE_WORDS = (
    _EXPLICIT_BROWSER_WORDS
    + r"|spotify|spotube|youtube\s+music|youtube|yt\s+music|ytmusic|internet|web"
)
# "Spiele <Song> in/auf/im <Browser/Spotify> [ab]"
_PLAY_SOURCE_RE = re.compile(
    _PREFIX + r"(?:spiele|spiel|play|abspiel\w*)\s+(?P<q>.+?)\s+"
    r"(?:(?:im|in|auf|ueber|\u00fcber|mit|durch)\s+"
    r"(?:dem\s+|der\s+|den\s+)?)"
    r"(?P<src>" + _PLAY_SOURCE_WORDS + r")"
    r"(?:\s+(?:abspielen|ab|starten|oeffnen|\u00f6ffnen))?\s*[.!]?\s*$",
    re.I,
)
_EXPLICIT_BROWSER_PHRASE_RE = re.compile(
    r"(?:\s+|^)(?:(?:im|in\s+dem|in|auf\s+dem|auf|mit\s+dem|mit|ueber|\u00fcber|per)\s+"
    r"(?:dem\s+|der\s+|den\s+)?)"
    r"(?P<src>" + _EXPLICIT_BROWSER_WORDS + r")"
    r"(?=\s|$|[!?,]|\.(?:\s|$))",
    re.I,
)
_BROWSER_TITLES = {
    "brave": "Brave", "brave browser": "Brave",
    "chrome": "Chrome", "google chrome": "Chrome",
    "chromium": "Chromium",
    "firefox": "Firefox", "firefox browser": "Firefox",
    "mozilla": "Firefox", "mozilla firefox": "Firefox",
    "edge": "Edge", "microsoft edge": "Edge",
    "opera": "Opera", "vivaldi": "Vivaldi",
}
_GENERIC_BROWSER_WORDS = {
    "browser", "standardbrowser", "standard browser", "standard-browser",
    "web", "internet", "web browser",
}
_KNOWN_WEBSITES = {
    "google maps": "https://www.google.com/maps",
    "googlemaps": "https://www.google.com/maps",
    "maps": "https://www.google.com/maps",
    "google": "https://www.google.com",
    "youtube": "https://www.youtube.com",
    "youtube music": "https://music.youtube.com",
    "gmail": "https://mail.google.com",
    "wikipedia": "https://de.wikipedia.org",
    "amazon": "https://www.amazon.de",
    "netflix": "https://www.netflix.com",
    "spotify": "https://open.spotify.com",
    "whatsapp web": "https://web.whatsapp.com",
    "web whatsapp": "https://web.whatsapp.com",
    "instagram": "https://www.instagram.com",
    "github": "https://github.com",
    "ebay": "https://www.ebay.de",
}
_DEICTIC_TARGETS = {
    "das", "es", "dies", "diese", "diesen", "diesem", "dieser", "den",
    "die", "der", "das hier", "es hier", "link", "den link", "diesen link",
    "seite", "die seite", "diese seite",
}
# Benanntes Fenster maximieren / minimieren / schliessen
_MAX_RE = re.compile(
    _PREFIX + r"maximier\w*\s+(?P<t>.+?)(?:\s+(?:fenster|app|anwendung|bild))?\s*[.!]?\s*$",
    re.I,
)
_MIN_RE = re.compile(
    _PREFIX + r"minimier\w*\s+(?P<t>.+?)(?:\s+(?:fenster|app|anwendung|bild))?\s*[.!]?\s*$",
    re.I,
)
_CLOSEWIN_RE = re.compile(
    _PREFIX + r"schlie(?:ß|ss)\w*\s+(?P<t>.+?)\s*[.!]?\s*$",
    re.I,
)

# Standort des Handys / aktueller Standort. Streng begrenzt, damit z.B.
# "Wo bin ich geboren?" nicht als Standortabfrage durchgeht.
_LOCATION_QUERY_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?(?:jarvis[,:\s]+)?(?:bitte\s+)?)?"
    r"(?:"
    r"wo\s+(?:ist|befindet\s+sich)\s+"
    r"(?:(?:aktuell|gerade|jetzt|im\s+moment)\s+)?"
    r"(?:mein\s+)?(?:handy|smartphone|telefon|standort)\b"
    r"(?:\s*,?\s*(?:also\s+)?mein\s+standort)?"
    r"|wo\s+(?:ist\s+)?(?:gerade|aktuell|jetzt|im\s+moment)\s+"
    r"(?:mein\s+)?(?:standort|handy|smartphone|telefon)\b"
    r"|wo\s+bin\s+ich(?:\s+(?:gerade|jetzt|aktuell|im\s+moment))?"
    r"|wo\s+befinde\s+ich\s+mich(?:\s+(?:gerade|jetzt|aktuell|im\s+moment))?"
    r"|(?:was\s+ist\s+|wie\s+ist\s+)?(?:mein\s+)?(?:aktueller\s+|jetziger\s+)?standort"
    r"(?:\s*,?\s*mein\s+standort)?"
    r"|zeig(?:e)?\s+(?:mir\s+)?(?:mal\s+|bitte\s+)?(?:meinen\s+|aktuellen\s+)?standort"
    r"|standort\s+(?:abfragen|ermitteln|pruefen|sagen|nennen)"
    r")\s*[.!?]*\s*$",
    re.I,
)

# Programmfenster in den Vordergrund holen, z.B.
# "Hol mal Minecraft bitte in den Vordergrund.", "zeig Spotify",
# "Hole Minecraft bei meinem Bildschirm 2 in den Vordergrund."
_FOCUS_DIRECTION = r"(?:in\s+den\s+Vordergrund|in\s+den\s+Fokus|nach\s+vorn(?:e)?)"
_FOCUS_POLITE_PREFIX = (
    r"(?:(?:kannst|könntest|koenntest|würdest|wuerdest)\s+du(?:\s+mir)?\s+)?"
)
_FOCUS_VERB = (
    r"(?:hol(?:e|st|en)?|bring(?:e|st|en)?|mach(?:e|st)?|"
    r"zeig(?:e|st|en)?|fokussier(?:e|st|en)?|aktivier(?:e|st|en)?)"
)
_FOCUS_DIRECT_RE = re.compile(
    _PREFIX + _FOCUS_POLITE_PREFIX + _FOCUS_VERB + r"\s+(?P<rest>.+?)\s+"
    + _FOCUS_DIRECTION + r"\s*[.!?]*\s*$",
    re.I,
)
_FOCUS_POLITE_RE = re.compile(
    _PREFIX
    + r"(?:kannst|könntest|koenntest|würdest|wuerdest)\s+du(?:\s+mir)?\s+"
    + r"(?P<rest>.+?)\s+" + _FOCUS_DIRECTION
    + r"\s+(?:holen|bringen|zeigen|fokussieren|aktivieren)\s*[.!?]*\s*$",
    re.I,
)
_FOCUS_STANDALONE_RE = re.compile(
    _PREFIX
    + r"(?:zeig(?:e|st|en)?|fokussier(?:e|st|en)?|aktivier(?:e|st|en)?)\s+"
    + r"(?:(?:mir|uns)\s+)?(?P<rest>.+?)\s*[.!?]*\s*$",
    re.I,
)
_FOCUS_SCREEN_PREFIX = (
    r"(?:(?:auf|bei|an|am|für|fuer)\s+)?"
    r"(?:(?:meinem|meinen|meiner|meines|mein|dem|den|der|die|das)\s+)?"
)
_FOCUS_ORDINAL_SCREEN_RE = re.compile(
    r"(?<!\w)" + _FOCUS_SCREEN_PREFIX
    + r"(?P<ord>erst\w*|zweit\w*|dritt\w*)\s+(?:bildschirm|monitor|screen)\b",
    re.I,
)
_FOCUS_NUMBERED_SCREEN_RE = re.compile(
    r"(?<!\w)" + _FOCUS_SCREEN_PREFIX
    + r"(?:bildschirm|monitor|screen)\s*(?:nummer\s*|nr\.?\s*)?"
    r"(?P<num>\d+|eins|zwei|drei)\b",
    re.I,
)
_FOCUS_TITLE_FILLERS_RE = re.compile(
    r"\b(?:bitte|mal|doch|kurz|schnell|eben|jetzt|halt|einmal|nochmal|"
    r"einfach|vielleicht|mir|uns|mich|dir|dich)\b",
    re.I,
)
_FOCUS_LEADING_ARTICLE_RE = re.compile(
    r"^(?:(?:den|die|das|dem|des|der|ein|eine|einen|einem|einer|"
    r"mein|meine|meinen|meinem|meiner|unser\w*|dein\w*|euer\w*)\s+)+",
    re.I,
)
_FOCUS_FENSTER_VON_RE = re.compile(
    r"^(?:fenster|window)\s+(?:von|der|des|from)\s+", re.I
)
_FOCUS_FENSTER_SUFFIX_RE = re.compile(
    r"(?:\s*[-–]\s*|\s+)(?:fenster|window)\s*$", re.I
)
_FOCUS_NON_APP_RE = re.compile(
    r"\b(?:karte|karten|route|routen|navigation|wetter|nachricht|nachrichten|"
    r"datei|dateien|ordner|foto|fotos|bild|bilder|screenshot|screenshots|"
    r"prozess|prozesse|akku|batterie|uhrzeit|uhr|datum|zeit|desktop|"
    r"schreibtisch|papierkorb|m(?:ü|ue)ll|notiz|notizen|termin|termine|"
    r"erinnerung|erinnerungen|aufnahme|aufnahmen|video|videos|musik|song|"
    r"lied|playlist|text|antwort|übersicht|uebersicht|liste|ergebnis|"
    r"ergebnisse|zusammenfassung|bildschirm|monitor|screen|fokus-?modus|"
    r"bluetooth|wlan|wifi|w-lan|flugmodus|nachtmodus|dunkelmodus|"
    r"lautst(?:ä|ae)rke|mikrofon|mikrophon|kamera|hotspot|tethering|"
    r"energiesparmodus|ruhemodus)\b",
    re.I,
)
_FOCUS_QUESTION_RE = re.compile(
    r"\b(?:wie|warum|wieso|weshalb|was|wer|wo|wann|welche[rns]?|dass|weil|ob)\b",
    re.I,
)
_FOCUS_GENERIC_TITLES = {
    "fenster", "window", "app", "anwendung", "programm", "bildschirm",
    "monitor", "screen", "desktop", "schreibtisch", "es", "das", "dies",
    "her", "hin", "raus", "rein", "alles", "mehr", "nichts", "so",
    "noch", "bitte", "mal", "jetzt", "gleich", "spaeter", "später",
    "einmal", "nochmal",
}

_FOLDER_WORDS = {
    "download": "Downloads",
    "downloads": "Downloads",
    "dokumente": "Documents",
    "bilder": "Pictures",
    "musik": "Music",
    "videos": "Videos",
    "desktop": "Desktop",
    "schreibtisch": "Desktop",
}

_TARGET_FILLERS = re.compile(
    r"\b(bitte|mal|jetzt|hier|die|der|das|den|ein|eine|app|anwendung|programm"
    r"|dann|danach|anschliessend|anschlie\u00dfend|noch|ganz|kurz|einmal"
    r"|schnell|eben|einfach|vielleicht|mir|uns|mich|dir|dich|doch)\b",
    re.IGNORECASE,
)

# Gespraechsfueller am Satzanfang ("So, pausier jetzt.", "Kannst du mal ...").
_LEAD_PREFIX_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,:\s]+|bitte\s+|so[,:\s]+|ok(?:ay)?[,:\s]+|"
    r"ja[,:\s]+|nee?[,:\s]+|also[,:\s]+|und[,:\s]+|dann[,:\s]+|"
    r"nun[,:\s]+|mal\s+|(?:kannst|k\u00f6nntest|koenntest|w\u00fcrdest|wuerdest)\s+"
    r"du(?:\s+mir)?\s+(?:mal\s+)?(?:bitte\s+)?)+",
    re.I,
)
_MEDIA_FILLERS_RE = re.compile(
    r"\b(?:jetzt|mal|bitte|doch|so|schnell|kurz|einfach|eben|schon|halt|"
    r"jetzt\s+mal|gleich)\b",
    re.I,
)


def _strip_lead_prefix(text: str) -> str:
    """Entfernt Anrede/Gespraechsfueller am Anfang (mehrfach)."""
    out = str(text or "").strip()
    for _ in range(6):
        new = _LEAD_PREFIX_RE.sub("", out, count=1).strip()
        if new == out:
            break
        out = new
    return out


def _strip_media_fillers(text: str) -> str:
    out = _strip_lead_prefix(text)
    out = _MEDIA_FILLERS_RE.sub(" ", out)
    out = re.sub(r"\s+", " ", out).strip()
    out = out.strip(" .,!?;:")
    return out

# Dateiendungen, die ein lokales Ziel eindeutig von einer Webadresse trennen.
_FILE_EXT_RE = re.compile(
    r"\.(?:html?|htm|pdf|txt|md|csv|json|py|ps1|bat|sh|desktop|lnk|log|ini|"
    r"toml|ya?ml|xml|mp4|mp3|wav|flac|ogg|png|jpe?g|gif|webp|bmp|svg|"
    r"docx?|xlsx?|pptx?|odt|ods|zip|rar|7z|tar|gz|exe)$",
    re.I,
)

# 'Ordner', 'Datei' usw. - aber NICHT als Teil eines Dateinamens wie 'Datei.txt'.
_FILE_NOUN_RE = re.compile(
    r"(?<![\w.])(?:ordner|verzeichnis|datei|dokument|file|folder|directory)(?![\w.])",
    re.I,
)
_PLACE_RE = re.compile(
    r"\b(?:auf|in|im|unter|vom|von|aus)\s+"
    r"(?:(?:meinem|meiner|meinen|meine|mein|dem|der|den|die|das)\s+)?"
    r"(?P<place>schreibtisch|desktop|downloads?|dokumente[n]?|documents?|"
    r"bilder|pictures?|musik|music|videos?)(?![\w.])\b",
    re.I,
)
_WEB_DOMAIN_RE = re.compile(
    r"^(?:www\.)?[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\."
    r"(?:com|de|org|net|io|ai|dev|app|tv|co|me|info|edu|gov|ch|at|us|uk|fr|nl|eu)"
    r"(?::\d+)?(?:/\S*)?$",
    re.I,
)
_HOME_ALTS = {
    "Desktop": ("Desktop", "Schreibtisch"),
    "Downloads": ("Downloads",),
    "Documents": ("Documents", "Dokumente"),
    "Pictures": ("Pictures", "Bilder"),
    "Music": ("Music", "Musik"),
    "Videos": ("Videos",),
}
_PLACE_CANONICAL = {
    "desktop": "Desktop",
    "schreibtisch": "Desktop",
    "download": "Downloads",
    "downloads": "Downloads",
    "dokument": "Documents",
    "dokumente": "Documents",
    "dokumenten": "Documents",
    "document": "Documents",
    "documents": "Documents",
    "bild": "Pictures",
    "bilder": "Pictures",
    "picture": "Pictures",
    "pictures": "Pictures",
    "musik": "Music",
    "music": "Music",
    "video": "Videos",
    "videos": "Videos",
}


def _home_folder_path(canonical: str) -> str:
    """Plattformunabhaengiger Pfad zu einem Standardordner (z. B. ~/Desktop).

    Prueft englische und deutsche Ordnernamen (Desktop/Schreibtisch,
    Documents/Dokumente, ...) und nimmt den tatsaechlich vorhandenen.
    """
    home = os.path.expanduser("~")
    for candidate in _HOME_ALTS.get(canonical, (canonical,)):
        if os.path.isdir(os.path.join(home, candidate)):
            return os.path.join("~", candidate)
    return os.path.join("~", canonical)


def _folder_word_path(text: str) -> Optional[str]:
    """'desktop' / 'downloads ordner' -> ~/Desktop bzw. ~/Downloads."""
    normalized = re.sub(r"\s+", " ", str(text or "").lower().replace("-", " ")).strip()
    if not normalized:
        return None
    for key, sub in _FOLDER_WORDS.items():
        if normalized in (key, f"{key} ordner", f"ordner {key}"):
            return _home_folder_path(sub)
    return None


def _extract_file_path(target: str) -> Optional[str]:
    """Erkennt Datei-/Ordner-Phrasen und liefert einen bereinigten Pfad.

    Beispiele:
    - 'auf meinem Desktop Ordner PC Optimization' -> '~/Desktop/PC Optimization'
    - 'Datei test_jarvis.txt auf dem Desktop' -> '~/Desktop/test_jarvis.txt'
    - 'Ordner PC Optimization' -> 'PC Optimization'
    Gibt None zurueck, wenn keine Datei-/Ordnerabsicht erkennbar ist.
    """
    text = str(target or "").strip().strip("\"'")
    if not text:
        return None
    has_noun = bool(_FILE_NOUN_RE.search(text))
    place_match = _PLACE_RE.search(text)
    place = None
    if place_match:
        place_key = place_match.group("place").lower()
        place = _PLACE_CANONICAL.get(place_key)
        if place is None and place_key.startswith("dokument"):
            place = "Documents"
        text = (text[:place_match.start()] + " " + text[place_match.end():]).strip()
        text = text.strip(" .,!?;:\"'")
    # Fuehrende Hoeflichkeits-/Artikel-/Possessivwoerter und Datei-/Ordnernomen
    # entfernen - nur am Anfang, damit Namen wie 'Urlaub in Italien.txt' heil bleiben.
    for _ in range(3):
        before = text
        text = re.sub(
            r"^(?:(?:bitte|mal|kurz|schnell|jetzt|doch|mir|uns|denn)\s+)+",
            "", text, flags=re.I,
        )
        text = re.sub(
            r"^(?:(?:der|die|das|den|dem|des|ein|eine|einen|einem|einer|"
            r"mein|meine|meinen|meinem|meiner|unser\w*)\s+)+",
            "", text, flags=re.I,
        )
        text = re.sub(
            r"^(?:(?:ordner|verzeichnis|datei|dokument|file|folder|directory)\s+)+",
            "", text, flags=re.I,
        )
        if text == before:
            break
    text = re.sub(
        r"\s+(?:ordner|verzeichnis|datei|dokument|file|folder|directory)\s*$",
        "", text, flags=re.I,
    )
    text = text.strip().strip("\"'").strip()
    text = re.sub(r"[.!?]+$", "", text).strip()
    has_ext = bool(_FILE_EXT_RE.search(text))
    has_sep = ("/" in text) or ("\\" in text)
    if not (has_noun or place_match or has_ext or has_sep):
        return None
    if not text:
        return _home_folder_path(place) if place else None
    if place:
        if text.startswith(("~", "/")) or re.match(r"^[A-Za-z]:[\\/]", text):
            return text
        return os.path.join(_home_folder_path(place), text)
    return text


def _sentence_like_target(target: str) -> bool:
    """True, wenn ein invertierter Treffer wie ein Satz statt wie ein Name wirkt.

    Verhindert z. B., dass 'Nein, du sollst sie oeffnen.' als App-Name
    'Nein, du sollst sie' interpretiert wird.
    """
    text = str(target or "").strip()
    if not text:
        return True
    if "," in text or ";" in text:
        return True
    words = text.split()
    if len(words) > 5:
        return True
    low = _normalize(text.lower())
    if re.match(r"^(?:nein|nee|nicht|no)\b", low):
        return True
    if len(words) == 1 and low in {
        "es", "sie", "ihn", "ihm", "ihnen", "diese", "diesen", "diesem",
        "dieser", "dieses", "dies",
    }:
        return True
    if re.search(
        r"\b(?:du|ich|wir|ihr|mich|mir|dich|dir|uns|euch|"
        r"sollst|soll|sollen|sollte|sollten|kannst|kann|koennen|konnen|"
        r"koenntest|konntest|wuerdest|wurdest|willst|moechtest|musst|darfst)\b",
        low,
    ):
        return True
    if len(words) >= 2 and re.search(
        r"\b(?:sie|es|ihn|ihm|ihnen|diese|diesen|diesem|dieser|dieses|dies|"
        r"das|die|der|den|dem|eine|einen|einem|einer)\b",
        low,
    ):
        return True
    return False

# Medien- und Fenster-Befehle: (Regex, tool, action)
_MEDIA_WINDOW_PATTERNS = [
    (re.compile(r"^(?:pausier\w*|pause|pausenmodus)(?:\s+(?:die\s+)?(?:musik|video|wiedergabe|song|spotify))?\s*[.!]?$|^halt\s+(?:mal\s+)?(?:an|den\s+song)\s*[.!]?$|^(?:mach\w*\s+)?(?:mal\s+|bitte\s+)?pause(?:\s+machen)?\s*[.!]?$", re.I),
     "media_control", "play_pause"),
    (re.compile(r"^(?:stopp\w*|beend\w*|halt\w*)\s+(?:mal\s+|bitte\s+)?(?:die\s+|den\s+|das\s+)?(?:musik|wiedergabe|song|lied|musikwiedergabe)(?:\s+(?:an|auf))?\s*(?:bitte\s*)?[.!]?$|^(?:musik|wiedergabe|song|lied|musikwiedergabe)\s+(?:mal\s+|bitte\s+)?(?:stopp\w*|beend\w*|anhalten|aus)\s*(?:bitte\s*)?[.!]?$", re.I),
     "media_control", "stop"),
    (re.compile(r"^(?:mach[e]?(?:\s+mal)?\s+|spiel[e]?\s+)?weiter(?:\s+(?:mit|im)\s+\w+)?(?:\s+(?:mit\s+)?(?:der\s+)?musik)?\s*[.!]?$|^weiter\s*[.!]?$|^spiel[e]?\s+ab\s*[.!]?$|^starte\s+(?:die\s+)?musik\s*[.!]?$", re.I),
     "media_control", "play_pause"),
    (re.compile(r"^(?:ueberspring\w*|überspring\w*|skip\w*)(?:\s+(?:den|dies[esr]?|das)\s+)?(?:titel|song|track|video|lied)?\s*(?:bitte)?\s*[.!]?$|^(?:ein\s+)?(?:titel|song|lied)\s+(?:weiter|vor)\s*[.!]?$|^(?:spiel[e]?\s+)?(?:den\s+|ein(?:en)?\s+)?n(?:ae|a|ä)chste[nmrs]?\s*(?:titel|song|lied|track|video)?\s*(?:bitte)?\s*[.!]?$|^next(?:\s+(?:titel|song|lied|track))?\s*[.!]?$", re.I),
     "media_control", "next"),
    (re.compile(r"^mach\w*\s+(?:die\s+)?(?:musik|wiedergabe|song)(?:\s+wieder)?\s+an\s*[.!]?$|^starte\s+(?:die\s+)?musik(?:\s+wieder)?\s*[.!]?$", re.I),
     "media_control", "play_pause"),
    (re.compile(r"^(?:ein\s+)?(?:titel|song|lied|track)?\s*zur(?:ueck|ück)(?:\s+(?:zum\s+)?vorherigen\w*)?(?:\s+(?:titel|song|lied|track))?\s*[.!]?$|^vorherig\w*\s*(?:titel|song|lied|track|video)?\s*[.!]?$|^letzter\s+song\s*(?:nochmal)?\s*[.!]?$|^(?:prev|previous)(?:\s+(?:titel|song|lied|track))?\s*[.!]?$", re.I),
     "media_control", "previous"),
    (re.compile(r"^(?:mach[e]?(?:\s+mal)?\s+)?lauter\s*[.!]?$", re.I), "media_control", "volume_up"),
    (re.compile(r"^(?:mach[e]?(?:\s+mal)?\s+)?leiser\s*[.!]?$", re.I), "media_control", "volume_down"),
    (re.compile(r"^(?:schalt[e]?\s+)?(?:stumm|stummschalten|mute)(?:\s+an|\s+aus)?\s*[.!]?$", re.I),
     "media_control", "mute"),
    (re.compile(r"^(?:(?:mach[e]?(?:\s+(?:mal|das))?\s+)|(?:beende|verlasse|beenden)\s+)?(?:vol(?:l)?bild(?:modus)?)\s*(?:an|aus|ein)?\s*[.!]?$", re.I),
     "window_control", "fullscreen"),
    (re.compile(r"^maximier\w*(?:\s+(?:das|es|fenster|bild|app|anwendung))*\s*[.!]?$", re.I),
     "window_control", "maximize"),
    (re.compile(r"^minimier\w*(?:\s+(?:das|es|fenster|bild|app|anwendung))*\s*[.!]?$", re.I),
     "window_control", "minimize"),
    (re.compile(r"^(?:zeig[e]?\s+)?(?:den\s+)?desktop(?:\s+an)?\s*[.!]?$", re.I),
     "window_control", "show_desktop"),
    (re.compile(r"^(?:wechl?se?|wechsel)\s+(?:das\s+)?fenster\s*[.!]?$|^alt\s*tab\s*[.!]?$", re.I),
     "window_control", "switch_window"),
]


# Spulen: "spul 30 sekunden vor", "vorspulen", "ein bisschen zurueck" etc.
_SEEK_RE = re.compile(
    r"\b(?:spul\w*|springe?\w*)\s*(?:(?:ein\s+bisschen|bisschen|mal)?\s*)?"
    r"(?:(vor|zur(?:ueck|\u00fcck))|(\d+)\s*(?:sek|sekunden|sec|s)\b"
    r"|(?:(vor|zur(?:ueck|\u00fcck))\s*)?)",
    re.I,
)


def _detect_media_seek(text: str) -> Optional[Tuple[str, dict]]:
    """Erkennt Vorspulen/Zurueckspulen inkl. optionaler Sekundenangabe."""
    t = str(text or "").strip().rstrip(".!?")
    low = t.lower()
    hat_spul = re.search(r"\b(?:spul\w*|vorspul\w*|zur(?:ueck|\u00fcck)spul\w*)", low)
    hat_spring = (re.search(r"\bspring\w*\b", low)
                  and re.search(r"\b(?:vor|zur(?:ueck|\u00fcck))\b", low))
    if not (hat_spul or hat_spring):
        return None
    back = bool(re.search(r"zur(?:ueck|\u00fcck)", low))
    m = re.search(r"(\d+)\s*(?:sek|sekunden|sec\b)", low)
    amount = int(m.group(1)) if m else 10
    return ("media_control",
            {"action": "back" if back else "forward", "amount": max(5, min(120, amount))})


def _detect_window_commands(text: str) -> Optional[Tuple[str, dict]]:
    """Fenster-Befehle mit App-Namen, Vollbild und Tab-Schliessen."""
    base = _strip_lead_prefix(str(text or "").strip()).rstrip(".!? ")
    if not base or len(base) > 180:
        return None
    low = base.lower()
    # Nur EIN Befehl (keine Multitasking-Kette).
    if len(_ACTION_VERB_RE.findall(base)) >= 2 and _CHAIN_WORD_RE.search(base):
        return None

    # Tab schliessen -> Browser-Tab, NICHT das ganze Fenster.
    if (re.search(r"\btab\b", low)
            and re.search(r"\b(?:schliess\w*|schlie\u00df\w*|close|zu\s*machen|weg)\b", low)):
        return "browser_control", {"action": "close_tab"}

    # Aktives Fenster ohne Namen: "Mach das Fenster gross/klein",
    # "Maximiere das Fenster". Benannte Titel laufen weiter unten ueber
    # maximize_window/minimize_window.
    m_active = re.match(
        r"^(?P<verb>mach\w*|zieh\w*|stell\w*|setz\w*|schick\w*|maximier\w*|minimier\w*)\s+"
        r"(?:(?:mal|bitte|doch|jetzt)\s+)*"
        r"(?:(?:das|den|die|mein\w*)\s+)?"
        r"(?:(?:aktuelle[nmrs]?|aktive[nmrs]?|offene[nmrs]?)\s+)?"
        r"(?:fenster|window|app|anwendung|programm|bild)"
        r"(?:\s+(?:(?:mal|bitte|doch)\s+)*"
        r"(?P<size>gross|gro\u00df|groesser|gr\u00f6\u00dfer|maximiert?|klein|kleiner|minimiert?))?"
        r"(?:\s+(?:bitte|mal|doch))?"
        r"\s*[.!]?$",
        low,
    )
    if m_active and (
        m_active.group("size")
        or m_active.group("verb").startswith(("maximier", "minimier"))
    ):
        verb = m_active.group("verb")
        size = m_active.group("size") or ""
        is_min = verb.startswith("minimier") or bool(
            re.search(r"klein|minimiert", size))
        return "window_control", {
            "action": "minimize" if is_min else "maximize"}

    # Vollbild an/aus.
    if re.search(r"\b(?:vollbild(?:modus)?|fullscreen)\b", low):
        exiting = bool(re.search(
            r"\b(?:aus|raus|beende\w*|verlass\w*|verlassen|exit|zurueck|zur\u00fcck)\b", low
        ))
        if exiting:
            # "Brave aus Vollbild" / "aus dem Vollbild raus"
            rest = re.sub(
                r"\b(?:vollbild(?:modus)?|fullscreen)\b|\b(?:geh\w*|mach\w*|schick\w*|"
                r"bring\w*|hol\w*|bitte|mal|jetzt|doch|so|aus|raus|beende\w*|"
                r"verlass\w*|verlassen|exit|zurueck|zur\u00fcck|dem|den|der|das|die|im|in|auf)\b",
                " ", base, flags=re.I,
            )
            title = _clean_focus_title(rest)
            if title.lower() in ("browser",):
                title = "Brave"
            return "focus_window", {
                "title": title if title and _valid_focus_title(title) else "",
                "fullscreen": False,
            }
        rest = base
        monitor = ""
        rest, monitor = _extract_focus_monitor(rest)
        rest = re.sub(
            r"\b(?:auf|in|im|als|zum|zu)?\s*(?:das\s+|dem\s+|den\s+)?"
            r"(?:vollbild(?:modus)?|fullscreen)\b",
            " ", rest, flags=re.I,
        )
        rest = re.sub(
            r"^\s*(?:mach\w*|schick\w*|bring\w*|zeig\w*|hol\w*|setz\w*|stell\w*)\s+",
            "", rest, flags=re.I,
        )
        rest = re.sub(
            r"\b(?:auf|in|im|das|dem|den|der|die|bitte|mal|jetzt|doch|so|"
            r"bildschirm|monitor)\b",
            " ", rest, flags=re.I,
        )
        title = _clean_focus_title(rest)
        if title.lower() in ("browser",):
            title = "Brave"
        args: dict = {"fullscreen": True}
        if title and _valid_focus_title(title):
            args["title"] = title
        if monitor in ("1", "2"):
            args["monitor"] = monitor
        return "focus_window", args

    # Minimieren: "Minimiere den Brave-Browser", "den Brave Browser minimieren".
    m = re.match(
        r"^(?:minimier\w*)\s+(?:(?:den|die|das|mein\w*)\s+)?(?P<t>.+?)"
        r"(?:\s+(?:fenster|app|anwendung))?$", low,
    )
    if not m:
        m = re.match(
            r"^(?:(?:den|die|das|mein\w*)\s+)?(?P<t>.+?)\s+minimier\w*$", low,
        )
    if m:
        title = _clean_focus_title(base[m.start("t"):m.end("t")])
        if title and _valid_focus_title(title):
            return "minimize_window", {"title": title}

    # Gross/Maximieren: "Mach den Brave Browser gross", "Maximiere X".
    m = re.match(
        r"^(?:mach\w*|zieh\w*|stell\w*)\s+(?:(?:den|die|das|mein\w*)\s+)?"
        r"(?P<t>.+?)\s+(?:gross|gro\u00df|grosser|gr\u00f6\u00dfer|maximiert?|groesser|gr\u00f6\u00dfer)$",
        low,
    )
    if not m:
        m = re.match(
            r"^maximier\w*\s+(?:(?:den|die|das|mein\w*)\s+)?(?P<t>.+?)"
            r"(?:\s+(?:fenster|app|anwendung))?$", low,
        )
    if not m:
        m = re.match(
            r"^(?:(?:den|die|das|mein\w*)\s+)?(?P<t>.+?)\s+maximier\w*$", low,
        )
    if m:
        title = _clean_focus_title(base[m.start("t"):m.end("t")])
        if title and _valid_focus_title(title):
            return "maximize_window", {"title": title}
    return None


def _detect_media_or_window(text: str) -> Optional[Tuple[str, dict]]:
    raw = str(text or "").strip()
    stripped = _strip_media_fillers(raw)
    cleaned = _clean_target(stripped)
    seek = (_detect_media_seek(cleaned) or _detect_media_seek(stripped)
            or _detect_media_seek(raw))
    if seek is not None:
        return seek
    window = _detect_window_commands(raw)
    if window is not None:
        return window
    low = stripped.lower()
    # Video im Browser pausieren/weiterlaufen lassen -> Browser, nicht MPRIS.
    if re.search(r"\b(?:video|youtube|film|clip)\b", low):
        if re.search(r"\b(?:pausier\w*|pause|anhalten|stopp?\w*)\b", low):
            return "browser_control", {"action": "play_pause"}
        if re.search(r"\b(?:weiter(?:laufen|spielen|machen)?|abspielen|play|fortsetzen)\b", low):
            return "browser_control", {"action": "play_pause"}
    for pattern, tool, action in _MEDIA_WINDOW_PATTERNS:
        if (pattern.match(cleaned) or pattern.match(stripped)
                or pattern.match(raw)):
            return tool, {"action": action}
    return None


def _detect_simple(user_text: str) -> Optional[Tuple[str, dict]]:
    """Erkennt einfache Alltags-Befehle auch dann, wenn das Modell sie nicht
    als Tool-Call zurueckgibt (z.B. bei umgangssprachlichen Formulierungen).

    Laeuft VOR dem Frage-Guard in detect_command, damit z.B. 'wie spaet ist es'
    als Uhrzeit-Befehl erkannt wird.
    """
    low = str(user_text or "").lower()
    norm = _normalize(low)

    # Handy-/aktueller Standort (vor dem Frage-Guard und vor dem Modell).
    if _LOCATION_QUERY_RE.match(norm):
        return "maps", {"action": "geocode", "wo": "mir"}

    # Uhrzeit
    if re.match(r"^(wie sp[a-z]*t|wie viel uhr|uhrzeit|wie spate)\b", norm):
        return "get_clock", {}

    # Akku / Batterie
    if re.search(r"\b(akku|batterie)\b", norm):
        return "battery_status", {}

    # Wetter (Stadt direkt aus dem Originaltext, damit Umlaute erhalten bleiben)
    m = re.match(r".*\bwetter\b\s*(?:in\s+)?(.+?)\s*$", low)
    if m:
        city = m.group(1).strip().strip(".!?")
        city = re.sub(r"^in\s+", "", city)
        if city:
            return "weather", {"city": city}

    # Rechner (auch mit Wort-Operatoren)
    calc = re.sub(
        r"^(rechne|rechner|berechne|was ist|ergibt|rechnen sie|rechne das|was ergibt)\s*",
        "",
        norm,
    ).strip()
    calc = calc.replace("plus", "+").replace("minus", "-").replace("mal", "*").replace("durch", "/")
    # Satzzeichen am Ende ('Was ist 17*4?') sind kein Teil des Ausdrucks.
    calc = calc.strip().rstrip("?!. ").strip()
    # Nur reine Rechenausdruecke: "Nein, du sollst 6-7 sagen. 6-7." ist
    # ein Gespraechssatz und darf nicht als "invalid syntax" enden.
    if (len(calc) < 60
            and re.fullmatch(r"[\d\s+\-*/^%().,]+", calc)
            and re.search(r"\d\s*[+\-*/^%]\s*\d", calc)):
        return "calculate", {"expression": calc}

    # Maus bewegen (Sicherheitsnetz, falls das Modell nur ablehnt).
    if re.search(r"\bmaus(?:zeiger)?\b", norm) and re.search(
            r"\b(?:beweg\w*|fahr\w*|fuehr\w*|schubs\w*|verschieb\w*|schieb\w*)\b", norm):
        dx, dy = 80, 0
        if re.search(r"\b(?:links|linke[rn]?|nach\s+links)\b", norm):
            dx = -80
        elif re.search(r"\b(?:rechts|rechte[rn]?|nach\s+rechts)\b", norm):
            dx = 80
        elif re.search(r"\b(?:hoch|oben|nach\s+oben)\b", norm):
            dx, dy = 0, -80
        elif re.search(r"\b(?:runter|unten|nach\s+unten)\b", norm):
            dx, dy = 0, 80
        size = re.search(r"(\d+)\s*(?:px|pixel)\b", norm)
        if size:
            px = max(1, min(int(size.group(1)), 5000))
            dx = (1 if dx > 0 else -1) * px if dx else 0
            dy = (1 if dy > 0 else -1) * px if dy else 0
        return "pc_control", {"action": "move_mouse", "dx": dx, "dy": dy}

    # PC sperren (vor der Helligkeit, sonst unerreichbar).
    if re.search(r"\b(sperr\w*|lock)\b", norm) and re.search(r"(pc|computer|rechner|bildschirm|system)", norm):
        return "lock_computer", {}

    # Notiz
    m = re.match(r"^(notiz|notiere|schreib auf|schreibe auf)\s*[:\-]?\s*(.+)$", norm)
    if m:
        return "take_note", {"text": m.group(2).strip()}

    # Helligkeit: nur bei echter Aufforderung. Fragen wie "Warum aendert sich
    # die Helligkeit nicht?" duerfen NIE als "dunkler" gelten. Und "Monitor
    # aus/an", "90 Grad" oder "60 Hz" sind keine Helligkeitsbefehle.
    brightness_word = re.search(
        r"dunkler|dunkel\s*mach|heller|heller\s*mach|helligkeit", norm
    )
    target = re.search(r"(?:auf|prozent)\s*(\d{1,3})\b|\b(\d{1,3})\s*%", norm)
    monitor_word = re.search(r"\bmonitor", norm)
    if not (brightness_word or (monitor_word and target)):
        return None
    if re.search(
        r"\b(aus|an|ausschalten|einschalten|grad|hz|hertz|aufloesung|auflösung|"
        r"resolution|gross|grosser|groesser|klein|kleiner)\b",
        norm,
    ):
        return None
    action = re.search(
        r"\b(mach\w*|setz\w*|stell\w*|schraub\w*|regel\w*|regl\w*|dreh\w*|"
        r"dimme\w*|(?:aender|änder)(?:e|en|st|t)?\b|(?:erhoeh|erhöh)(?:e|en|st|t)?\b|"
        r"senk(?:e|en|st|t)?\b|"
        r"runter|rauf)\b",
        norm,
    )
    direction = re.search(r"\b(heller|dunkler)\b", norm)
    question = re.search(r"\b(warum|wieso|weshalb)\b", norm)
    if question and not action:
        return None
    if not (action or (direction and len(norm.split()) <= 4) or target):
        return None
    level = None
    if target:
        raw = target.group(1) or target.group(2)
        if raw:
            level = max(0, min(100, int(raw)))
    monitor = ""
    if not re.search(r"\b(beide|beiden|alle)\b", norm):
        mon = re.search(r"\bmonitor\s*(\d)\b", norm)
        if mon:
            monitor = mon.group(1)
        else:
            ordinal = re.search(r"\b(erst|zweit|dritt)\w*\s+monitor\b", norm)
            if ordinal:
                monitor = {"erst": "1", "zweit": "2", "dritt": "3"}[ordinal.group(1)]
    args = {"level": level} if level is not None else {
        "delta": -15 if ("dunkler" in norm or "runter" in norm
                         or "niedriger" in norm) else 15}
    if monitor:
        args["monitor"] = monitor
    if level is not None:
        return "set_brightness", args
    return "adjust_brightness", args


def _clean_target(target: str) -> str:
    text = str(target or "").strip().strip("\"'").rstrip(".!?")
    text = _TARGET_FILLERS.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_focus_monitor(text: str) -> Tuple[str, str]:
    """Entfernt eine Bildschirm-Angabe (z.B. 'bei meinem Bildschirm 2')."""
    for pattern, kind in ((_FOCUS_ORDINAL_SCREEN_RE, "ord"),
                          (_FOCUS_NUMBERED_SCREEN_RE, "num")):
        match = pattern.search(text)
        if not match:
            continue
        if kind == "ord":
            word = _normalize(match.group("ord").lower())
            if word.startswith("erst"):
                monitor = "1"
            elif word.startswith("zweit"):
                monitor = "2"
            else:
                monitor = ""
        else:
            word = _normalize(match.group("num").lower())
            monitor = {"1": "1", "2": "2", "eins": "1", "zwei": "2"}.get(word, "")
        cleaned = text[:match.start()] + " " + text[match.end():]
        return cleaned, monitor
    return text, ""


def _clean_focus_title(raw: str) -> str:
    """Macht aus dem Rest nach dem Verb einen sauberen App-/Fensternamen."""
    text = str(raw or "").strip().strip("\"'„“”‚‘’ ")
    text = re.sub(r"\s+", " ", text)
    text = _FOCUS_TITLE_FILLERS_RE.sub(" ", text)
    for _ in range(3):
        before = text
        text = _FOCUS_FENSTER_VON_RE.sub("", text.strip())
        text = _FOCUS_LEADING_ARTICLE_RE.sub("", text.strip())
        text = _FOCUS_TITLE_FILLERS_RE.sub(" ", text)
        text = re.sub(r"\s+", " ", text).strip(" ,;:")
        if text == before:
            break
    text = _FOCUS_FENSTER_SUFFIX_RE.sub("", text)
    text = _FOCUS_LEADING_ARTICLE_RE.sub("", text.strip())
    text = text.strip("\"'„“”‚‘’ .,!?;:")
    return re.sub(r"\s+", " ", text).strip()


def _valid_focus_title(title: str) -> bool:
    """Nur kurze, app-artige Fenstertitel durchlassen (keine Fragen/Inhalte)."""
    text = str(title or "").strip()
    if not text or len(text) > 60:
        return False
    words = text.split()
    if not words or len(words) > 5:
        return False
    low = text.lower()
    if low in _FOCUS_GENERIC_TITLES:
        return False
    if re.match(r"^(?:von|auf|bei|in|an|zu|für|fuer|mit|und|oder|aber)\b", low):
        return False
    if re.search(r"\b(?:von|auf|bei|in|an|zu|für|fuer|mit|und|oder|aber)$", low):
        return False
    if _FOCUS_NON_APP_RE.search(text):
        return False
    if _FOCUS_QUESTION_RE.search(text):
        return False
    if _sentence_like_target(text):
        return False
    return True


_FOCUS_STANDALONE_APPS = {
    "spotify", "brave", "brave browser", "chrome", "google chrome",
    "firefox", "edge", "microsoft edge", "discord", "minecraft",
    "steam", "telegram", "whatsapp", "signal", "vscode",
    "visual studio code", "code", "dolphin", "explorer", "konsole",
    "terminal", "kitty", "alacritty", "rechner", "calculator",
    "settings", "systemeinstellungen", "jarvis", "obs", "obs studio",
    "gimp", "blender", "thunderbird", "dateien", "nautilus", "vlc",
}


def _detect_focus_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """Erkennt 'Hol X in den Vordergrund' / 'zeig Spotify' als focus_window."""
    text = str(user_text or "").strip()
    if not text or len(text) > 180:
        return None
    # Gespraechsfueller am Satzanfang ("Ja, nein, dann hol ...",
    # "Ähm, hol mal ...") duerfen den klaren Befehl nicht verdecken.
    text = re.sub(
        r"^\s*(?:(?:ja|nein|nee|ne|nö|noe|ok(?:ay)?|also|so|und|dann|"
        r"nun|äh|ähm|öhm|hm+|ach|oh|ey|digga|alter|mann|warte)[,\s]+)+",
        "", text, flags=re.I,
    ).strip()
    for pattern in (_FOCUS_POLITE_RE, _FOCUS_DIRECT_RE, _FOCUS_STANDALONE_RE):
        match = pattern.match(text)
        if not match:
            continue
        rest, monitor = _extract_focus_monitor(match.group("rest"))
        title = _clean_focus_title(rest)
        if not _valid_focus_title(title):
            continue
        if pattern is _FOCUS_STANDALONE_RE:
            # "zeig X" ohne Richtungsangabe nur fuer klare App-/Fenster-
            # namen zulassen, nicht fuer "Zeig mir einen Witz".
            key = re.sub(r"[\s_-]+", " ", title.lower()).strip()
            raw = str(match.group("rest") or "")
            window_word = bool(re.search(
                r"\b(?:fenster|window|app|anwendung|programm|browser)\b",
                raw, re.I,
            ))
            if not window_word and key not in _FOCUS_STANDALONE_APPS:
                continue
        args: dict = {"title": title}
        if monitor in ("1", "2"):
            args["monitor"] = monitor
        return "focus_window", args
    return None


def _normalize_play_source(raw: str) -> Optional[str]:
    """Ziel-App/Quelle fuer play_music vereinheitlichen."""
    s = re.sub(r"\s+", " ", str(raw or "").strip().lower())
    s = re.sub(r"^(?:im|in|auf|ueber|\u00fcber|mit|durch)\s+"
               r"(?:dem\s+|der\s+|den\s+)?", "", s).strip()
    if not s:
        return None
    if s in _GENERIC_BROWSER_WORDS:
        return "browser"
    if s in ("spotify", "spotube"):
        return "spotify"
    if s in ("youtube music", "youtubemusic", "yt music", "ytmusic"):
        return "youtubemusic"
    if s in ("youtube", "yt"):
        return "youtube"
    aliases = {
        "brave": "brave", "brave browser": "brave",
        "chrome": "chrome", "google chrome": "chrome",
        "chromium": "chromium",
        "edge": "edge", "microsoft edge": "edge",
        "firefox": "firefox", "firefox browser": "firefox",
        "mozilla": "firefox", "mozilla firefox": "firefox",
        "opera": "opera", "opera browser": "opera",
        "vivaldi": "vivaldi",
    }
    return aliases.get(s)


def _is_generic_browser(raw: str) -> bool:
    s = re.sub(r"\s+", " ", str(raw or "").strip().lower())
    s = re.sub(r"^(?:im|in|auf|ueber|\u00fcber|mit|per)\s+", "", s).strip()
    return s in _GENERIC_BROWSER_WORDS


def _detect_explicit_play(text: str) -> Optional[Tuple[str, dict]]:
    """'Spiele <Song> in Spotify/im Browser/in Brave' -> play_music mit Quelle."""
    match = _PLAY_SOURCE_RE.match(str(text or "").strip())
    if not match:
        return None
    query = _clean_target(match.group("q"))
    source = _normalize_play_source(match.group("src"))
    if not query or not source or query.lower().strip() in _DEICTIC_TARGETS:
        return None
    return "play_music", {"query": query, "source": source}


def explicit_music_source_hint(user_text: str) -> Optional[str]:
    """Explizite Musik-Quelle auch bei unklarem Titel ('Spiele das in Spotify').

    Fuer den Agenten: nennt der Nutzer klar Spotify/Browser, darf das Modell
    keine andere Quelle waehlen - der Titel ('das') kommt aus dem Verlauf.
    """
    text = str(user_text or "").strip()
    if not text:
        return None
    match = _PLAY_SOURCE_RE.match(text)
    if match:
        source = _normalize_play_source(match.group("src"))
        if source:
            return source
    phrase = _EXPLICIT_BROWSER_PHRASE_RE.search(text)
    if phrase and re.search(r"\b(?:spiel\w*|abspiel\w*|play|musik|song|lied|titel)\b",
                            text, re.I):
        src = phrase.group("src")
        return "browser" if _is_generic_browser(src) else _normalize_play_source(src)
    return None

def _detect_explicit_route(text: str) -> Optional[Tuple[str, dict]]:
    """Route mit ausdruecklicher App-Angabe (z.B. '... Route in Brave')."""
    raw = str(text or "").strip()
    if not re.search(r"\broute(?:nplaner)?\b|\bnavigation\b", raw, re.I):
        return None
    dest = ""
    von = ""
    m = re.search(
        r"\broute\s+(?:von\s+(?P<von>.+?)\s+)?"
        r"(?:nach|zu|zum|zur|fuer|f\u00fcr)\s+(?P<dest>.+?)\s*[.!?]?$",
        raw, re.I,
    )
    if m:
        dest = m.group("dest") or ""
        von = m.group("von") or ""
    else:
        m2 = re.search(
            r"(?:^|\s)(?:oeffne|\u00f6ffne|offne|zeig(?:e|st)?|plane|starte)?\s*"
            r"(?:die\s+|den\s+|eine\s+)?"
            r"(?P<dest>[A-Za-z\u00c4\u00d6\u00dc\u00e4\u00f6\u00fc\u00df0-9]"
            r"[\w\u00c4\u00d6\u00dc\u00e4\u00f6\u00fc\u00df .-]{1,60}?)\s*-?\s*"
            r"route(?:nplaner)?\b",
            raw, re.I,
        )
        if m2:
            dest = m2.group("dest") or ""
    if not dest:
        return None
    dest = _EXPLICIT_BROWSER_PHRASE_RE.sub(" ", dest)
    dest = re.sub(
        r"\s+(?:oeffnen|\u00f6ffnen|aufmachen|starten|anzeigen|zeigen)\s*[.!]?$",
        "", dest, flags=re.I,
    )
    dest = _clean_target(dest)
    if not dest:
        return None
    von_clean = _clean_target(von)
    von_low = von_clean.lower()
    if von_low in _GENERIC_BROWSER_WORDS or _normalize_play_source(von_low) in (
            "spotify", "youtube", "youtubemusic", "brave", "chrome", "edge",
            "firefox", "opera", "vivaldi", "chromium"):
        von_clean = ""
    if von_low in ("", "mir", "mich", "hier", "mein standort", "meinen standort",
                   "meinem standort", "mein handy", "handy", "handy-standort",
                   "handy standort", "meine position", "position"):
        von_clean = "mir"
    elif von_low in ("zuhause", "zu hause", "home", "daheim"):
        von_clean = "zuhause"
    return "maps", {"action": "route", "von": von_clean or "mir",
                    "nach": dest}


def _resolve_browser_url(target_text: str) -> Optional[str]:
    """Ziel aus 'X im Browser' in eine URL aufloesen (Adresse, Seite, Suche)."""
    text = str(target_text or "").strip().strip("\"'\u201e\u201c")
    text = re.sub(r"[.!?]+$", "", text).strip()
    text = re.sub(
        r"^(?:(?:die|den|das|der|eine|einen|meine|meinen|mir|bitte|mal)\s+)+",
        "", text, flags=re.I,
    ).strip()
    low = text.lower()
    if not low or low in _DEICTIC_TARGETS:
        return None
    if re.match(r"^(?:https?://|www\.)", low):
        return text if low.startswith(("http://", "https://")) else "https://" + text
    if _WEB_DOMAIN_RE.match(text):
        return "https://" + text
    key = re.sub(r"\s+", " ", low)
    if key in _KNOWN_WEBSITES:
        return _KNOWN_WEBSITES[key]
    for name, url in _KNOWN_WEBSITES.items():
        if key.startswith(name + " ") or key.endswith(" " + name):
            return url
    # Kein bekannter Name: im Browser danach suchen (bleibt im Browser).
    return "https://www.google.com/search?q=" + urllib.parse.quote_plus(text)


def _detect_explicit_browser_open(text: str) -> Optional[Tuple[str, dict]]:
    """Erkennt 'Oeffne <Ziel> im Browser / in Brave' strikt als Browser-Aktion.

    Rueckgabe: ('open_url', {'url': ...}) fuer den Standardbrowser,
    ('browser_control', {'action': 'open_url', 'url': ..., 'title': ...})
    fuer einen ausdruecklich genannten Browser, ('maps', route) fuer die
    Routenplanung oder None (kein klarer Zielwert, z.B. 'Oeffne das im Browser'
    -> das Modell loest 'das' aus dem Gespraechsverlauf auf).
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    phrase = _EXPLICIT_BROWSER_PHRASE_RE.search(raw)
    if not phrase:
        return None
    src_raw = phrase.group("src")
    generic = _is_generic_browser(src_raw)
    route = _detect_explicit_route(raw)
    if route is not None:
        return route
    match = re.match(
        _PREFIX + r"(?:oeffne|\u00f6ffne|offne|starte|open|launch)\s+(?P<t>.+?)\s*[.!]?\s*$",
        raw, re.I,
    )
    if not match:
        match = re.match(
            _PREFIX + r"(?:mach[e]?(?:\s+mal)?)\s+(?P<t>.+?)\s+auf\s*[.!]?\s*$",
            raw, re.I,
        )
    if not match:
        match = re.match(
            _PREFIX + r"(?:zeig(?:e|st)?|zeige|ruf(?:e)?)\s+(?:mir\s+)?"
            r"(?P<t>.+?)\s*[.!]?\s*$",
            raw, re.I,
        )
    if not match:
        inv = re.match(
            _PREFIX + r"(?:kannst\s+du(?:\s+mir)?\s+|w\u00fcrdest\s+du\s+)?"
            r"(?P<t>.+?)\s+(?:oeffnen|\u00f6ffnen|aufmachen|starten|abspielen)"
            r"\s*[.!?]?\s*$",
            raw, re.I,
        )
        if inv and not _sentence_like_target(inv.group("t")):
            match = inv
    if not match:
        return None
    target_raw = match.group("t")
    target = _EXPLICIT_BROWSER_PHRASE_RE.sub(" ", target_raw)
    target = re.sub(
        r"\b(?:bitte|mal|doch|kurz|schnell|eben|einfach|jetzt|mir)\b",
        " ", target, flags=re.I,
    )
    target = re.sub(r"\s+", " ", target).strip(" ,.!?;:")
    low_target = target.lower().strip()
    if not low_target or low_target in _DEICTIC_TARGETS:
        return None
    # Lokale Datei/Ordner bleibt open_path (auch wenn 'im Browser' gesagt).
    if not re.match(r"^(?:https?://|www\.)", low_target) and _WEB_DOMAIN_RE.match(target) is None:
        file_path = _extract_file_path(target)
        if file_path is not None and not re.search(r"\.[a-z]{2,}$", low_target):
            return "open_path", {"path": file_path}
    url = _resolve_browser_url(target)
    if not url:
        return None
    if not generic:
        key = re.sub(r"\s+", " ", src_raw.strip().lower())
        title = _BROWSER_TITLES.get(key, src_raw.strip().title())
        return "browser_control", {"action": "open_url", "url": url, "title": title}
    return "open_url", {"url": url}


def detect_explicit_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """Verbindliche Befehle mit ausdruecklicher Ziel-App (Browser/Spotify).

    Laeuft deterministisch (ohne Modell) und unabhaengig davon, welcher Befehl
    sonst schneller waere. Explizite Angaben wie 'im Browser' oder 'in Spotify'
    werden nie durch eine andere App ersetzt.
    """
    text = str(user_text or "").strip()
    if not text or len(text) > 240:
        return None
    if _CHAIN_WORD_RE.search(text) and len(_ACTION_VERB_RE.findall(text)) >= 2:
        return None
    sentences = [s for s in re.split(r"[.!?]+\s+", text) if s.strip()]
    if len(sentences) >= 2:
        verbs = sum(1 for s in sentences if _ACTION_VERB_RE.search(s))
        if verbs >= 2:
            return None
    play = _detect_explicit_play(text)
    if play is not None:
        return play
    if _EXPLICIT_BROWSER_PHRASE_RE.search(text):
        opened = _detect_explicit_browser_open(text)
        if opened is not None:
            return opened
    return None


def _resolve_open_target(target: str) -> Optional[Tuple[str, dict]]:
    """Macht aus einem Ziel ('chrome', 'youtube.com', 'Ordner PC Optimization') ein Tool."""
    raw = str(target or "").strip().strip("\"'").rstrip(".!?")
    if not raw:
        return None
    lower = raw.lower()
    # Explizite Browser-Angabe im Ziel (z.B. 'google.com im Browser'):
    # nie als App-Namen 'Google.com im Browser' oder 'Google Maps im Browser'
    # missdeuten.
    phrase = _EXPLICIT_BROWSER_PHRASE_RE.search(raw)
    if phrase:
        src_raw = phrase.group("src")
        stripped = _EXPLICIT_BROWSER_PHRASE_RE.sub(" ", raw)
        stripped = _clean_target(stripped)
        if not stripped or stripped.lower() in _DEICTIC_TARGETS:
            return None
        file_path = _extract_file_path(stripped)
        if file_path is not None and not _WEB_DOMAIN_RE.match(stripped):
            if not re.match(r"^(?:https?://|www\.)", stripped.lower()):
                return "open_path", {"path": file_path}
        url = _resolve_browser_url(stripped)
        if not url:
            return None
        if not _is_generic_browser(src_raw):
            key = re.sub(r"\s+", " ", src_raw.strip().lower())
            return "browser_control", {
                "action": "open_url", "url": url,
                "title": _BROWSER_TITLES.get(key, src_raw.strip().title()),
            }
        return "open_url", {"url": url}

    # Route/Navigation im Browser -> maps(route), nicht als App oeffnen.
    route = re.search(
        r"\broute\s+(?:zum|zur|nach|zu)\s+(?P<dest>.+?)"
        r"(?:\s+(?:im|in\s+dem|auf\s+dem|mit\s+dem)\s+(?:browser|brave|chrome|firefox|maps?|karten))?\s*$",
        raw, re.I,
    )
    if route and re.search(r"\broute\b", lower):
        dest = _clean_target(route.group("dest")) or route.group("dest").strip()
        if dest:
            return "maps", {"action": "route", "von": "mir", "nach": dest}

    # Explizite Webadresse zuerst (sonst wuerde 'https://...' wegen '/' als Pfad gelten).
    if re.match(r"^(?:https?://|www\.)", lower):
        url = raw if lower.startswith(("http://", "https://")) else "https://" + raw
        return "open_url", {"url": url}
    if _WEB_DOMAIN_RE.match(raw):
        return "open_url", {"url": "https://" + raw}

    # Lokale Datei/Ordner? "oeffne apple_style.html" ist KEINE Webadresse - sonst
    # landet der Nutzer bei https://apple_style.html und die Datei bleibt zu.
    # Auch 'auf meinem Desktop den Ordner X' wird hier zu einem echten Pfad.
    file_path = _extract_file_path(raw)
    if file_path is not None:
        folder_hit = _folder_word_path(file_path)
        return "open_path", {"path": folder_hit or file_path}

    # Weitere Webadresse (seltene Endungen)?
    if "." in raw and " " not in raw and not lower.endswith(".exe"):
        return "open_url", {"url": "https://" + raw}

    # Bekannte Ordner? ('Oeffne Desktop', 'Mach Downloads auf')
    folder_hit = _folder_word_path(raw)
    if folder_hit:
        return "open_path", {"path": folder_hit}

    if raw and len(raw.split()) <= 6:
        return "open_app", {"name": raw}
    return None


# Multitasking-Satz: Verbindungswort + mindestens 2 Aktionsverben ->
# das ist eine Kette ("oeffne X und schliesse dann Y"), die das
# Sicherheitsnetz NICHT als einzelnen Befehl verschlucken darf.
_ACTION_VERB_RE = re.compile(
    r"\b(?:oeffne|\u00f6ffne|offne|starte|open|launch|spiele|spiel|play|"
    r"schliess\w*|schlie\u00df\w*|beend\w*|close|maximier\w*|minimier\w*|"
    r"pausier\w*|pause|stopp?\w*|anhalten|weiter(?:spielen|laufen)?|"
    r"mach\w*|schick\w*|bring\w*|lade|lies|lese|"
    r"stell\w*|setz\w*|schalt\w*|aktivier\w*|ruf\w*|anrufen|"
    r"erinner\w*|weck\w*)\b",
    re.I,
)
_CHAIN_WORD_RE = re.compile(
    r"\b(?:und|dann|danach|anschliessend|anschlie\u00dfend|im\s+anschluss)\b",
    re.I,
)

# Selbsttest: "pruef dich mal", "laeuft bei dir alles?", "bist du lokal oder
# online?", "irgendwas stimmt nicht mit dir". Das Ergebnis ist ein fertiger
# Bericht, deshalb laeuft der Test ohne Modell-Runde (sofort und verlaesslich).
_SELF_CHECK_RE = re.compile(
    r"\b(?:pruef|ueberpruef|check|teste|diagnose|diagnostizier)\w*"
    r"(?:\s+(?:mal|bitte|kurz|schnell|eben|doch))*\s+"
    r"(?:dich|dir|dich\s+selbst|deine?\s+\w+|ob\s+(?:alles|bei\s+dir|du))\b"
    r"|\blaeuft\s+(?:bei\s+dir\s+)?(?:alles|noch\s+alles)\b"
    r"|\b(?:bist|laufst)\s+du\s+(?:gerade\s+)?(?:lokal|online|im\s+api|ueber\s+die\s+api)\b"
    r"|\bwas\s+(?:stimmt|ist)\s+(?:denn\s+)?(?:mit\s+dir\s+)?(?:nicht|kaputt)\b"
    r"|\b(?:irgendwas|etwas)\s+(?:an\s+dir\s+)?(?:ist|stimmt|passt|funktioniert)\s+"
    r"(?:nicht|nicht\s+mehr|nicht\s+richtig|kaputt)\b"
    r"|\b(?:selbsttest|selbst-check)\b",
    re.I,
)


def detect_self_check(user_text: str) -> bool:
    """True, wenn der Nutzer einen Selbsttest von Jarvis verlangt."""
    text = str(user_text or "").strip()
    if not text or len(text) > 140:
        return False
    return bool(_SELF_CHECK_RE.search(_normalize(text)))


# ---------------------------------------------------------------------------
# Weitere Schnellpfade: Systemlautstaerke, letzte Datei, Timer.
# Nur eindeutige Einzelbefehle; Fragen und Kettensaetze bleiben beim Modell.
_QUESTION_START_RE = re.compile(
    r"^\s*(?:hey\s+)?(?:jarvis[,:\s]+)?(?:bitte\s+)?"
    r"(?:wie|warum|wieso|weshalb|was|wer|wo|wann|welche[rns]?|"
    r"kann\s+man|kannst\s+du|koenntest\s+du|k\u00f6nntest\s+du|"
    r"geht\s+es|gibt\s+es|hast\s+du|bist\s+du|wei\u00dft\s+du|weisst\s+du)\b",
    re.I,
)


def _is_question_sentence(text: str) -> bool:
    """True fuer Fragesaetze (die nie als Befehl gekapert werden duerfen)."""
    return bool(_QUESTION_START_RE.match(str(text or "").strip()))


def _has_action_chain(text: str) -> bool:
    """True bei Kettensaetzen ('Mach X und oeffne Y') - die gehoeren ans Modell."""
    if not _CHAIN_WORD_RE.search(text):
        return False
    for match in _CHAIN_WORD_RE.finditer(text):
        if _ACTION_VERB_RE.search(text[match.end():]):
            return True
    return len(_ACTION_VERB_RE.findall(text)) >= 2


_FILL_WORDS = r"(?:(?:mal|bitte|doch|jetzt|kurz)\s+)*"
_VOLUME_OBJECT = (
    r"(?:(?:den\s+|die\s+|das\s+|mein\w*\s+)?"
    r"(?:ton|sound|audio|lautst(?:ae|\u00e4)?rke|systemlautst(?:ae|\u00e4)?rke))"
)
_SET_VOLUME_RE = re.compile(
    _PREFIX
    + r"(?:(?:mach\w*|stell\w*|setz\w*|dreh\w*|regel\w*|regulier\w*|schraub\w*)\s+"
    + _FILL_WORDS
    + r")?"
    r"(?:(?:die|den|das|meine|meinen|mein)\s+)?"
    r"(?:(?:system\s*)?lautst(?:ae|\u00e4)?rke|volume|tonst(?:ae|\u00e4)?rke|pegel)\s+"
    r"(?:(?:auf|auf\s+ca\.?|auf\s+rund|auf\s+genau|auf\s+bitte)\s+)?"
    r"(?P<vol>\d{1,3})\s*(?:%|prozent)?\s*"
    r"(?:stellen|setzen|machen|drehen|regeln|einstellen|ein|haben)?\s*"
    r"(?:bitte\s*)?[.!]?$",
    re.I,
)
_MUTE_ON_RE = re.compile(
    _PREFIX
    + r"(?:"
    r"sei\s+(?:bitte\s+)?(?:mal\s+)?still"
    r"|"
    r"(?:(?:mach\w*|stell\w*|schalt\w*|setz\w*|dreh\w*)\s+)?"
    + _FILL_WORDS
    + r"(?:(?:" + _VOLUME_OBJECT + r"|alles|es)\s+)?"
    r"(?:stumm(?:schaltung)?|stummschalten|mute|auf\s+stumm)"
    r"(?:\s+(?:an|machen|stellen|setzen|schalten))?"
    r"|"
    r"(?:(?:mach\w*|stell\w*|schalt\w*|setz\w*|dreh\w*)\s+)?"
    + _FILL_WORDS
    + _VOLUME_OBJECT
    + r"\s+(?:aus|ab|abschalten|ausschalten|deaktivieren)"
    r")\s*(?:bitte\s*)?[.!]?$",
    re.I,
)
_MUTE_OFF_RE = re.compile(
    _PREFIX
    + r"(?:"
    r"(?:(?:mach\w*|stell\w*|schalt\w*|setz\w*|dreh\w*)\s+)?"
    + _FILL_WORDS
    + r"(?:wieder\s+)?"
    r"(?:stumm(?:schaltung)?\s*(?:aus|weg|aufheben|beenden|deaktivieren)"
    r"|stummschalten\s*(?:aus|aufheben|beenden|deaktivieren)"
    r"|mute\s*(?:aus|off)|unmute|entstumm\w*|wieder\s+(?:laut|an|ton)"
    r"|(?:ton|sound|audio)\s+wieder\s+an)"
    r"|"
    r"(?:(?:mach\w*|stell\w*|schalt\w*|setz\w*|dreh\w*)\s+)?"
    + _FILL_WORDS
    + _VOLUME_OBJECT
    + r"\s+(?:wieder\s+)?(?:an|ein|einschalten|anschalten)"
    r")\s*(?:bitte\s*)?[.!]?$",
    re.I,
)
_REL_VOLUME_RE = re.compile(
    _PREFIX
    + r"(?:mach\w*|stell\w*|setz\w*|dreh\w*|regel\w*|regulier\w*)\s+"
    + _FILL_WORDS
    + r"(?:(?:die|den|das|es|die\s+lautst(?:ae|\u00e4)?rke|den\s+ton|den\s+sound|"
    r"den\s+pegel|die\s+musik|die\s+wiedergabe)\s+)?"
    r"(?P<dir>lauter|leiser)\s*(?:bitte\s*)?[.!]?$",
    re.I,
)


def _detect_volume_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """Systemlautstaerke setzen/stumm schalten/lauter/leiser (klare Befehle)."""
    text = str(user_text or "").strip()
    if (not text or len(text) > 120 or _is_question_sentence(text)
            or _has_action_chain(text)):
        return None
    match = _SET_VOLUME_RE.match(text)
    if match:
        try:
            volume = int(match.group("vol"))
        except (TypeError, ValueError):
            return None
        if 0 <= volume <= 100:
            return "set_system_volume", {"volume": volume}
        return None
    if _MUTE_ON_RE.match(text):
        return "mute_system", {"muted": "on"}
    if _MUTE_OFF_RE.match(text):
        return "mute_system", {"muted": "off"}
    match = _REL_VOLUME_RE.match(text)
    if match:
        action = ("volume_up" if match.group("dir").lower() == "lauter"
                  else "volume_down")
        return "media_control", {"action": action}
    return None


_LATEST_KINDS = {
    "pdf": ("datei", "pdf"),
    "datei": ("datei", ""),
    "dokument": ("datei", ""),
    "bild": ("datei", "bild"),
    "foto": ("datei", "foto"),
    "screenshot": ("datei", "screenshot"),
    "bildschirmfoto": ("datei", "screenshot"),
    "clip": ("datei", "clip"),
    "video": ("datei", "video"),
    "musik": ("datei", "musik"),
    "audio": ("datei", "audio"),
    "text": ("datei", "text"),
    "textdatei": ("datei", "text"),
    "zip": ("datei", "zip"),
    "archiv": ("datei", "zip"),
    "code": ("datei", "code"),
    "quellcode": ("datei", "code"),
    "ordner": ("ordner", ""),
}
_LATEST_RE = re.compile(
    _PREFIX
    +     r"(?:suche|such|finde|zeig(?:e)?(?:\s+mir)?|gib\s+mir|hol(?:e)?|nimm|"
    r"oeffne|\u00f6ffne|offne)\s+(?:mir\s+)?"
    r"(?:(?:bitte|mal|doch)\s+)*"
    r"(?:(?:meine|meinen|mein|meinem|meiner|die|den|das|der|dem)\s+)?"
    r"(?:aller)?(?:letzte[nmrs]?|neueste[nmrs]?|aktuellste[nmrs]?)\s+"
    r"(?P<kind>" + "|".join(sorted(_LATEST_KINDS, key=len, reverse=True)) + r")"
    r"(?:[-\s]+(?:datei|dokument))?"
    r"(?:\s+(?:bitte|mal|doch))?\s*[.!]?$",
    re.I,
)


def _detect_latest_item_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """'Suche/Oeffne meine letzte PDF' -> get_latest_item (ohne LLM)."""
    text = str(user_text or "").strip()
    if (not text or len(text) > 140 or _is_question_sentence(text)
            or _has_action_chain(text)):
        return None
    match = _LATEST_RE.match(text)
    if not match:
        return None
    item_type, category = _LATEST_KINDS[match.group("kind").lower()]
    args: dict = {"item_type": item_type}
    if category:
        args["category"] = category
    return "get_latest_item", args


_TIMER_IMPERATIVE_RE = re.compile(
    _PREFIX
    + r"(?:"
    r"(?:(?:stell\w*|setz\w*|starte?\w*|mach\w*|hab\w*|brauch\w*)\s+)?"
    r"(?:(?:mir|uns|bitte|mal|doch|kurz)\s+)*"
    r"(?:(?:einen?|eine[mn]?|den|die|das|mein\w*)\s+)?"
    r"(?:timer|wecker|alarm|erinnerung|countdown|stoppuhr)\b"
    r"|"
    r"(?:erinnere?|erinnern)\s+(?:mich|uns)\b"
    r"|"
    r"weck\w*\s+(?:mich|uns)\b"
    r")",
    re.I,
)
_DURATION_TOKEN_RE = re.compile(
    r"(?<![\w.])(\d+(?:[.,]\d+)?)\s*"
    r"(stunden?|std\.?|h\b|hr\b|hours?\b|"
    r"minuten?|min\.?|mins?\b|"
    r"sekunden?|sek\.?|sec\.?|s\b|seconds?\b)",
    re.I,
)


def detect_timer_command(user_text: str) -> Optional[Tuple[int, str]]:
    """Erkennt Timer/Erinnerungen mit Dauer -> (sekunden, notiz) oder None.

    Fuer getippte, Web-, Telegram- und Sprach-Eingaben. Bewusst streng:
    Fragen, Kettensaetze und unklare Angaben bleiben beim Modell.
    """
    text = str(user_text or "").strip()
    if not text or len(text) > 120:
        return None
    if not _TIMER_IMPERATIVE_RE.match(text):
        return None
    if _is_question_sentence(text) or _has_action_chain(text):
        return None
    if ";" in text or re.search(r"\b(?:nicht|kein\w*)\b", text, re.I):
        return None
    matches = list(_DURATION_TOKEN_RE.finditer(text))
    if not matches:
        return None
    prefix = text[:matches[0].start()]
    if re.search(
        r"\b(?:laeuft|l\u00e4uft|ist|war|hat|hatte|endet|klingelt|bleibt|"
        r"dauert|noch)\b",
        prefix, re.I,
    ):
        return None
    tail = text[matches[-1].end():]
    if _ACTION_VERB_RE.search(tail):
        return None
    seconds = 0.0
    for match in matches:
        try:
            amount = float(match.group(1).replace(",", "."))
        except ValueError:
            return None
        unit = match.group(2).lower().rstrip(".")
        if unit.startswith(("stunde", "std", "h")):
            seconds += amount * 3600
        elif unit.startswith(("minute", "min")):
            seconds += amount * 60
        else:
            seconds += amount
    total = int(round(seconds))
    if total < 5 or total > 12 * 3600:
        return None
    rest = text
    for match in reversed(matches):
        rest = rest[:match.start()] + " " + rest[match.end():]
    rest = re.sub(_PREFIX, "", rest, flags=re.I)
    rest = re.sub(
        r"\b(?:timer|wecker|alarm|erinnerung|countdown|stoppuhr)\b", " ",
        rest, flags=re.I)
    rest = re.sub(
        r"\b(?:erinnere?|erinnern|weck\w*|stell\w*|setz\w*|starte?n?|mach\w*|"
        r"einen|eine|einem|ein|mich|mir|uns|bitte|mal|doch|kurz)\b",
        " ", rest, flags=re.I)
    for _ in range(4):
        new_rest = re.sub(
            r"^\s*(?:bitte\s+)?(?:(?:an|auf|in|nach|f\u00fcr|fuer|um|dass)\s+|und\s+)",
            " ", rest, flags=re.I)
        if new_rest == rest:
            break
        rest = new_rest
    note = re.sub(r"\s+", " ", rest).strip(" .,;:!?-")
    return total, note[:100]


_CLIP_SECONDS_WORDS = {
    "fuenf": 5, "fünf": 5, "zehn": 10, "fifteen": 15, "fünfzehn": 15,
    "five": 5, "ten": 10, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "two": 2, "three": 3, "four": 4, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "twelve": 12,
    "funfzehn": 15, "zwanzig": 20, "dreissig": 30, "dreißig": 30,
    "vierzig": 40, "fuenfzig": 50, "fünfzig": 50, "sechzig": 60,
    "zwei": 2, "drei": 3, "vier": 4, "sechs": 6, "sieben": 7,
    "acht": 8, "neun": 9, "zwolf": 12, "zwölf": 12,
}
_CLIP_NEGATION_RE = re.compile(
    r"\b(?:nicht|kein|keine|keinen|keinem|net|niemals|never|stop|abbrechen|"
    r"don'?t|do\s+not|not)\b",
    re.I,
)
_CLIP_QUESTION_START_RE = re.compile(
    r"^\s*(?:hey\s+)?(?:jarvis[,\s]+)?(?:bitte\s+)?"
    r"(?:wie|was|warum|wieso|weshalb|wer|wo|wann|welche[rnms]?|kannst|kann|"
    r"koenntest|könntest|soll|sollst|willst|möchtest|moechtest|hast|hat|ist|"
    r"sind|gibt\s+es|darf\s+ich|weiss|weißt|weisst)\b",
    re.I,
)
_CLIP_FILLER_TAIL_RE = re.compile(
    r"(?:\s+(?:mal|bitte|doch|schnell|jetzt|eben|kurz|jetzt\s+mal))*\s*$",
    re.I,
)
_CLIP_ACTION_START_RE = re.compile(
    r"^\s*(?:hey\s+)?(?:jarvis[,\s]+)?(?:i\s+)?(?:bitte\s+)?"
    r"(?:clip|clippe|clipp|klipp|klippe|klipped|clipped|"
    r"mach|mache|erstelle|nimm|speicher|speichere|speichert|save|"
    r"die\s+letzten?)\b",
    re.I,
)
_CLIP_SECONDS_RE = re.compile(
    r"(?:letzten?|letzte|last)\s+(?P<sec>\d{1,4}|[a-zäöüß]+)\s*"
    r"(?:sekunden?|sek\.?|s\b|seconds?)",
    re.I,
)
_CLIP_SIMPLE_RES = [
    # "clip that", "clip it", "clip das", "clippe das", "clipp das",
    # "klipp dat", "clipped", "clipp dat".
    # Englische Sprachvarianten/Verhoerer: "I clipped that", "I clip that",
    # "clipped that", "save that clip".
    re.compile(
        r"^(?:hey[\s,]+)?(?:jarvis[,\s]+)?(?:i\s+)?"
        r"(?:clip|clipped|saved?)\s+(?:that|it|this|the\s+clip|that\s+clip|"
        r"the\s+last\s+clip)"
        r"(?:\s+(?:please|now|for\s+me|bitte|mal))*\s*[.!]?\s*$",
        re.I,
    ),
    # "clip the last 15 seconds" / "save the last 15 seconds".
    re.compile(
        r"^(?:hey[\s,]+)?(?:jarvis[,\s]+)?(?:i\s+)?"
        r"(?:clip|clippe?|save|speicher|speichere)\s+(?:me\s+)?(?:the\s+)?"
        r"(?:last\s+)?(?P<sec>\d{1,4}|[a-z]+)\s*"
        r"(?:seconds?|secs?|sekunden?)\s*(?:(?:as\s+)?(?:a\s+)?clip)?"
        r"(?:\s+(?:please|now|bitte|mal))*\s*[.!]?\s*$",
        re.I,
    ),
    re.compile(
        r"^(?:hey[\s,]+)?(?:jarvis[,\s]+)?(?:bitte\s+)?"
        r"(?:"
        r"clip\s+(?:that|it|this|das|dat|dies|den\s+clip|den\s+augenblick|"
        r"die\s+aufnahme)"
        r"|(?:clippe?|clipp|klipp|klippe|klipped|clipped)\s+"
        r"(?:that|it|this|das|dat|den\s+clip)"
        r"|(?:clipped|klipped|geclippt)"
        r"|(?:mach|mache|erstelle|nimm)\s+(?:mir\s+)?(?:bitte\s+)?(?:mal\s+)?"
        r"(?:einen?\s+)?(?:clip|replay)"
        r"|(?:speicher|speichere|speichert|save)\s+(?:das|dies|den\s+clip)"
        r")"
        r"(?:\s+(?:mal|bitte|doch|schnell|jetzt|eben|kurz))*\s*[.!]?\s*$",
        re.I,
    ),
    # "clip die letzten 30 Sekunden", "clippe die letzten 15 sekunden".
    re.compile(
        r"^(?:hey[\s,]+)?(?:jarvis[,\s]+)?(?:bitte\s+)?"
        r"(?:clip|clippe|clipp|klipp|klippe|mach|mache|erstelle|nimm|"
        r"speicher|speichere|speichert|save)\s+(?:mir\s+)?(?:mal\s+)?"
        r"(?:die\s+|den\s+)?(?:letzten?\s+)?"
        r"(?P<sec>\d{1,4}|[a-zäöüß]+)\s*(?:sekunden?|sek\.?)\s*"
        r"(?:(?:als\s+)?(?:einen?\s+)?clip)?"
        r"(?:\s+(?:mal|bitte|doch|jetzt|schnell))*\s*[.!]?\s*$",
        re.I,
    ),
    # "speicher die letzten 30 Sekunden" / "die letzten 30 Sekunden als Clip".
    re.compile(
        r"^(?:hey[\s,]+)?(?:jarvis[,\s]+)?(?:bitte\s+)?"
        r"(?:speicher|speichere|speichert|save|clip|clippe|nimm|mach|mache)\s+"
        r"(?:mir\s+)?(?:mal\s+)?(?:die\s+|den\s+)?(?:letzten?)\s+"
        r"(?P<sec>\d{1,4}|[a-zäöüß]+)\s*(?:sekunden?|sek\.?)\s*"
        r"(?:(?:als\s+)?(?:einen?\s+)?clip)?\s*[.!]?\s*$",
        re.I,
    ),
    re.compile(
        r"^(?:hey[\s,]+)?(?:jarvis[,\s]+)?(?:bitte\s+)?"
        r"die\s+letzten?\s+(?P<sec>\d{1,4}|[a-zäöüß]+)\s*"
        r"(?:sekunden?|sek\.?)\s*(?:als\s+)?(?:einen?\s+)?clip\s*[.!]?\s*$",
        re.I,
    ),
]


def detect_clip_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """Erkennt 'Hey Jarvis, clip that' u.ae. -> clip(action='save').

    Nur bei eindeutigem Treffer. Fragen, Verneinungen und laengere Saetze
    werden nicht gekapert (dann entscheidet das Modell).
    """
    text = str(user_text or "").strip()
    if not text or len(text) > 160:
        return None
    low = text.lower()
    # Fragen und Verneinungen nie als Clip-Befehl deuten.
    if text.rstrip().endswith("?") or _CLIP_QUESTION_START_RE.match(low):
        return None
    if _is_question_sentence(text):
        return None
    if _CLIP_NEGATION_RE.search(low):
        return None
    if not _CLIP_ACTION_START_RE.match(low):
        return None
    for pattern in _CLIP_SIMPLE_RES:
        match = pattern.match(text)
        if not match:
            continue
        args: dict = {"action": "save"}
        groups = match.groupdict()
        raw_sec = str(groups.get("sec") or "").strip().lower()
        if raw_sec:
            if raw_sec.isdigit():
                sec = int(raw_sec)
            else:
                sec = int(_CLIP_SECONDS_WORDS.get(raw_sec, 0) or 0)
            if sec <= 0:
                continue
            args["seconds"] = sec
        elif _CLIP_SECONDS_RE.search(low):
            # Sekundenangabe in einer sonst einfachen Formulierung.
            sec_match = _CLIP_SECONDS_RE.search(low)
            raw2 = (sec_match.group("sec") or "").strip().lower()
            sec2 = (int(raw2) if raw2.isdigit()
                    else int(_CLIP_SECONDS_WORDS.get(raw2, 0) or 0))
            if sec2 > 0:
                args["seconds"] = sec2
        return "clip", args
    return None


_DAILY_PROGRAMS_RE = re.compile(
    _PREFIX + r"(?:(?:welche|was\s+fuer)\s+(?:programme|apps|anwendungen|software)\s+"
    r"(?:habe\s+ich|hab\s+ich|sind|haben\s+wir)\s+(?:so\s+)?(?:installiert|drauf)"
    r"|(?:zeige|liste|nenne)(?:\s+mir)?(?:\s+alle)?\s+installierten?\s+"
    r"(?:programme|apps|anwendungen|software))\s*[.!?]?\s*$",
    re.I,
)
_DAILY_FIND_PROGRAM_RE = re.compile(
    _PREFIX + r"(?:ist|habe\s+ich|hab\s+ich)\s+(?P<q>.+?)\s+"
    r"(?:installiert|drauf)\s*[.!?]?\s*$",
    re.I,
)
_DAILY_STORAGE_RE = re.compile(
    _PREFIX + r"(?:wie\s+viel\s+(?:speicher|speicherplatz|festplattenplatz|platz)\s+"
    r"(?:ist\s+)?(?:noch\s+)?(?:frei|verfuegbar|uebrig)"
    r"|wie\s+viel\s+(?:speicher|speicherplatz)\s+(?:habe\s+ich|hab\s+ich)"
    r"(?:\s+noch)?(?:\s+frei)?"
    r"|wie\s+viel\s+platz\s+(?:habe\s+ich|hab\s+ich)(?:\s+noch)?)\s*[.!?]?\s*$",
    re.I,
)


def detect_daily_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """Schnellpfad fuer eindeutige Alltagsfragen (Aufgabe N, ohne LLM).

    Nur klare Faelle: installierte Programme auflisten, 'ist X installiert',
    'wie viel Speicher ist frei'. Alles andere bleibt beim Modell.
    """
    text = str(user_text or "").strip()
    if not text or len(text) > 160:
        return None
    norm, idxmap = _normalize_map(text)
    if _DAILY_PROGRAMS_RE.match(norm):
        return "app", {"action": "list_installed"}
    m = _DAILY_FIND_PROGRAM_RE.match(norm)
    if m:
        q = _original_slice(text, idxmap, *m.span("q")).strip().strip("\"'")
        if q and len(q) <= 60 and not re.search(r"\b(?:nicht|kein|keine|keinen)\b", q, re.I):
            return "app", {"action": "find_installed", "query": q}
    if _DAILY_STORAGE_RE.match(norm):
        return "system", {"action": "storage"}
    return None


def detect_fast_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """Schnellpfad fuer getippte/Web-/Telegram-Befehle (ohne LLM).

    Deckt Systemlautstaerke, Medien-Steuerung, aktives Fenster (max/min)
    und 'letzte Datei' ab. Fragen und Kettensaetze bleiben beim Modell.
    """
    text = str(user_text or "").strip()
    if not text or len(text) > 200:
        return None
    if _has_action_chain(text):
        return None
    clip_cmd = detect_clip_command(text)
    if clip_cmd is not None:
        return clip_cmd
    daily_cmd = detect_daily_command(text)
    if daily_cmd is not None:
        return daily_cmd
    if _is_question_sentence(text):
        return None
    volume = _detect_volume_command(text)
    if volume is not None:
        return volume
    latest = _detect_latest_item_command(text)
    if latest is not None:
        return latest
    media_window = _detect_media_or_window(text)
    if (media_window is not None
            and media_window[0] in ("media_control", "window_control")):
        return media_window
    # "Starte Spotify": klar benannte Einzel-App -> open_app statt media_control.
    start_match = re.match(
        _PREFIX + r"starte\s+(?P<app>.+?)\s*[.!]?$", text, re.I)
    if start_match:
        app = start_match.group("app").strip()
        if (app and len(app.split()) <= 3
                and not re.search(
                    r"\b(?:die|der|das|den|dem|einen?|eine|musik|wiedergabe|"
                    r"song|timer|wecker|alarm|uhr|computer|pc|rechner|fokus|"
                    r"app|anwendung|programm|spiel)\b",
                    app, re.I)):
            try:
                opened = detect_command(text)
            except Exception:
                opened = None
            if opened is not None and opened[0] == "open_app":
                return opened
    return None


_MAPS_POI_RE = re.compile(
    r"(?i)\b(edeka|rewe|aldi|lidl|kaufland|netto|penny|supermarkt|apotheke|"
    r"b(?:ä|ae)cker(?:ei)?|tankstelle|restaurant|arzt|krankenhaus|sparkasse|"
    r"volksbank|friseur|rossmann|mcdonalds|burger\s*king|kfc|pizzeria|imbiss|"
    r"caf(?:e|é)|dm)\b"
)


def _detect_maps_command(text: str) -> Optional[Tuple[str, dict]]:
    """'Wie komme ich zum naechsten Supermarkt?' -> maps(action='nearby')."""
    raw = str(text or "").strip()
    if not raw or len(raw) > 180:
        return None
    low = _normalize(raw.lower())
    asks_where = re.search(
        r"\b(?:wie\s+komme\s+ich|wie\s+komm\s+ich|wo\s+(?:ist|liegt|"
        r"gibt(?:'s| es)?|finde\s+ich)|finde\s+(?:mir\s+)?|suche\s+(?:mir\s+)?)\b",
        low,
    )
    if not asks_where:
        return None
    poi = _MAPS_POI_RE.search(raw)
    nearby_hint = re.search(
        r"\b(?:n(?:ä|ae)chst\w*|in\s+der\s+n(?:ä|ae)he|nahe|umkreis|hier|"
        r"in\s+meiner\s+n(?:ä|ae)he)\b",
        low,
    )
    if poi and (nearby_hint or re.search(r"\bwo\s+(?:ist|liegt|gibt)", low)):
        return "maps", {"action": "nearby", "was": poi.group(1), "wo": "mir"}
    route = re.search(
        r"\bwie\s+komme\s+ich\s+(?:zum|zur|zu|nach)\s+(?P<dest>.+?)\s*[.!?]*\s*$",
        raw, re.I,
    )
    if route:
        dest = _clean_target(route.group("dest"))
        if dest:
            # "Wie komme ich zum naechsten Bahnhof?" ist eine Umkreissuche und
            # keine Route zu einem Ziel namens "naechsten Bahnhof".
            nearby_dest = re.match(
                r"^(?:(?:dem|der|den|einem|einer)\s+)?"
                r"n(?:ä|ae)chst\w*\s+(?P<was>.+)$", dest, re.I)
            if nearby_dest:
                was = _clean_target(nearby_dest.group("was"))
                if was:
                    return "maps", {"action": "nearby", "was": was,
                                    "wo": "mir"}
            return "maps", {"action": "route", "von": "mir", "nach": dest}
    return None


def detect_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """Erkennt Aktions-Befehle; gibt (tool_name, arguments) oder None zurueck."""
    text = str(user_text or "").strip()
    if not text or len(text) > 240:
        return None
    # Mehraktions-Saetze dem LLM ueberlassen (Multitasking-Kette).
    if _CHAIN_WORD_RE.search(text) and len(_ACTION_VERB_RE.findall(text)) >= 2:
        return None
    # Auch zwei getrennte Saetze mit je einem Aktionsverb sind eine Kette und
    # duerfen NICHT als ein einzelner Befehl mit Riesentitel gelten.
    sentences = [s for s in re.split(r"[.!?]+\s+", text) if s.strip()]
    if len(sentences) >= 2:
        verbs = sum(1 for s in sentences if _ACTION_VERB_RE.search(s))
        if verbs >= 2:
            return None
    # Selbsttest vor dem Frage-Guard ('was stimmt nicht mit dir' ist eine
    # Frage, aber ein klarer Auftrag).
    if detect_self_check(text):
        return "self_check", {}

    # Karten-/Ortsfragen wie 'Wie komme ich zum naechsten Supermarkt?'
    # laufen deterministisch ueber maps (action='nearby').
    maps_command = _detect_maps_command(text)
    if maps_command is not None:
        return maps_command

    # Clip-Ausloeser ('Hey Jarvis, clip that') vor Frage-Guard und Medien.
    clip_cmd = detect_clip_command(text)
    if clip_cmd is not None:
        return clip_cmd

    # Aufgabe N: eindeutige Alltagsfragen (installierte Programme, Speicher).
    daily_cmd = detect_daily_command(text)
    if daily_cmd is not None:
        return daily_cmd

    # Einfache Alltags-Befehle (laufen vor dem Frage-Guard, da manche mit
    # 'wie'/'was' beginnen, aber trotzdem Befehle sind).
    simple = _detect_simple(text)
    if simple is not None:
        return simple

    # Fragen sind keine Befehle.
    if re.match(r"^\s*(wie|warum|was|wer|wo|wann|welche[rns]?|kann man|geht es)\b", text, re.I):
        return None

    # Systemlautstaerke und 'letzte Datei' vor Medien/Fenster pruefen
    # (z.B. darf 'Oeffne die letzte PDF' nie als open_app('letzte PDF') enden).
    volume = _detect_volume_command(text)
    if volume is not None:
        return volume
    latest = _detect_latest_item_command(text)
    if latest is not None:
        return latest

    # Medien-/Fenster-Befehle zuerst (z.B. 'spiele weiter' ist kein Song!).
    media_window = _detect_media_or_window(text)
    if media_window is not None:
        return media_window

    # Explizite Ziel-App/Quelle hat Vorrang vor jeder anderen Deutung:
    # 'Oeffne X im Browser', 'Spiele Y in Spotify', 'Route ... in Brave'.
    explicit = detect_explicit_command(text)
    if explicit is not None:
        return explicit

    # Fenster in den Vordergrund holen (vor open_app, damit Jarvis nicht
    # erst den Browser starten oder suchen will).
    focus_command = _detect_focus_command(text)
    if focus_command is not None:
        return focus_command

    match = _PLAY_SOURCE_RE.match(text)
    if match:
        q = _clean_target(match.group("q"))
        src = _normalize_play_source(match.group("src"))
        if (q and src and q.lower().strip() not in _DEICTIC_TARGETS):
            return "play_music", {"query": q, "source": src}
        # Quelle genannt, Titel aber unklar ('Spiele das in Spotify'):
        # das Modell loest 'das' aus dem Verlauf auf - nicht als Songnamen
        # 'in Spotify' oder App-Aufruf missdeuten.
        return None
    match = _PLAY_RE.match(text)
    if match:
        target = _clean_target(match.group("target"))
        if target:
            return "play_music", {"query": target}

    match = _SCREEN_RE.match(text)
    if match:
        return "read_screen", {}

    match = _SHOT_RE.match(text)
    if match:
        return "screenshot", {}

    match = _MAX_RE.match(text)
    if match:
        t = _clean_target(match.group("t"))
        if t:
            return "maximize_window", {"title": t}

    match = _MIN_RE.match(text)
    if match:
        t = _clean_target(match.group("t"))
        if t:
            return "minimize_window", {"title": t}

    match = _CLOSEWIN_RE.match(text)
    if match:
        if re.search(r"\btab\b", text, re.I):
            return "browser_control", {"action": "close_tab"}
        t = _clean_target(match.group("t"))
        if t and len(t.split()) <= 4:
            return "close_window", {"title": t}

    match = _CLOSE_RE.match(text)
    if match:
        target = _clean_target(match.group("target"))
        if target and len(target.split()) <= 4:
            return "close_app", {"name": target}

    target = None
    match = _OPEN_RE.match(text) or _AUF_RE.match(text)
    if match:
        target = _clean_target(match.group("target"))
        if target:
            return _resolve_open_target(target)

    match = _INVERTED_RE.match(text)
    if match:
        target = _clean_target(match.group("target"))
        verb = match.group("verb").lower()
        if target and not _sentence_like_target(target):
            if verb == "abspielen":
                return "play_music", {"query": target}
            return _resolve_open_target(target)
    return None


# ---------------------------------------------------------------------------
# Dateisuche: klare lokale Befehle ohne LLM ausfuehren (spart eine komplette
# Modell-Runde). Bewusst nur lesende Suche/Liste - nichts wird veraendert.
_FILE_SEARCH_RE = re.compile(
    _PREFIX + r"(?:suche|such|finde)\s+(?:nach\s+)?(?:der\s+|die\s+|das\s+|dem\s+)?"
    r"(?:datei|dateien|ordner|verzeichnis)\s+(?P<q>.+?)\s*[.!?]?\s*$",
    re.I,
)
_FILE_WHERE_RE = re.compile(
    _PREFIX + r"wo\s+(?:ist|liegt|sind|liegen)\s+(?:die\s+|der\s+|das\s+)?"
    r"(?:datei|dateien|ordner)\s+(?P<q>.+?)\s*[.!?]?\s*$",
    re.I,
)
_FILE_ON_PC_RE = re.compile(
    _PREFIX + r"(?:suche|such|finde)\s+(?P<q>.+?)\s+"
    r"(?:auf\s+dem\s+(?:pc|computer|rechner)|im\s+(?:pc|computer))\s*[.!?]?\s*$",
    re.I,
)
_FILE_LIST_RE = re.compile(
    _PREFIX + r"(?:liste|zeige)\s+(?:mir\s+)?(?:alle\s+)?dateien"
    r"(?:\s+(?:in|im|unter)\s+(?P<path>.+?))?\s*[.!?]?\s*$",
    re.I,
)


def detect_file_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """Erkennt 'suche Datei X' / 'liste Dateien in Y' als lokales Tool.

    Gibt (tool_name, arguments) oder None zurueck. Nur fuer klare,
    ungefaehrliche Lese-Befehle - alles andere bleibt beim Modell.
    """
    text = str(user_text or "").strip()
    if not text or len(text) > 160:
        return None
    norm, idxmap = _normalize_map(text)
    m = _FILE_LIST_RE.match(norm)
    if m:
        # Originaltext fuer Umlaute/Grossschreibung zurueckgewinnen (die
        # Normalisierung kann Umlaute verlaengern -> Offset-Map nutzen).
        path = _original_slice(text, idxmap, *m.span("path")).strip().strip("\"'")
        return "list_files", ({"path": path} if path else {})
    for pattern in (_FILE_SEARCH_RE, _FILE_WHERE_RE, _FILE_ON_PC_RE):
        m = pattern.match(norm)
        if not m:
            continue
        q = _original_slice(text, idxmap, *m.span("q")).strip().strip("\"'")
        q = re.sub(r"^(?:alle|die|der|das|den)\s+", "", q, flags=re.I).strip()
        if not q or len(q) < 2:
            continue
        return "search_files", {"query": q}
    return None


_CLOCK_ONLY_RE = re.compile(
    _PREFIX + r"(?:wie\s+sp[a-z]*t|wie\s+viel\s+uhr|uhrzeit|wie\s+spate)"
    r"\s*(?:ist\s+es)?\s*[.!?]?\s*$",
    re.I,
)
_BATTERY_ONLY_RE = re.compile(
    _PREFIX + r"(?:wie\s+viel\s+(?:prozent\s+)?(?:hat\s+)?(?:der\s+)?(?:akku|batterie)"
    r"|akkustand|batteriestand|batterie(?:stand)?)\s*[.!?]?\s*$",
    re.I,
)
_CALC_ONLY_RE = re.compile(
    _PREFIX + r"(?:rechne|berechne|was\s+ist|was\s+ergibt|wie\s+viel\s+ist)\s+"
    r"(?P<expr>[\d\s+\-*/^%().,]+)\s*[?!]?\s*$",
    re.I,
)


def detect_instant_safe(user_text: str) -> Optional[Tuple[str, dict]]:
    """Erkennt wenige, rein lesende Sofort-Befehle (Uhr, Akku, Standort, Rechnen).

    Diese Tools liefern bereits einen fertigen Satz. Der Umweg ueber das
    Modell kostet nur Zeit und kann nichts verbessern - deshalb direkt
    ausfuehren. Bewusst STRENGE Muster: keine Ratemaesserei bei Prosa.
    """
    text = str(user_text or "").strip()
    if not text or len(text) > 120:
        return None
    norm = _normalize(text)
    if _LOCATION_QUERY_RE.match(norm):
        return "maps", {"action": "geocode", "wo": "mir"}
    if _CLOCK_ONLY_RE.match(norm):
        return "get_clock", {}
    if _BATTERY_ONLY_RE.match(norm):
        return "battery_status", {}
    if detect_self_check(text):
        return "self_check", {}
    m = _CALC_ONLY_RE.match(norm)
    if m:
        expr = _original_slice(text, _normalize_map(text)[1], *m.span("expr"))
        expr = expr.replace(",", ".").strip()
        if re.search(r"\d\s*[+\-*/^%]\s*\d", expr):
            return "calculate", {"expression": expr}
    return None


# ---------------------------------------------------------------------------
# Gedaechtnis-Befehle (sicheres Netz, damit 'Merke dir ...' IMMER gespeichert wird)
_MEMORY_PREFIX = re.compile(
    r"^\s*(?:(?:hey|ey|äh|ähm|öhm|ja|nein|also|so|und|dann|ok(?:ay)?)[,\s]+)*"
    r"(?:jarvis[,:\s]+)?(?:bitte\s+)?"
    r"(?:\bmerke?\b(?:\s+(?:dir|das))?\s*"
    r"|\berinnere\s+dich\s+(?:daran,\s+dass|an)\s*"
    r"|\bnotier(?:e)?\b(?:\s+dir)?\s*"
    r"|\bbehalte?\b(?:\s+dir)?\s+im\s+kopf\s*"
    r"|\bspeichere?\b(?:\s+dir)?(?:\s+ab)?\s*)"
    r"(?:[,:]?\s*(?:mal|bitte|doch|kurz|eben|einfach))*\s*[:,]?\s*"
    r"(?:dass\s+)?(?P<fact>.+?)\s*[.!]?\s*$",
    re.I,
)
_NAME_RE = re.compile(
    r"(?:mein\s+name\s+ist|mein\s+name\s+sei|ich\s+hei\w*?|ich\s+bin\s+genannt)\s+"
    r"(?P<name>.+?)\s*[.!]?$",
    re.I,
)
_RECALL_RE = re.compile(
    r"^\s*(?:was\s+wei\w*?t\s+du\s+(?:noch\s+)?ueber\s+(?:mich|mein(?:en|e)?)|"
    r"wei\w*?t\s+du\s+noch|erinnerst\s+du\s+dich|kennst\s+du\s+mich\s+noch|"
    r"was\s+habe\s+ich\s+dir\s+(?:gesagt|erzaehlt))\b",
    re.I,
)
_STOPWORDS = {
    "ich", "du", "er", "sie", "es", "wir", "mir", "dir", "mich", "dich", "uns",
    "bin", "bist", "ist", "sind", "sein", "war", "waren", "hat", "habe", "hast",
    "hatte", "hatten", "ein", "eine", "einen", "einem", "einer", "der", "die",
    "das", "den", "dem", "des", "mein", "meine", "meinem", "meinen", "meiner",
    "auch", "sehr", "wenig", "viel", "mit", "ohne", "und", "oder", "einem",
    "guten", "guter", "gute", "gross", "groß", "klein", "einen",
}


def _derive_subject(fact: str) -> str:
    words = re.findall(r"[A-Za-zÄÖÜäöüß0-9]+", fact)
    cand = [w.lower() for w in words if w.lower() not in _STOPWORDS and len(w) > 1]
    if not cand:
        return "notiz"
    return cand[-1]


_UMLAUT_MAP = {"ß": "ss", "ä": "ae", "ö": "oe", "ü": "ue",
               "Ä": "Ae", "Ö": "Oe", "Ü": "Ue"}


def _normalize(text: str) -> str:
    """Bereitet den Text fuers Matching auf: Umlaute/ß -> ASCII (nur fuers Matching)."""
    return "".join(_UMLAUT_MAP.get(ch, ch) for ch in text)


def _normalize_map(text: str) -> Tuple[str, List[int]]:
    """Wie _normalize, aber mit Offset-Map norm-Pos -> Original-Pos.

    Umlaut-Ersetzungen aendern die Laenge (a -> ae, ß -> ss); ohne Map
    wuerden aus norm extrahierte Stellen im Original daneben liegen.
    """
    out: List[str] = []
    idx: List[int] = []
    for i, ch in enumerate(text):
        repl = _UMLAUT_MAP.get(ch)
        if repl is None:
            out.append(ch)
            idx.append(i)
        else:
            for c in repl:
                out.append(c)
                idx.append(i)
    return "".join(out), idx


def _original_slice(text: str, idx: List[int], start: int, end: int) -> str:
    """Liefert den Originaltext fuer den normalisierten Span [start, end)."""
    if not idx or start >= end:
        return ""
    s = idx[min(max(start, 0), len(idx) - 1)]
    e = idx[min(max(end - 1, 0), len(idx) - 1)]
    return text[s:e + 1]


def detect_memory_command(user_text: str):
    """Erkennt Gedaechtnis-Befehle; gibt (tool, args) oder None zurueck.

    'Merke dir ...' / 'Mein Name ist ...' -> remember
    'Weisst du noch ...' -> recall
    """
    text = str(user_text or "").strip()
    if not text or len(text) > 200:
        return None
    norm, idxmap = _normalize_map(text)

    name_match = _NAME_RE.search(norm)
    if name_match:
        # Namen aus dem ORIGINAL holen - sonst stünde im Gedaechtnis
        # 'Juergen' statt 'Jürgen'.
        raw_name = _original_slice(text, idxmap, *name_match.span("name"))
        return "remember", {
            "subject": "Name",
            "detail": raw_name.strip().strip("\"'"),
        }

    mem_match = _MEMORY_PREFIX.match(norm)
    if mem_match:
        raw_fact = _original_slice(text, idxmap, *mem_match.span("fact"))
        fact = raw_fact.strip().strip("\"'")
        if len(fact) < 2:
            return None
        return "remember", {"subject": _derive_subject(fact), "detail": fact}

    if _RECALL_RE.search(norm):
        return "recall", {}
    return None
