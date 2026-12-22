"""Automatische Recherche vor der Antwort.

Erkennt Wissensfragen (auch ohne ausdrueckliches "recherchiere") und holt
vor dem Modellaufruf selbst Informationen aus serioesen Quellen. Das Ergebnis
wird als interner Kontext mit Quellenangaben in den Verlauf gelegt.
"""
from __future__ import annotations

import datetime
import re
from typing import Tuple

from jarvis.tools import research as research_tool

# Ausdrueckliche Recherche-/Wissenswuensche.
_INFO_REQUEST_RE = re.compile(
    r"\b(?:recherchier\w*|informier\w*|finde\s+heraus|was\s+gibt\s+es\s+zu"
    r"|erz(?:ä|ae)hl(?:e)?\s+mir\s+(?:etwas\s+|mehr\s+|alles\s+)?(?:über|ueber|von)"
    r"|erkl(?:ä|ae)r(?:e|st)?\s+(?:mir\s+)?"
    r"|was\s+wei(?:ß|ss)t\s+du\s+(?:über|ueber|von)"
    r"|was\s+h(?:ä|ae)ltst\s+du\s+von|wie\s+funktioniert|was\s+bedeutet"
    r"|was\s+(?:ist|sind)\s+(?:der\s+|die\s+|das\s+)?(?:unterschied|definition|bedeutung)"
    r"|vergleich\w*|unterschied\w*|definition\b|bedeutung\b|geschichte\b"
    r"|aktuelle?s?\b|nachrichten\b|news\b|stimmt\s+es,?\s+dass)\b",
    re.IGNORECASE,
)

# Fragen, die mit einem Fragewort beginnen oder klar als Frage erkennbar sind.
_QUESTION_START_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,:\s]+)?(?:bitte\s+|mal\s+|sag\s+(?:mir\s+)?|"
    r"kannst\s+du\s+(?:mir\s+)?(?:bitte\s+)?(?:sagen|erkl(?:ä|ae)ren)[,:]?\s+|"
    r"wei(?:ß|ss)t\s+du\s*,?\s*)?"
    r"(?:was|wer|wie|warum|wieso|weshalb|wann|wo|woher|wohin|welche[rmn]?|"
    r"welches|gibt\s+es|kann\s+man|stimmt\s+es|ist\s+es|sind\s+|hat\s+|haben\s+)\b",
    re.IGNORECASE,
)

# Reine Konversation, Selbstfragen, lokale Geraete-/Bildschirmfragen.
_SKIP_RE = re.compile(
    r"\b(?:wie\s+geht(?:\s+es)?\s+(?:dir|ihnen|euch)|wer\s+bist\s+du|was\s+kannst\s+du"
    r"|wie\s+hei(?:ß|ss)t\s+du|wie\s+alt\s+bist\s+du|woher\s+kommst\s+du"
    r"|bist\s+du\s+(?:da|online|eine|ein|wach)|h(?:ö|oe)rst\s+du\s+mich|verstehst\s+du"
    r"|kannst\s+du\s+mich\s+(?:h(?:ö|oe)ren|sehen)|was\s+machst\s+du|was\s+meinst\s+du"
    r"|was\s+denkst\s+du|was\s+h(?:ä|ae)ltst\s+du\s+von|was\s+ist\s+los|alles\s+klar"
    r"|wie\s+l(?:ä|ae)uft|was\s+ist\s+dein|wer\s+hat\s+dich|was\s+h(?:ö|oe)rst\s+du"
    r"|erz(?:ä|ae)hl\s+mir\s+einen\s+witz|kennst\s+du\s+einen\s+witz"
    r"|wie\s+sp(?:ä|ae)t|wie\s+viel\s+uhr|welcher\s+tag|welches\s+datum"
    r"|wie\s+(?:ist|wird)\s+das\s+wetter|was\s+ist\s+auf\s+dem\s+(?:bild|bildschirm)"
    r"|was\s+siehst\s+du|was\s+steht\s+(?:auf|da)|lies\s+(?:mir\s+)?(?:den\s+)?bildschirm"
    r"|was\s+ist\s+das\s+aktive\s+fenster|wie\s+viel\s+(?:festplattenspeicher|speicher|ram|akku)"
    r"|wo\s+bin\s+ich|mein\s+standort|meine\s+position|wie\s+geht\s+es\s+dir)\b",
    re.IGNORECASE,
)

# Lokale Steuerung/Themen: nur recherchieren, wenn ausdruecklich nach Wissen
# gefragt wird. Vermeidet unnoetige Websuchen bei Geraete-Fragen.
_LOCAL_TOPIC_RE = re.compile(
    r"\b(?:lautst(?:ä|ae)rke|helligkeit|wlan|wifi|bluetooth|akku|batterie|uhrzeit"
    r"|standort|bildschirm|screenshot|fenster|datei|dateien|ordner|papierkorb"
    r"|programm|app|spotify|musik|song|timer|erinnerung|nachricht\s+an)\b",
    re.IGNORECASE,
)
_EXPLICIT_INFO_RE = re.compile(
    r"\b(?:recherchier\w*|informier\w*|erkl(?:ä|ae)r|definition|bedeutung"
    r"|unterschied|geschichte|vergleich|warum|wieso|weshalb|was\s+ist|wer\s+(?:ist|war))\b",
    re.IGNORECASE,
)

# Steuerbefehle, die nie eine Wissensrecherche brauchen.
_ACTION_START_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,:\s]+)?(?:bitte\s+|mal\s+)?"
    r"(?:oeffne|(?:ö|oe)ffne|offne|starte|spiele|schlie(?:ß|ss)\w*|beende|mach"
    r"|zeig\w*|hol\w*|stell\w*|setz\w*|schick\w*|schreib\w*|kopier\w*|l(?:ö|oe)sch\w*"
    r"|merk\w*|erinner\w*|pausier\w*|stopp?\w*|leise[r]?|lauter|nimm|leg)\b",
    re.IGNORECASE,
)

_STOPWORDS = frozenset({
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen", "einem",
    "einer", "eines", "und", "oder", "aber", "mit", "von", "vom", "zum", "zur",
    "auf", "aus", "bei", "nach", "fuer", "über", "ueber", "unter", "ist", "sind",
    "war", "waren", "wird", "werden", "wurde", "wurden", "hat", "haben", "kann",
    "kannst", "man", "ich", "du", "er", "sie", "es", "wir", "ihr", "mir", "mich",
    "dir", "dich", "sich", "uns", "euch", "bitte", "mal", "doch", "schon", "noch",
    "auch", "dann", "jetzt", "grad", "gerade", "wie", "was", "wer", "wo", "wann",
    "warum", "wieso", "weshalb", "welche", "welcher", "welches", "gibt", "stimmt",
    "dass", "ob", "wenn", "als", "nur", "mehr", "immer", "wieder", "etwas", "alles",
    "the", "and", "or", "for", "with", "from", "what", "who", "when", "where", "how",
    "why", "is", "are", "was", "were", "does", "do", "a", "an",
})


def _has_content_word(query: str) -> bool:
    tokens = re.findall(r"[A-Za-zÄÖÜäöüß0-9]{3,}", str(query or ""))
    return any(tok.lower() not in _STOPWORDS for tok in tokens)


def needs_research(text: str) -> bool:
    """True, wenn die Anfrage wahrscheinlich externes Wissen braucht."""
    raw = str(text or "").strip()
    if len(raw) < 8 or len(raw) > 500:
        return False
    if "\n" in raw and raw.count("\n") > 2:
        return False
    if _SKIP_RE.search(raw):
        return False
    low = raw.lower()
    if "http://" in low or "https://" in low:
        return False
    has_question = ("?" in raw or bool(_QUESTION_START_RE.search(raw)))
    explicit = bool(_INFO_REQUEST_RE.search(raw))
    if _ACTION_START_RE.search(raw) and not explicit and "?" not in raw:
        return False
    if _LOCAL_TOPIC_RE.search(raw) and not _EXPLICIT_INFO_RE.search(raw):
        return False
    if not (has_question or explicit):
        return False
    query = topic_query(raw)
    return _has_content_word(query)


def topic_query(text: str) -> str:
    """Kurzer, gut suchbarer Begriff aus der Frage."""
    return research_tool.clean_search_query(text)


def research_for_answer(text: str) -> Tuple[bool, str]:
    """Fuehrt die automatische Recherche aus und liefert internen Kontext."""
    original = str(text or "").strip()
    query = topic_query(original) or original
    ok, info = research_tool.reputable_research(
        query, max_results=5, include_excerpts=True
    )
    if not ok or not info.strip():
        return False, info
    today = datetime.date.today().strftime("%d.%m.%Y")
    context = (
        f"[AUTO RESEARCH - automatisch in zuverlaessigen Quellen nachgesehen, Stand {today}]\n"
        f"Frage: {original}\n{info}\n\n"
        "Hinweis: Stuetze deine Antwort auf diese Quellen und nenne ein bis zwei "
        "Quellen mit Namen oder URL. Reichen die Angaben nicht aus, rufe "
        "search(action='research', query=...) fuer eine weitere Suche auf. "
        "Erfinde keine Fakten."
    )
    return True, context
