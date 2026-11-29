"""Direkte Befehlserkennung als Sicherheitsnetz fuer schwache Modelle.

Wenn das LLM statt eines Tool-Aufrufs nur mit Text antwortet ('Ich kann keine
Apps oeffnen'), erkennt dieses Modul klare Aktions-Befehle selbst und der
Agent fuehrt das passende Tool direkt aus.
"""
from __future__ import annotations

import re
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
    _PREFIX + r"(?:kannst du\s+|koenntest du\s+|würdest du\s+|kannst du mir\s+)?"
    r"(?P<target>.+?)\s+(?P<verb>öffnen|oeffnen|starten|abspielen|aufmachen)\s*[.!]?\s*$",
    re.I,
)
_SCREEN_RE = re.compile(
    _PREFIX + r"(?:lies|lese)\s+(?:mir\s+)?(?:den\s+)?bildschirm\s+(?:vor|ein)\s*[.!]?\s*$", re.I
)
_SHOT_RE = re.compile(
    _PREFIX + r"(?:mach[e]?(?:\s+mal)?|erstelle)\s+(?:ein(?:en)?\s+)?(?:screenshot|bildschirmfoto)\s*[.!]?\s*$",
    re.I,
)

# "Spiele <Song> in/auf <Browser/Spotify>"
_PLAY_SOURCE_RE = re.compile(
    _PREFIX + r"(?:spiele|spiel|play)\s+(?P<q>.+?)\s+"
    r"(?:in|auf)\s+(?P<src>brave|chrome|edge|firefox|opera|vivaldi|spotify|youtube|youtube\s*music)\s*[.!]?\s*$",
    re.I,
)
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

_FOLDER_WORDS = {
    "download": "Downloads",
    "downloads": "Downloads",
    "dokumente": "Documents",
    "bilder": "Pictures",
    "musik": "Music",
    "videos": "Videos",
    "desktop": "Desktop",
}

_TARGET_FILLERS = re.compile(
    r"\b(bitte|mal|jetzt|hier|die|der|das|den|ein|eine|app|anwendung|programm"
    r"|dann|danach|anschliessend|anschlie\u00dfend|noch)\b",
    re.IGNORECASE,
)

# Medien- und Fenster-Befehle: (Regex, tool, action)
_MEDIA_WINDOW_PATTERNS = [
    (re.compile(r"^(?:pausier\w*|pause|pausenmodus)(?:\s+(?:die\s+)?(?:musik|video|wiedergabe|song|spotify))?\s*[.!]?$|^halt\s+(?:mal\s+)?(?:an|den\s+song)\s*[.!]?$", re.I),
     "media_control", "play_pause"),
    (re.compile(r"^(?:mach[e]?(?:\s+mal)?\s+|spiel[e]?\s+)?weiter(?:\s+(?:mit|im)\s+\w+)?(?:\s+(?:mit\s+)?(?:der\s+)?musik)?\s*[.!]?$|^weiter\s*[.!]?$|^spiel[e]?\s+ab\s*[.!]?$|^starte\s+(?:die\s+)?musik\s*[.!]?$", re.I),
     "media_control", "play_pause"),
    (re.compile(r"^(?:ueberspring\w*|überspring\w*|skip\w*)(?:\s+(?:den|dies[esr]?|das)\s+)?(?:titel|song|track|video|lied)?\s*(?:bitte)?\s*[.!]?$|^(?:ein\s+)?(?:titel|song|lied)\s+(?:weiter|vor)\s*[.!]?$|^(?:spiel[e]?\s+)?(?:den\s+|ein(?:en)?\s+)?n(?:ae|a|ä)chste[rs]?\s*(?:titel|song|lied|track|video)?\s*(?:bitte)?\s*[.!]?$", re.I),
     "media_control", "next"),
    (re.compile(r"^mach\w*\s+(?:die\s+)?(?:musik|wiedergabe|song)(?:\s+wieder)?\s+an\s*[.!]?$|^starte\s+(?:die\s+)?(?:musik|spotify)(?:\s+wieder)?\s*[.!]?$", re.I),
     "media_control", "play_pause"),
    (re.compile(r"^(?:ein\s+)?(?:titel|song|lied|track)?\s*zur(?:ueck|ück)(?:\s+(?:zum\s+)?vorherigen\w*)?(?:\s+(?:titel|song|lied|track))?\s*[.!]?$|^vorherig\w*\s*(?:titel|song|lied|track|video)?\s*[.!]?$|^letzter\s+song\s*(?:nochmal)?\s*[.!]?$", re.I),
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


def _detect_media_or_window(text: str) -> Optional[Tuple[str, dict]]:
    cleaned = _clean_target(text)
    seek = _detect_media_seek(cleaned) or _detect_media_seek(text)
    if seek is not None:
        return seek
    for pattern, tool, action in _MEDIA_WINDOW_PATTERNS:
        if pattern.match(cleaned) or pattern.match(str(text or "").strip()):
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
    if re.search(r"\d\s*[+\-*/^%]\s*\d", calc) and len(calc) < 60:
        return "calculate", {"expression": calc}

    # Helligkeit
    if re.search(r"dunkler|dunkel\s*mach|heller|heller\s*mach|helligkeit", norm):
        val = re.search(r"auf\s+(\d+)", norm)
        if "heller" in norm:
            if val:
                return "set_brightness", {"level": int(val.group(1))}
            return "adjust_brightness", {"delta": 15}
        if val:
            return "set_brightness", {"level": int(val.group(1))}
        return "adjust_brightness", {"delta": -15}

    # PC sperren
    if re.search(r"\b(sperr\w*|lock)\b", norm) and re.search(r"(pc|computer|rechner|bildschirm|system)", norm):
        return "lock_computer", {}

    # Notiz
    m = re.match(r"^(notiz|notiere|schreib auf|schreibe auf)\s*[:\-]?\s*(.+)$", norm)
    if m:
        return "take_note", {"text": m.group(2).strip()}
    return None


def _clean_target(target: str) -> str:
    text = str(target or "").strip().strip("\"'").rstrip(".!?")
    text = _TARGET_FILLERS.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _resolve_open_target(target: str) -> Optional[Tuple[str, dict]]:
    """Macht aus einem Ziel ('chrome', 'youtube.com', 'downloads ordner') ein Tool."""
    # Lokale Datei? "oeffne apple_style.html" ist KEINE Webadresse - sonst
    # landet der Nutzer bei https://apple_style.html und die Datei bleibt zu.
    lower = target.lower()
    if (
        re.search(
            r"\.(?:html?|htm|pdf|txt|md|csv|json|py|ps1|bat|mp4|mp3|wav"
            r"|png|jpe?g|gif|docx?|xlsx?|pptx?|zip|rar|7z)$",
            lower,
        )
        or "\\" in target
        or "/" in target
    ):
        return "open_path", {"path": target}

    # Webadresse?
    if "." in target and " " not in target and not target.endswith(".exe"):
        url = target if target.lower().startswith(("http://", "https://")) else "https://" + target
        return "open_url", {"url": url}

    # Bekannte Ordner?
    normalized = target.lower().replace("-", " ").strip()
    for key, sub in _FOLDER_WORDS.items():
        if normalized == key or normalized == f"{key} ordner":
            return "open_path", {"path": f"%USERPROFILE%\\{sub}"}

    if target and len(target.split()) <= 6:
        return "open_app", {"name": target}
    return None


# Multitasking-Satz: Verbindungswort + mindestens 2 Aktionsverben ->
# das ist eine Kette ("oeffne X und schliesse dann Y"), die das
# Sicherheitsnetz NICHT als einzelnen Befehl verschlucken darf.
_ACTION_VERB_RE = re.compile(
    r"\b(?:oeffne|\u00f6ffne|offne|starte|open|launch|spiele|spiel|play|"
    r"schliess\w*|schlie\u00df\w*|beend\w*|close|maximier\w*|minimier\w*|"
    r"lade|lies|lese)\b",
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


def detect_command(user_text: str) -> Optional[Tuple[str, dict]]:
    """Erkennt Aktions-Befehle; gibt (tool_name, arguments) oder None zurueck."""
    text = str(user_text or "").strip()
    if not text or len(text) > 120:
        return None
    # Mehraktions-Saetze dem LLM ueberlassen (Multitasking-Kette).
    if _CHAIN_WORD_RE.search(text) and len(_ACTION_VERB_RE.findall(text)) >= 2:
        return None
    # Selbsttest vor dem Frage-Guard ('was stimmt nicht mit dir' ist eine
    # Frage, aber ein klarer Auftrag).
    if detect_self_check(text):
        return "self_check", {}

    # Einfache Alltags-Befehle (laufen vor dem Frage-Guard, da manche mit
    # 'wie'/'was' beginnen, aber trotzdem Befehle sind).
    simple = _detect_simple(text)
    if simple is not None:
        return simple

    # Fragen sind keine Befehle.
    if re.match(r"^\s*(wie|warum|was|wer|wo|wann|welche[rns]?|kann man|geht es)\b", text, re.I):
        return None

    # Medien-/Fenster-Befehle zuerst (z.B. 'spiele weiter' ist kein Song!).
    media_window = _detect_media_or_window(text)
    if media_window is not None:
        return media_window

    match = _PLAY_SOURCE_RE.match(text)
    if match:
        q = _clean_target(match.group("q"))
        src = match.group("src").lower().replace(" ", "")
        if q:
            return "play_music", {"query": q, "source": src}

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
        if target:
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
    """Erkennt wenige, rein lesende Sofort-Befehle (Uhr, Akku, Rechnen).

    Diese Tools liefern bereits einen fertigen Satz. Der Umweg ueber das
    Modell kostet nur Zeit und kann nichts verbessern - deshalb direkt
    ausfuehren. Bewusst STRENGE Muster: keine Ratemaesserei bei Prosa.
    """
    text = str(user_text or "").strip()
    if not text or len(text) > 80:
        return None
    norm = _normalize(text)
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
    r"^\s*(?:\bmerke?\b\s*(?:(?:dir|das)\s*)?[:,]?\s*"
    r"|\berinnere\s+dich\s+(?:daran,\s+dass|an)\s*[:,]?\s*"
    r"|\bnotiere?\b\s*(?:dir\s*)?[:,]?\s*"
    r"|\bbehalte?\b\s*(?:dir\s*)?im\s+kopf\s*[:,]?\s*"
    r"|\bspeichere?\b\s*(?:dir\s*)?(?:ab\s+)?[:,]?\s*)"
    r"(?P<fact>.+?)\s*[.!]?\s*$",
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
