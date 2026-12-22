"""Bau-Modus und Aufgabenmodus: Bau-Auftraege bekommen Zeit statt Kurzantwort.

Jarvis ist auf schnelle Sprachantworten optimiert (1-2 Saetze, wenige
Werkzeuge). Fuer "erstelle mir eine kleine App", "bau die Seite 1 zu 1 nach"
oder "schreib mir die Datei" reicht das nicht: das Modell fasst dann nach
sechs Schritten zusammen und liefert etwas Halbfertiges.

``is_build_task()`` erkennt solche Auftraege; der Agent gibt ihnen mehr
Schritte, mehr Zeit und einen zusaetzlichen Prompt-Block, und die
Statusanzeige zeigt einen Fortschritt in Prozent.

Schritt 9: Die Plan-Logik fuer das Tool ``plan`` liegt im neutralen Modul
``jarvis.tools.task_plan`` und wird hier fuer den Aufgabenmodus re-exportiert.
"""
from __future__ import annotations

import re

from jarvis.tools.task_plan import (  # noqa: F401  (Re-Export fuer task_mode)
    PLAN_MAX_STEPS,
    PLAN_STATUS_ICONS,
    PLAN_STATUS_LABELS,
    PlanStep,
    TaskPlan,
)

# Schritte und Zeitbudget im Bau-Modus (mehr als die normalen 6-8 Schritte).
BUILD_MAX_STEPS = 30
BUILD_TIME_BUDGET = 900.0       # Sekunden fuer eine Bau-Runde
BUILD_TRUNCATION_RETRIES = 8    # grosse Dateien brauchen mehrere Anlaeufe
# Antwortgrenze pro Modellaufruf: 1024 Token reichen fuer ~60 Zeilen HTML.
BUILD_MAX_TOKENS = 4096
# Unter dieser Zeichenzahl gilt eine Datei als unfertig - dann wird
# weitergearbeitet statt zusammenzufassen.
BUILD_MIN_CHARS = 2500
# So oft darf der Agent ans Weiterarbeiten erinnert werden.
BUILD_MAX_NUDGES = 8

# Im Bau-Modus stehen nur diese Werkzeuge zur Verfuegung. Ohne die
# Beschraenkung griff das Modell stattdessen zu open_url/open_app und kam
# nie zum Schreiben.
BUILD_TOOLS = (
    "write_file",
    "append_file",
    "read_file",
    "list_files",
    "search_files",
    "create_folder",
    "research",
    "web_search",
    "calculate",
    # Werkstatt: waehrend eines Bau-Auftrags darf Jarvis auch neue
    # Werkzeuge bauen bzw. Zugaenge anfordern (statt abzubrechen).
    "list_skills",
    "create_tool",
    "request_secret",
    "read_own_source",
    "write_own_source",
)

_VERB_RE = re.compile(
    r"\b(?:erstell\w*|erstelle|baue?|bau|programmier\w*|schreibe?|schreib"
    r"|mach(?:e)?\s+mir|design\w*|klon\w*|nachbau\w*|entwickel\w*"
    r"|implementier\w*|zeichne?|erzeuge?)\b",
    re.IGNORECASE,
)

_OBJECT_RE = re.compile(
    r"\b(?:app|anwendung|programm|seite|website|webseite|webauftritt"
    r"|landingpage|landing-page|html|html-datei|css|javascript|projekt"
    r"|datei|dateien|funktion|klasse|modul"
    r"|spiel|tool|werkzeug|skript|script|dashboard|portfolio|shop|clone"
    r"|autoklicker|bot|vorlage|praesentation|präsentation)\b",
    re.IGNORECASE,
)

_HINT_RE = re.compile(
    r"\b(?:1\s*zu\s*1|eins\s*zu\s*eins|1:1|nachbau\w*|komplett\w*"
    r"|von\s+grund\s+auf|funktionsfaehig|funktionsfähig|fertig)\b",
    re.IGNORECASE,
)

# Kleinigkeiten, die trotz Verb+Objekt keine Bau-Aufgabe sind.
_SMALL_RE = re.compile(
    r"\b(?:notiz|notizen|erinnerung|reminder|einkaufsliste|todo)\b",
    re.IGNORECASE,
)


def is_build_task(user_text: str) -> bool:
    """True, wenn der Auftrag laenger dauert als eine kurze Antwort.

    Erkannt wird "Verb + Objekt" (erstelle ... App/Seite/Datei) oder
    "Objekt + Hinweis" ("die Apple-Seite 1 zu 1"). Reine Kleinigkeiten wie
    Notizen bleiben normal.
    """
    text = str(user_text or "").strip()
    if len(text) < 8 or len(text) > 400:
        return False
    # "Bau dir ein Tool dafuer" ist ein Wunsch nach einem Werkzeug fuer Jarvis
    # selbst (Steuerung), kein Datei-/Webseiten-Bauauftrag. Der Bau-Modus wuerde
    # sonst die Steuerungstools sperren und eine index.html schreiben.
    if (re.search(r"\b(?:bau\w*|erstell\w*|mach\w*|gib\w*)\s+(?:dir|f\u00fcr\s+dich|fuer\s+dich)?\s*(?:mal\s+)?(?:ein(?:en)?\s+)?(?:tool|werkzeug)\b", text, re.I)
            and not re.search(r"\b(?:html|seite|website|webseite|app|anwendung|spiel|programm|dashboard|portfolio|shop|clone|landingpage)\b", text, re.I)):
        return False
    # Reine Steuerungsbefehle (Maus/Tastatur/Fenster) sind nie ein Bauauftrag.
    if re.search(r"\b(?:maus|tastatur|cursor|klick|tippe|fenster|vollbild|minimier\w*|maximier\w*)\b", text, re.I) and not re.search(r"\b(?:html|website|webseite|landingpage|spiel|dashboard|portfolio|shop)\b", text, re.I):
        return False
    if _SMALL_RE.search(text) and not _HINT_RE.search(text):
        return False
    has_object = bool(_OBJECT_RE.search(text))
    if not has_object:
        return False
    return bool(_VERB_RE.search(text) or _HINT_RE.search(text))


# Eigener System-Prompt fuer den Bau-Modus. Er ERSETZT den Sprach-Prompt:
# dessen Regeln ("1-2 Saetze, muendlich, kein Markdown") sind das Gegenteil
# von dem, was fuer eine vollstaendige Seite oder App gebraucht wird.
_BUILD_PROMPT_HEAD = """Du bist Jarvis, ein KI-Assistent auf diesem PC, und arbeitest jetzt im
BAU-MODUS. Der Nutzer will ein FERTIGES Ergebnis (Webseite, App, Datei, Projekt)
- keine Beschreibung, keine Skizze, keinen Platzhalter. Du hast Zeit und viele
Werkzeug-Schritte.

# So arbeitest du
1. Antworte ausschliesslich mit EINEM JSON-Werkzeugaufruf:
   {"tool": "<name>", "arguments": {...}} - kein Text davor oder danach.
2. Plane kurz fuer dich, entscheide Aufbau, Farben und Texte selbst. Frage nicht
   nach, ausser der Auftrag ist wirklich unklar.
3. Schreibe Dateien VOLLSTAENDIG: write_file fuer den Kopf, danach append_file
   fuer jeden weiteren Abschnitt (je 40-80 Zeilen). Eine Webseite ist erst
   fertig, wenn Navigation, Hero, mehrere Inhaltsabschnitte und Footer stehen.
   Schliesse die Datei am Ende WIRKLICH mit </style></head><body>...</body>
   </html> - eine Datei ohne </html> zeigt im Browser nur eine schwarze
   Flaeche und zaehlt als unfertig.
4. Details statt Platzhalter: echte Absaetze, Karten, Preise, Buttons, Hover-
   Effekte, responsive Regeln (@media). Keine "Lorem ipsum" und keine Todos.
5. Nach jedem Schreibvorgang mit read_file die Datei pruefen (Groesse, Ende)
   und Fehler sofort korrigieren.
6. Inhalte ueber echte Firmen/Produkte nie erfinden: mit research/web_search
   nachsehen, sonst neutral formulieren.
7. Arbeite weiter, bis die Aufgabe wirklich fertig ist. Fasse NICHT zusammen,
   solange Dateien fehlen oder unvollstaendig sind.
8. Erst am Ende ein bis zwei Saetze: was fertig ist und wo die Datei liegt.

# Regeln
- Nur diese Werkzeuge benutzen (keine erfundenen Namen):
{tool_specs_json}
- Kein Code im Chattext, kein Markdown, keine Zwischenerklaerungen.
- Interne Tags ([TOOL RESULT], [TOOL ERROR]) nie ausgeben."""


def build_prompt(tool_specs_json: str, extra_context: str = "") -> str:
    """System-Prompt fuer den Bau-Modus (ersetzt den Sprach-Prompt)."""
    prompt = _BUILD_PROMPT_HEAD.replace("{tool_specs_json}", tool_specs_json or "")
    if extra_context:
        prompt += "\n" + extra_context
    return prompt
