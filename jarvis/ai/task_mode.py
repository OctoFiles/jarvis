"""Bau-Modus: grosse Aufgaben bekommen Zeit statt einer Kurzantwort.

Jarvis ist auf schnelle Sprachantworten optimiert (1-2 Saetze, wenige
Werkzeuge). Fuer "erstelle mir eine kleine App", "bau die Seite 1 zu 1 nach"
oder "schreib mir die Datei" reicht das nicht: das Modell fasst dann nach
sechs Schritten zusammen und liefert etwas Halbfertiges.

``is_build_task()`` erkennt solche Auftraege; der Agent gibt ihnen mehr
Schritte, mehr Zeit und einen zusaetzlichen Prompt-Block, und die
Statusanzeige zeigt einen Fortschritt in Prozent.
"""
from __future__ import annotations

import re

# Schritte und Zeitbudget im Bau-Modus (mehr als die normalen 6-8 Schritte).
BUILD_MAX_STEPS = 30
BUILD_TIME_BUDGET = 900.0       # Sekunden fuer eine Bau-Runde
BUILD_TRUNCATION_RETRIES = 8    # grosse Dateien brauchen mehrere Anlaeufe

_VERB_RE = re.compile(
    r"\b(?:erstell\w*|erstelle|baue?|bau|programmier\w*|schreibe?|schreib"
    r"|mach(?:e)?\s+mir|design\w*|klon\w*|nachbau\w*|entwickel\w*"
    r"|implementier\w*|zeichne?|erzeuge?)\b",
    re.IGNORECASE,
)

_OBJECT_RE = re.compile(
    r"\b(?:app|anwendung|programm|seite|website|webseite|webauftritt"
    r"|landingpage|landing-page|html|html-datei|css|javascript|projekt"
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
    if _SMALL_RE.search(text) and not _HINT_RE.search(text):
        return False
    has_object = bool(_OBJECT_RE.search(text))
    if not has_object:
        return False
    return bool(_VERB_RE.search(text) or _HINT_RE.search(text))


BUILD_MODE_PROMPT = """

# Bau-Modus (du hast jetzt ZEIT)
Der Nutzer will etwas Groesseres: eine App, eine Seite, eine Datei oder ein
Projekt. Antworte NICHT mit einer Zusammenfassung, solange das nicht fertig ist.
- Ein Werkzeug pro Antwort, dann [TOOL RESULT] abwarten und weitermachen.
- Grosse Dateien in Teilen: write_file fuer den Kopf (ca. 40-60 Zeilen), danach
  append_file fuer jeden weiteren Teil. Niemals den Code als Chattext ausgeben.
- Nach jedem Schreibvorgang mit read_file/list_files pruefen, Fehler sofort
  korrigieren, statt sie zu erwaehnen.
- Details selbst entscheiden (Farben, Abstaende, Struktur), nicht nachfragen.
- Erst wenn alles steht: ein bis zwei Saetze Ergebnis und wo die Dateien liegen.
- Kein "hier ist ein Ansatz" und kein Platzhalter-Code: was geschrieben ist,
  muss vollstaendig sein."""


def build_system_block(enabled: bool) -> str:
    """Zusatz-Block fuer den System-Prompt ("" ausserhalb des Bau-Modus)."""
    return BUILD_MODE_PROMPT if enabled else ""
