"""Agent: verbindet LM Studio mit dem kontrollierten Tool-System.

Der Agent laeuft in Hintergrund-Threads (nie im GUI-Thread), fuehrt die
Tool-Schleife aus, holt bei riskanten Aktionen eine Bestaetigung ein und
liefert am Ende eine finale Antwort.
"""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional, Set, Tuple

from PySide6.QtCore import QObject, Signal

from jarvis.ai.command_fallback import (
    detect_command,
    detect_explicit_command,
    detect_fast_command,
    detect_file_command,
    detect_instant_safe,
    detect_memory_command,
    detect_timer_command,
    explicit_music_source_hint,
)
from jarvis.ai.lm_studio_client import (
    LMStudioClient,
    LMStudioError,
    LMStudioRequestCancelled,
)
from jarvis.ai.system_prompt import build_system_prompt, runtime_block
from jarvis.ai.task_mode import (
    BUILD_MAX_NUDGES,
    BUILD_MAX_STEPS,
    BUILD_MAX_TOKENS,
    BUILD_MIN_CHARS,
    BUILD_TIME_BUDGET,
    BUILD_TOOLS,
    BUILD_TRUNCATION_RETRIES,
    is_build_task,
)
from jarvis.ai.thought_parser import split_reasoning
from jarvis.ai.tool_parser import (
    _balanced_objects,
    extract_tool_call,
    extract_tool_calls,
    looks_like_tool_call,
)
from jarvis.tools import ask, auto_research, schedule_tools
from jarvis.tools.registry import REMOTE_SOURCES, ToolRegistry
from jarvis.utils.logger import log


_ORIGIN_BY_SOURCE = {
    "gui": "gui",
    "web": "web",
    "call": "call-stt",
    "telegram": "telegram",
    "satellite": "satellite-stt",
}


def _origin_for(source: str, origin: Optional[str] = None) -> str:
    """Normalisiert die Herkunft einer Nutzer-Nachricht (nie leer)."""
    if isinstance(origin, str) and origin.strip():
        return origin.strip().lower()
    src = str(source or "gui").strip().lower() or "gui"
    return _ORIGIN_BY_SOURCE.get(src, src)


def _internal_message(content: Any, reason: str, **extra: Any) -> Dict[str, Any]:
    """Baut eine interne System-Nachricht mit eigener Markierung.

    Interne Hinweise (Tool-Ergebnisse, Nudges, Fehlerkorrekturen) duerfen nie
    als echte Nutzer-Aeusserung gelten und werden nicht im Gedaechtnis landen.
    """
    msg: Dict[str, Any] = {
        "role": "user",
        "content": content,
        "origin": "internal",
        "internal": True,
        "reason": str(reason or "intern"),
    }
    msg.update(extra)
    return msg




CONFIRM_TIMEOUT_SECONDS = 300
VISION_MARKER = "[VISION_IMAGE] "

# Hinweis an das Modell, wenn seine Antwort mitten im Tool-JSON abbrach.
_TRUNCATION_HINT = (
    "[SYSTEM] Dein letzter Werkzeug-Aufruf war unvollstaendig: die Antwort "
    "endete mitten im JSON (Antwortgrenze erreicht). Es wurde nichts "
    "ausgefuehrt. Schreibe grosse Dateien in Teilen: zuerst write_file mit dem "
    "Dateikopf (hoechstens ~50 Zeilen), danach append_file fuer jeden weiteren "
    "Teil. Antworte JETZT nur mit dem ersten Aufruf, ohne Text davor."
)

# Interne Protokoll-Marker duerfen NIEMALS in sichtbaren Antworten landen.
_ANSWER_TAG_RE = re.compile(
    r"^\s*\[(?:TOOL RESULT|TOOL ERROR|VISION_IMAGE)\][^\n]*(?:\n|$)",
    re.IGNORECASE | re.MULTILINE,
)
_ANSWER_PREFIX_RE = re.compile(
    r"^\s*(?:\[?(?:TOOL RESULT|TOOL ERROR|VISION_IMAGE)\]?\s*[:\-)]*)+",
    re.IGNORECASE,
)
# Nutzer-Korrekturen ("das war falsch", "stimmt nicht", "ich meinte ...").
# Nur dann wird die zuletzt ausgefuehrte Aktion als Lektion gespeichert.
_CORRECTION_RE = re.compile(
    r"\b(?:das\s+(?:ist|war)\s+(?:falsch|quatsch|nicht\s+richtig)"
    r"|(?:das\s+)?stimmt\s+(?:so\s+)?nicht"
    r"|nicht\s+richtig|falsch\s+verstanden|ich\s+meinte"
    r"|war\s+(?:so\s+)?falsch|so\s+nicht|nochmal\s+richtig)\b",
    re.IGNORECASE,
)
# Dauerhafte Nutzer-Regeln (Schritt 11): auch ohne vorherige Tool-Aktion
# werden klare Regelwuensche als bleibende Regel gespeichert.
_RULE_RE = re.compile(
    r"\b(?:ab\s+jetzt|von\s+jetzt\s+an|für\s+immer|fuer\s+immer"
    r"|merke\s+dir(?:\s+als\s+regel)?|(?:neue\s+)?regel\s*:"
    r"|ich\s+will\s+(?:immer|nie(?:mals)?)"
    r"|nenn(?:e)?\s+mich|ich\s+hei(?:ß|ss)e"
    r"|sprich\s+mich\s+immer)\b",
    re.IGNORECASE,
)

# Datei-/Ordner-Erkennung fuer "diese Datei" im Gespraech.
_FILE_ARG_TOOLS = {
    "open_path", "write_file", "append_file", "edit_file", "create_folder",
    "read_file", "get_file_info", "replace_in_file", "move_file",
    "delete_file", "copy_file", "rename_file", "get_latest_item",
    "open_clip_or_screenshot",
}
_FILE_EXT_RE = re.compile(
            r"(?<![A-Za-z0-9_.\-:/])(?:~|/)[^\s\"'`<>|]+"
    r"|\b[A-Za-z0-9_][A-Za-z0-9_.\-]*\.(?:html?|pdf|txt|md|csv|json|py|js|ts|tsx"
    r"|css|xml|ya?ml|ini|cfg|conf|toml|log|bat|ps1|sh|desktop|docx?|xlsx?|pptx?"
    r"|odt|ods|zip|rar|7z|mp4|mp3|wav|png|jpe?g|gif|webp|svg|exe)\b",
    re.IGNORECASE,
)

# Wann eine Antwort als Erfolgsbehauptung fuers Oeffnen/Schreiben gilt.
_OPEN_REQUEST_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,:\s]*)?(?:bitte\s+|mal\s+|jetzt\s+|sofort\s+)*"
    r"(?:(?:kannst|koenntest|k\u00f6nntest|wuerdest|w\u00fcrdest)\s+du\s+(?:mir\s+)?)?"
    r"(?:auf\s+\w+\s+)?(?:die\s+|den\s+|das\s+|diese[rmn]?\s+|mir\s+)?"
    r"(?:oeffne|\u00f6ffne|offne|aufmachen|starte)\b"
    r"|\b(?:kannst|koenntest|k\u00f6nntest|wuerdest|w\u00fcrdest)\s+du\b[^?\n]{0,70}"
    r"\b(?:oeffnen|\u00f6ffnen|aufmachen)\b"
    r"|\b(?:sollst|soll|willst)\b[^?\n]{0,50}\b(?:oeffnen|\u00f6ffnen|aufmachen)\b",
    re.IGNORECASE,
)
_WRITE_REQUEST_RE = re.compile(
    r"^\s*(?:(?:hey\s+)?jarvis[,:\s]*)?(?:bitte\s+|mal\s+|jetzt\s+|sofort\s+)*"
    r"(?:(?:kannst|koenntest|k\u00f6nntest|wuerdest|w\u00fcrdest|sollst|soll)\s+(?:du\s+|mir\s+)?)?"
    r"(?:schreib|erstelle?|anlegen|lege|speicher|ueberschreib|\u00fcberschreib"
    r"|aendere?|\u00e4ndere?|editier)\w*"
    r"|\b(?:sollst|soll)\b[^?\n]{0,40}\b(?:schreiben|erstellen|anlegen|speichern)\b",
    re.IGNORECASE,
)
_NEGATED_CLAIM_RE = re.compile(
    r"\b(?:nicht|nichts|kein(?:e|en|em|er)?|konnte\s+nicht|konnten\s+nicht"
    r"|fehlgeschlagen|fehler|abgelehnt|verweigert|existiert\s+nicht)\b",
    re.IGNORECASE,
)
_OPEN_SUCCESS_CLAIM_RE = re.compile(
    r"\b(?:wurde|worden|ist|sind|habe|hat|haben)\b[^.!?\n]{0,90}"
    r"\bge(?:\u00f6|oe)ffnet\b|\bge(?:\u00f6|oe)ffnet\s*[.!]?$",
    re.IGNORECASE,
)
_WRITE_SUCCESS_CLAIM_RE = re.compile(
    r"\b(?:wurde|worden|ist|sind|habe|hat|haben)\b[^.!?\n]{0,90}"
    r"\b(?:geschrieben|erstellt|angelegt|gespeichert|ueberschrieben|\u00fcberschrieben)\b",
    re.IGNORECASE,
)
_OPEN_TOOLS = frozenset({"open_path", "open_app", "open_url"})
_WRITE_TOOLS = frozenset({"write_file", "append_file", "create_folder", "edit_file"})
# Werkstatt-Werkzeuge: im Bau-Modus (nur lokal) einmal pro Bau-Aufgabe fragen.
_BUILD_WORKSHOP_TOOLS = frozenset({"write_own_source", "create_tool"})
_BUILD_WORKSHOP_NOTE = (
    "\n\nIm Bau-Modus gilt diese Bestaetigung fuer alle Schreibvorgaenge am "
    "eigenen Code und alle neuen Werkzeuge dieser Bau-Aufgabe."
)
_REPEAT_REQUEST_RE = re.compile(
    r"\b(?:wiederhol\w*|nochmal|noch\s+mal|sag\s+das\s+noch|gleiche\s+antwort)\b",
    re.IGNORECASE,
)
_REPEAT_NUDGE = (
    "[SYSTEM] Diese Antwort wiederholt woertlich eine fruehere Antwort und "
    "passt nicht sicher zur aktuellen Frage. Antworte jetzt neu in einem "
    "kurzen, natuerlichen Satz auf die aktuelle Frage. Wiederhole keine "
    "alten Formulierungen und erfinde nichts."
)
# Nur bei demonstrativen Datei-/Ordner-Aussagen ("diese Datei", "sie oeffnen")
# den zuletzt genannten Pfad als Hinweis ergaenzen - nicht bei jedem Tool-Turn.
_LAST_FILE_HINT_RE = re.compile(
    r"\b(?:diese[rmn]?|die|den|das)\s+(?:datei|ordner|verzeichnis)\b"
    r"(?=\s*(?:[.!?,]|$|\b(?:bitte|jetzt|sofort|doch|noch|mal|oeffnen|\u00f6ffnen"
    r"|anzeigen|lesen|anschauen|auf|zu)\b))"
    r"|\b(?:sie|ihn|es)\b[^.!?\n]{0,30}\b(?:oeffnen|\u00f6ffnen|aufmachen|anzeigen|lesen|anschauen)\b",
    re.IGNORECASE,
)

# Hinweise auf Mehrfach-Aufgaben in einem Satz (Multitasking-Kette).
_CHAIN_HINT_RE = re.compile(
    r"\b(?:und\s+(?:dann|danach)|dann|danach|anschliessend|anschlie\u00dfend"
    r"|im\s+anschluss|und\s+(?:oeffne|offne|starte|schliess|schlie\u00df|beende"
    r"|spiel|lade|maximier|minimier|pausier|spul|spring))\b",
    re.IGNORECASE,
)

# Fragen, bei denen sich ein Denkblock lohnt (lokales Modell, Modus "auto").
_REASONING_QUESTION_RE = re.compile(
    r"\b(?:warum|wieso|weshalb|erkl[a\u00e4]r\w*|begr[\u00fc]nd\w*|analysier\w*"
    r"|vergleich\w*|rechne\w*|berechne\w*|mathe\w*|gleichung\w*|r[\u00e4a]tsel\w*"
    r"|logik\w*|plan\w*|strategie\w*|[\u00fc]berleg\w*|nachdenk\w*|denk\w*"
    r"|pr[\u00fc]f\w*|pruef\w*|bewert\w*|nachteil\w*|vorteil\w*|ableit\w*|beweis\w*"
    r"|schlussfolger\w*|zusammenhang\w*)\b",
    re.IGNORECASE,
)


def clean_answer(text: str) -> str:
    """Entfernt interne Tool-Tags aus Modellantworten (fuer Chat + TTS)."""
    cleaned = _ANSWER_TAG_RE.sub("", text or "")
    cleaned = _ANSWER_PREFIX_RE.sub("", cleaned)
    # Uebrig gebliebene Markdown-Codebloecke und rohe Tool-JSON-Aufrufe entfernen.
    cleaned = re.sub(r"```(?:json)?", "", cleaned)
    cleaned = cleaned.replace("```", "")
    # Alle JSON-Tool-Aufrufe entfernen (auch mit verschachtelten Klammern).
    for _start, raw in _balanced_objects(cleaned):
        if '"tool"' in raw.lower():
            cleaned = cleaned.replace(raw, " ")
    return re.sub(r"\s{2,}", " ", cleaned).strip()


def _file_result_answer(text: str, max_items: int = 5) -> str:
    """Macht aus einer Dateiliste eine kurze, sprechbare Antwort.

    Die vollstaendige Liste bleibt in der History; fuer Chat/TTS werden nur
    die ersten Treffer uebernommen - sonst liest Jarvis bei 200 Dateien
    minutenlang Pfade vor.
    """
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        return "(Keine Dateien gefunden.)"
    header = lines[0]
    items = [line[2:].strip() for line in lines[1:] if line.startswith("- ")]
    if not items:
        return header
    shown = items[:max_items]
    m = re.match(r"(\d+)\s+(Treffer|Dateien)", header)
    prefix = f"{m.group(1)} {m.group(2)}" if m else "Gefunden"
    answer = prefix + ": " + "; ".join(shown)
    if len(items) > len(shown):
        answer += f" ... und {len(items) - len(shown)} weitere"
    return answer


# Werkstatt: "dafuer habe ich keine Schnittstelle" ist ab jetzt eine Ausrede.
# Erkennt das Modell trotzdem so eine Antwort, bekommt es einen klaren Auftrag
# (baue es / fordere den Zugang an) statt die Runde damit zu beenden.
_REFUSAL_RE = re.compile(
    r"(keine\s+(?:direkte\s+)?(?:schnittstelle|anbindung|verbindung|integration)"
    r"|keinen?\s+zugriff|keine\s+zugriffsrechte"
    r"|nicht\s+automatisch\s+(?:anlegen|eintragen|erledigen|moeglich|m\u00f6glich)"
    r"|leider\s+nicht\s+(?:m\u00f6glich|moeglich)"
    r"|kann\s+ich\s+(?:dir\s+|das\s+)?(?:leider\s+)?nicht)",
    re.IGNORECASE,
)

# Typische Falsch-Ablehnungen, obwohl die Werkzeuge existieren: "Ich habe keine
# Werkzeuge fuer Maus/Tastatur" usw. Sie duerfen nie als Endantwort stehen.
_TOOL_REFUSAL_RE = re.compile(
    r"(?:keine?\s+(?:direkte\s+)?(?:werkzeuge?|tools?|moeglichkeit|m\u00f6glichkeit|"
    r"kontrolle|steuerung|medien[- ]?steuerung|eingabe[- ]?werkzeuge?|"
    r"berechtigung|rechte|zugriff)\b"
    r"|(?:werkzeug|tool|modul|schnittstelle)\s+(?:steht|ist|gibt|existiert)\s+"
    r"(?:mir\s+)?(?:hier\s+)?(?:nicht|leider\s+nicht)\b"
    r"|\b(?:mir\s+)?fehlen\s+(?:daf\u00fcr\s+|dafuer\s+|dazu\s+)?(?:die\s+|keine\s+)?"
    r"(?:werkzeuge?|tools?|rechte|berechtigungen?|m\u00f6glichkeiten?)\b"
    r"|\bdaf\u00fcr\s+gibt\s+es\s+keine?\s+(?:werkzeuge?|tools?|steuerung|m\u00f6glichkeit)\b"
    r"|(?:nicht|kein)\s+(?:in der lage|\u00fcber\s+(?:ein\s+)?(?:werkzeug|tool))"
    r"|\bnicht\s+(?:direkt\s+)?(?:steuern|kontrollieren|bewegen|bedienen)\b"
    r"|\bkann\s+(?:ich\s+)?(?:deine|ihre|die)\s+(?:maus|tastatur|fenster|browser|video|musik)"
    r"[^.\n]{0,40}\bnicht\b"
    r"|\bbitte\s+.*\bselbst\b"
    r"|\bmuesstest\s+du\s+.*\bselbst\b|\bm\u00fcsstest\s+du\s+.*\bselbst\b"
    r"|\bhabe\s+ich\s+(?:keine|kein)\s+)",
    re.IGNORECASE,
)

_CAPABILITY_RE = re.compile(
    r"\b(kalender|termin|termine|mail|mails|gmail|outlook|google|sheets"
    r"|tabelle|api|schnittstelle|dienst|konto|verbind\w*|integration"
    r"|automatisier\w*|webhook|benachrichtig\w*)\b",
    re.IGNORECASE,
)

# So oft wird eine Ausrede in einer Runde beanstandet (nie endlos).
_CAPABILITY_MAX_NUDGES = 2


def _tool_call_signature(call: Dict[str, Any]) -> Tuple[str, str]:
    """Eindeutige Signatur eines Tool-Aufrufs (Werkzeug + Argumente)."""
    name = str(call.get("tool") or "")
    arguments = call.get("arguments") or {}
    try:
        packed = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
    except Exception:
        packed = str(arguments)
    return (name, packed)


TOOL_RESULT_MAX_CHARS = 2000


def _tool_result_message(
    tag: str, tool_name: str, result_text: str, vision_ok: bool = True
) -> Dict[str, Any]:
    """Baut die Tool-Result-Nachricht; VISION-Marker werden zum Bild.

    Bei einem Vision-Modell (z.B. qwen2.5-vl) enthaelt die Nachricht das
    Screenshot-Bild als Base64-Data-URL, damit das Modell es 'sehen' kann.
    Ohne Vision-Modell (z.B. text-only Free-Tier) wird der Marker durch eine
    einfache Textbeschreibung ersetzt, damit das Modell nicht haengen bleibt.
    """
    prefix = f"{tag} ({tool_name}) "
    if result_text.startswith(VISION_MARKER) and not vision_ok:
        _first, _sep, _rest = result_text.partition("\n")
        suffix = (" (Screenshot angefordert, aber das aktuelle Modell kann "
                  "keine Bilder sehen - Bildbeschreibung/OCR nutzen.)")
        budget = max(0, TOOL_RESULT_MAX_CHARS - len(prefix) - len(suffix))
        return _internal_message(
            f"{prefix}{_rest[:budget]}{suffix}", "tool_result_vision_text")
    if result_text.startswith(VISION_MARKER):
        try:
            first_line, rest = result_text.split("\n", 1)
            image_path = first_line[len(VISION_MARKER):].strip()
            with open(image_path, "rb") as fh:
                b64 = base64.b64encode(fh.read()).decode("ascii")
            text = f"{tag} ({tool_name}) Screenshot ist angehaengt. Auftrag: {rest[:1500]}"
            return _internal_message(
                [
                    {"type": "text", "text": text},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                    },
                ],
                "tool_result_vision_image",
            )
        except Exception:
            log.exception("Vision-Nachricht konnte nicht gebaut werden")
    budget = max(0, TOOL_RESULT_MAX_CHARS - len(prefix))
    return _internal_message(
        f"{prefix}{result_text[:budget]}", "tool_result")


class _StreamGate:
    """Leitet gestreamte Textstuecke nur dann an die UI weiter, wenn sie
    sicher Teil der SICHTBAREN Antwort sind.

    Warum das noetig ist: Das Modell liefert bei einem Tool-Aufruf nur ein
    JSON-Objekt (kein Begleittext) und Denkprozesse stehen in <thinking>.
    Beides darf NICHT als Sprechblase erscheinen. Wir entscheiden anhand der
    ersten sichtbaren Zeichen:

      * beginnt der Text mit '{'/'[' -> Tool-JSON  -> verwerfen
      * beginnt er mit '<thinking'/'[thinking]' -> Denkblock -> verwerfen
      * sonst -> sichtbare Antwort -> ab jetzt alle Stuecke weiterleiten
    """

    def __init__(self, emit) -> None:
        self._emit = emit
        self._buf = ""
        self._mode = None  # None | "text" | "tool" | "think"
        self.active = False

    def feed(self, delta: str) -> None:
        if not delta:
            return
        self._buf += delta
        if self._mode is None:
            stripped = self._buf.lstrip()
            if not stripped:
                return
            if stripped[0] in "{[":
                self._mode = "tool"
                return
            if stripped.startswith("```"):
                # Code-Fence zu Beginn: meist ein JSON-Tool-Aufruf. Nicht
                # streamen - die finale Antwort wird ohnehin gesetzt.
                self._mode = "tool"
                return
            low = stripped[:12].lower()
            if (low.startswith("<thinking") or low.startswith("<reasoning")
                    or low.startswith("<thought") or low.startswith("[thinking]")
                    or low.startswith("[reasoning]")):
                self._mode = "think"
                self._close_think_if_done()
                return
            self._mode = "text"
            self.active = True
            self._emit(self._buf)
            return
        if self._mode == "text":
            self._emit(delta)
        elif self._mode == "think":
            self._close_think_if_done()

    def _close_think_if_done(self) -> None:
        low = self._buf.lower()
        for closing in ("</thinking>", "</reasoning>", "</thought>",
                        "[/thinking]", "[/reasoning]"):
            idx = low.find(closing)
            if idx != -1:
                after = self._buf[idx + len(closing):]
                self._mode = "text"
                if after.strip():
                    self.active = True
                    self._emit(after)
                return


_LOCATION_QUESTION_RE = re.compile(
    r"(?i)(?:"
    r"\bmein(?:en)?\s+standort\b|"
    r"\bmeine(?:n)?\s+position\b|"
    r"\bmein(?:en)?\s+(?:aktuellen\s+)?ort\b|"
    r"\bwo\s+bin\s+ich\b|"
    r"\bwo\s+befinde\s+ich\s+mich\b|"
    r"\bwo\s+halte\s+ich\s+mich\s+auf\b|"
    r"\bwo\s+ist\s+(?:mein(?:er)?\s+)?standort\b|"
    r"\bwo\s+ist\s+mein\s+handy\b|"
    r"\bhandy[\s-]?standort\b|"
    r"\b(?:aktueller|aktuellen)\s+standort\b|"
    r"\bstandort\s+(?:von\s+mir|abfragen|sagen|nennen|pruefen)\b"
    r")"
)
_POI_NEARBY_RE = re.compile(
    r"(?i)\b(edeka|rewe|aldi|lidl|kaufland|netto|penny|supermarkt|apotheke|"
    r"b(?:ä|ae)cker(?:ei)?|tankstelle|restaurant|arzt|krankenhaus|sparkasse|"
    r"volksbank|friseur|rossmann|mcdonalds|burger\s*king|kfc|pizzeria|imbiss|"
    r"caf(?:e|é)|dm)\b"
)
_NEARBY_HINT_RE = re.compile(
    r"(?i)(?:\bin\s+der\s+n(?:ä|ae)he\b|\bnahe\b|\bn(?:ä|ae)chst(?:e|en|er|es)?\b|"
    r"\bwo\s+(?:ist|liegt|gibt(?:'s| es)?)\b|\bfinde\b|\bsuche\b|"
    r"\bin\s+meiner\s+n(?:ä|ae)he\b)"
)
_OPENISH_TOOLS = {
    "open_path", "open_app", "list_files", "search_files", "open_url",
    "web_search", "research",
}

_GROUP_CANONICAL_CACHE: Optional[Tuple[Dict[str, Dict[str, str]],
                                      Dict[str, str], Set[str]]] = None


def _group_canonical_maps():
    """(Gruppe -> Action -> alter Name, Gruppe -> dynamischer Altname, Gruppen)."""
    global _GROUP_CANONICAL_CACHE
    if _GROUP_CANONICAL_CACHE is not None:
        return _GROUP_CANONICAL_CACHE
    by_action: Dict[str, Dict[str, str]] = {}
    dynamic: Dict[str, str] = {}
    groups: Set[str] = set()
    try:
        from jarvis.tools.registry import (
            TOOL_GROUP_ALIASES,
            TOOL_GROUP_DYNAMIC_ALIASES,
        )
        for old, (group, action) in TOOL_GROUP_ALIASES.items():
            g = str(group or "").strip().lower()
            a = str(action or "").strip().lower()
            o = str(old or "").strip().lower()
            if not (g and a and o):
                continue
            groups.add(g)
            by_action.setdefault(g, {}).setdefault(a, o)
        for old, group in TOOL_GROUP_DYNAMIC_ALIASES.items():
            g = str(group or "").strip().lower()
            o = str(old or "").strip().lower()
            if g and o:
                groups.add(g)
                dynamic[g] = o
    except Exception:
        pass
    _GROUP_CANONICAL_CACHE = (by_action, dynamic, groups)
    return _GROUP_CANONICAL_CACHE


def _canonical_tool_name(name: Any, arguments: Any = None) -> str:
    """Kanonischer alter Werkzeugname fuer Gruppen- und Altaufrufe.

    Wird fuer Erfolgs-Wache, Bau-Fortschritt und Dateipfad-Erkennung genutzt;
    die Ausfuehrung selbst bleibt beim urspruenglichen Namen (Gruppe bleibt
    Gruppe fuer Anzeige/Lern-Schleife).
    """
    raw = str(name or "").strip()
    if not raw:
        return raw
    low = raw.lower()
    by_action, dynamic, groups = _group_canonical_maps()
    if low in groups:
        args = arguments if isinstance(arguments, dict) else {}
        act = re.sub(r"[\s-]+", "_",
                     str(args.get("action") or "").strip().lower())
        mapped = by_action.get(low, {}).get(act) if act else ""
        if mapped:
            return mapped
        if low in dynamic:
            return dynamic[low]
        return raw
    return low


def _record_ok_tool(ok_tools: set, name: Any, arguments: Any) -> None:
    """Merkt erfolgreichen Tool-Namen und kanonischen Altnamen (fuer Wache)."""
    ok_tools.add(str(name))
    canonical = _canonical_tool_name(name, arguments)
    if canonical:
        ok_tools.add(canonical)


def _failure_entry(name: Any, arguments: Any,
                   text: str) -> Tuple[str, str]:
    """Fehler-Eintrag mit kanonischem Tool-Namen; Detailtext bleibt gleich."""
    return (_canonical_tool_name(name, arguments) or str(name), text)


def _reroute_tool_call(user_text: Any, tool_name: Any,
                       arguments: Any):
    """Fängt typische Fehlgriffe des Modells vor der Ausfuehrung ab.

    * Standort-/Positionsfragen sind GPS-Fragen -> maps(action='geocode', wo='mir'),
      niemals einen Ordner oeffnen oder auflisten.
    * "naechster Edeka/Apotheke..." -> maps(action='nearby').
    * URL in open_path -> open_url.
    """
    text = str(user_text or "")
    name = str(tool_name or "").strip()
    low = name.lower()
    args = dict(arguments) if isinstance(arguments, dict) else {}
    canonical_low = _canonical_tool_name(low, args).lower()
    if _LOCATION_QUESTION_RE.search(text):
        if low in ("karten", "maps") or canonical_low == "maps":
            action = str(args.get("action") or "").strip().lower()
            if action in ("", "standort", "geocode", "location", "position",
                          "wo", "aktueller_standort"):
                return "maps", {"action": "geocode", "wo": "mir"}
        elif low in _OPENISH_TOOLS or canonical_low in _OPENISH_TOOLS:
            log.info("Standort-Frage -> maps(action=geocode, wo=mir) statt '%s'",
                     name)
            return "maps", {"action": "geocode", "wo": "mir"}
    if low in _OPENISH_TOOLS or canonical_low in _OPENISH_TOOLS:
        if _POI_NEARBY_RE.search(text) and _NEARBY_HINT_RE.search(text):
            match = _POI_NEARBY_RE.search(text)
            was = match.group(1) if match else ""
            log.info("Naehe-Suche -> maps(action=nearby, was=%s) statt '%s'",
                     was, name)
            return "maps", {"action": "nearby", "was": was,
                             "wo": "mir", "modus": "auto"}
        if low == "open_path" or canonical_low == "open_path":
            path_value = str(args.get("path") or "").strip()
            if path_value.lower().startswith(("http://", "https://")):
                return "open_url", {"url": path_value}
    # Ausdrueckliche Ziel-App/Quelle des Nutzers ('im Browser', 'in Brave',
    # 'in Spotify') hat Vorrang vor jeder anderen Tool-Wahl des Modells.
    # Sonst oeffnet das Modell z.B. Spotify oder YouTube, obwohl der Nutzer
    # klar 'im Browser' oder 'in Spotify' gesagt hat.
    try:
        explicit = detect_explicit_command(text)
    except Exception:
        explicit = None
    if explicit is not None:
        exp_tool, exp_args = explicit
        if (low in ("open_url", "open_app", "open_path", "play_music",
                    "browser_control", "web_search")
                or canonical_low in ("open_url", "open_app", "open_path",
                                     "play_music", "browser_control",
                                     "web_search")
                or low == exp_tool or canonical_low == exp_tool):
            log.info("Explizite Ziel-Angabe -> %s(%s) statt '%s' (%s)",
                     exp_tool, exp_args, name, arguments)
            return exp_tool, dict(exp_args)
    if low in ("media_control", "play_music") or canonical_low in (
            "media_control", "play_music"):
        # "Starte Spotify" u.a. ist ein Oeffnen-Befehl und darf nicht als
        # Wiedergabe-Pause/Toggle enden (Bugfix Schritt 1).
        try:
            wanted = detect_command(text)
        except Exception:
            wanted = None
        if wanted is not None and wanted[0] in (
                "open_app", "open_url", "open_path", "get_latest_item"):
            log.info("Oeffnen-Befehl -> %s(%s) statt '%s' (%s)",
                     wanted[0], wanted[1], name, arguments)
            return wanted[0], dict(wanted[1])
    if canonical_low == "play_music":
        try:
            hint = explicit_music_source_hint(text)
        except Exception:
            hint = None
        if hint:
            forced = dict(args)
            forced["source"] = hint
            log.info("Explizite Musik-Quelle -> source='%s' statt %s",
                     hint, args.get("source"))
            return "play_music", forced
    return tool_name, arguments


_CLIP_ACK_CUE = None


def _play_clip_ack() -> None:
    """Kurzer Ton als sofortige Rueckmeldung beim Clip-Speichern."""
    global _CLIP_ACK_CUE
    try:
        from jarvis.audio.cues import CuePlayer

        if _CLIP_ACK_CUE is None:
            _CLIP_ACK_CUE = CuePlayer()
        _CLIP_ACK_CUE.ack()
    except Exception:
        pass


def _is_clip_save_call(tool_name: str, arguments: Any) -> bool:
    name = str(tool_name or "").strip().lower()
    act = str((arguments or {}).get("action") if isinstance(arguments, dict)
              else "").strip().lower()
    if name in ("clip", "clip_save"):
        return name == "clip_save" or act in ("", "save")
    return False


class Agent(QObject):
    reply_ready = Signal(str)
    reply_stream = Signal(str)        # Textstuecke waehrend der Generierung
    reply_stream_reset = Signal()     # gestreamten Zwischentext verwerfen
    thought_ready = Signal(str)  # Denkprozess (CoT) fuer GUI-Panel
    thinking_changed = Signal(bool)
    tool_started = Signal(str, dict)
    tool_finished = Signal(str, bool, str)
    confirmation_needed = Signal(str, str)  # titel, nachricht
    error_occurred = Signal(str)
    status_message = Signal(str)
    task_progress_changed = Signal(int, str)  # Prozent, Schritt-Text (Bau-Modus)
    question_needed = Signal(str, str)  # Rueckfrage, optionale Antwortmoeglichkeiten

    def __init__(self, client: LMStudioClient, registry: ToolRegistry, settings, parent=None) -> None:
        super().__init__(parent)
        self.client = client
        self.registry = registry
        self.settings = settings
        self.history: List[Dict[str, str]] = []
        self._busy = False
        # Das Abbruch-Flag wird direkt an den Client gehaengt: nur so
        # bemerkt auch eine bereits laufende HTTP-Anfrage den Abbruch
        # (sonst blockiert sie bis zum Timeout von 180 s weiter).
        self._cancel = threading.Event()
        setter = getattr(client, "set_cancel_event", None)
        if callable(setter):
            setter(self._cancel)
        # Schloss fuer Busy-Flag + Pending-Queue: submit() kann von GUI,
        # Telegram und Web-Bridge gleichzeitig kommen - ohne Schloss
        # starten zwei Threads parallel und zerstoeren die History.
        self._state_lock = threading.Lock()
        self._pending_text = None
        self._pending_source = None
        self._pending_origin = None
        self._pending_content = None  # gereihte Bild-Nachricht (Content-Liste)
        self._confirm_event = threading.Event()
        self._confirm_result = False
        self._confirm_cache: Dict[tuple, bool] = {}
        # Lern-Schleife: letzte Tool-Aktion + Anfrage, damit eine spaetere
        # Nutzer-Korrektur ("das war falsch") genau dazu gespeichert wird.
        self._last_tool_step: Optional[Tuple[str, Dict[str, Any]]] = None
        self._last_request: str = ""
        self._last_tool_at: float = 0.0
        self._last_denied_reason: str = ""
        # Bau-Modus: Fortschritt fuer die Statusanzeige (0..100).
        self.task_active: bool = False
        self.task_progress: int = 0
        self.task_text: str = ""
        self._build_chars: int = 0
        self._build_last_path: str = ""
        # Gesamter Inhalt dieser Runde - daraus wird geprueft, ob eine
        # HTML-Datei wirklich zu Ende geschrieben wurde.
        self._build_text: str = ""
        self._build_html: bool = False
        # _cancel wurde oben bereits angelegt und an den Client gehaengt.
        # Quelle der aktuellen Anfrage ('gui' | 'telegram' ...). Wird von
        # der Telegram-Bridge gesetzt, damit Bestaetigungen an den richtigen
        # Kanal gehen.
        self._current_source = "gui"
        self._current_origin = "gui"
        # Optionaler Bestaetigungs-Provider. Wenn gesetzt und einer liefert ein
        # Ergebnis (True/False), ersetzt er den GUI-Modal-Dialog. Geben alle
        # None zurueck, faellt es auf den GUI-Dialog zurueck. Mehrere Bridges
        # (Web, Telegram) koennen sich hier eintragen.
        self.confirmation_provider = None  # callable | list[callable]
        # Rueckfragen mitten in der Aufgabe (ask_user): der Broker zeigt die
        # Frage ueber die eingetragenen Kanaele und wartet auf die Antwort.
        ask.add_provider(self._show_question)
        # Schritt 10: Erinnerungen aus schedule teilen sich die bestehende
        # Timer-Zustellung (Quelle merken, reply_ready, Audit).
        try:
            schedule_tools.set_notifier(self._notify_schedule)
            schedule_tools.set_timer_notifier(self._fire_timer)
        except Exception:
            log.exception("Erinnerungs-Notifier konnte nicht registriert werden")
        # Verbindung zum Modell-Dienst schon beim Start aufwaermen (DNS/TCP/
        # TLS). Der erste gesprochene Befehl wartet dann nicht auf den
        # Verbindungsaufbau. Fehler sind unkritisch und laufen im Daemon-Thread.
        warmer = getattr(client, "warmup", None)
        if callable(warmer):
            try:
                warmer()
            except Exception:
                log.debug("LLM-Warmup konnte nicht gestartet werden")

    def _show_question(self, frage: str, optionen: str = "") -> None:
        """Kanal fuer ask_user: Frage im GUI anzeigen (Chat + Sprache)."""
        self.question_needed.emit(frage, optionen)

    def add_confirmation_provider(self, fn) -> None:
        """Fuegt einen Bestaetigungs-Provider hinzu (mehrere Bridges moeglich)."""
        if self.confirmation_provider is None:
            self.confirmation_provider = fn
        elif isinstance(self.confirmation_provider, list):
            self.confirmation_provider.append(fn)
        else:
            self.confirmation_provider = [self.confirmation_provider, fn]

    @property
    def is_busy(self) -> bool:
        return self._busy

    @property
    def last_source(self) -> str:
        """Quelle der zuletzt verarbeiteten Anfrage ('gui'|'web'|'satellite').

        Wird u.a. genutzt, um beim Satelliten-Betrieb das lokale Vorlesen auf
        dem Haupt-PC zu unterdruecken.
        """
        return self._current_source

    def _source(self) -> str:
        """Aktuelle Quelle der laufenden/naechsten Anfrage (Job 4.2).

       _thread-sicher gelesen, damit Tool-Ausfuehrung (Worker) und ein
        paralleles submit() (GUI/Web/...) keine Mischzustaende bekommen.
        """
        with self._state_lock:
            return (self._current_source or "gui")

    def _use_stream(self) -> bool:
        """Ob Token-Streaming aktiv ist (Setting + Client-Faehigkeit)."""
        if not bool(getattr(self.settings, "stream_enabled", True)):
            return False
        return callable(getattr(self.client, "chat_stream", None))

    def _want_thinking(
        self, user_text: str, use_tools: bool, build_task: bool
    ) -> Optional[bool]:
        """Soll das lokale Modell fuer diese Anfrage nachdenken?

        Cloud-Modelle regeln das selbst (None = nichts senden). Lokal:
        "on" erzwingt Denken immer, "off" nie. Bei "auto" bleiben
        Werkzeug-Aufrufe und Bau-Aufgaben schnell ohne Denkblock; nur
        knifflige Wissensfragen (laengerer Text oder Denk-Stichwort) denken.
        """
        if not bool(getattr(self.settings, "is_local_mode", False)):
            return None
        mode = str(getattr(self.settings, "local_thinking", "auto")
                   or "auto").strip().lower()
        if mode in ("off", "aus", "0", "false"):
            return False
        if mode in ("on", "an", "1", "true"):
            return True
        if use_tools or build_task:
            return False
        text = (user_text or "").strip()
        if len(text) >= 90:
            return True
        return bool(_REASONING_QUESTION_RE.search(text))

    def _chat_streaming(
        self, messages, max_tokens: Optional[int] = None,
        enable_thinking: Optional[bool] = None,
    ) -> Tuple[str, str]:
        """Ruft das Modell mit Token-Streaming auf und zeigt Text live an.

        Sichtbare Antwortstuecke gehen ueber ``reply_stream`` an die UI (und
        damit an den Satelliten-Client). Tool-JSON und Denkbloecke werden vom
        _StreamGate zurueckgehalten. ``enable_thinking`` schaltet bei lokalen
        Modellen den Denkmodus pro Anfrage.
        """
        extra = {}
        if enable_thinking is not None:
            extra["enable_thinking"] = enable_thinking
        if not self._use_stream():
            return self.client.chat_with_reasoning(
                messages, max_tokens=max_tokens, **extra)
        gate = _StreamGate(self.reply_stream.emit)
        return self.client.chat_stream(
            messages, max_tokens=max_tokens, on_delta=gate.feed, **extra
        )

    @property
    def _vision_ok(self) -> bool:
        """Ob das aktive Modell Bilder sieht (Vision-Modell konfiguriert).

        Fragt den Client: text-only Free-Tier-Modelle koennen keine Screenshots
        annehmen; nach einer nachgewiesenen Absage bleibt es False.
        """
        checker = getattr(self.client, "vision_supported", None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception:
                pass
        vision = (getattr(self.settings, "vision_model", "") or "").strip()
        return bool(vision)

    def request_cancel(self) -> None:
        """Bricht die laufende Verarbeitung ab (z.B. bei Barge-In).

        Verwirft auch alles, was zurueckgestellt wurde: sonst startet die
        naechste wartende Anfrage direkt wieder, obwohl der Nutzer
        ausdruecklich abbruch gesagt hat.
        """
        self._cancel.set()
        with self._state_lock:
            self._pending_text = None
            self._pending_content = None
            self._pending_source = None
        # Eine offene Bestaetigungsabfrage sofort beenden statt bis zum
        # Timeout (300 s) zu warten. _ask_confirmation() leert das Event vor
        # dem Warten, ein altes Signal kann also nichts freigeben.
        self._confirm_result = False
        self._confirm_event.set()
        # Offene Rueckfrage (ask_user) ebenfalls sofort beenden, statt den
        # Worker bis zum Timeout (180 s) warten zu lassen.
        try:
            ask.cancel()
        except Exception:
            pass

    def set_confirmation(self, approved: bool) -> None:
        self._confirm_result = bool(approved)
        self._confirm_event.set()

    def clear_history(self) -> None:
        self.history = []

    def _rollback_turn(self, turn_start: Optional[int]) -> None:
        """Entfernt alles ab der user-Nachricht der aktuellen Runde.

        Sicher gegen verschobene Indizes (durch _trim_history) und gegen
        None, wenn die user-Nachricht nicht mehr auffindbar war.
        """
        if turn_start is None:
            return
        try:
            del self.history[turn_start:]
        except (IndexError, ValueError, TypeError):
            pass

    def submit(self, user_text: str, source: str = "gui",
               origin: Optional[str] = None) -> None:
        # Offene Rueckfrage (ask_user): der Nutzer antwortet mitten in der
        # laufenden Aufgabe - die Antwort geht an den wartenden Durchlauf,
        # nicht in die Warteschlange.
        if ask.is_open() and ask.answer(user_text):
            return
        src = str(source or "gui").strip().lower() or "gui"
        resolved_origin = _origin_for(src, origin)
        # Atomar: Busy-Flag UND Pending-Queue unter demselben Schloss -
        # sonst koennen zwei Aufrufe gleichzeitig "frei" sehen und beide
        # einen Worker-Thread starten (History-Korruption).
        with self._state_lock:
            if self._busy:
                if self._pending_text:
                    # Zwei schnelle Anfragen: die erste nicht ueberschreiben.
                    self._pending_text = self._pending_text + "\n" + user_text
                else:
                    self._pending_text = user_text
                self._pending_source = src
                if not self._pending_origin:
                    self._pending_origin = resolved_origin
                queued = True
            else:
                self._busy = True
                self._current_source = src
                self._current_origin = resolved_origin
                queued = False
        if queued:
            self.status_message.emit(
                "Jarvis ist noch beschaeftigt - Anfrage wird gereiht.")
            return
        thread = threading.Thread(
            target=self._process, args=(user_text,),
            kwargs={"origin": resolved_origin}, daemon=True)
        thread.start()

    def submit_image(self, image_path: str, user_text: str = "",
                     source: str = "gui",
                     origin: Optional[str] = None) -> None:
        """Reicht ein Bild als echte Kontext-Nachricht (Text + Bild) ein, damit das
        (Vision-)Modell es 'sieht' und in Folge-Fragen darauf Bezug nehmen kann.
        """
        import base64

        src = str(source or "gui").strip().lower() or "gui"
        resolved_origin = _origin_for(src, origin)
        with open(image_path, "rb") as fh:
            b64 = base64.b64encode(fh.read()).decode("ascii")
        content = [
            {"type": "text", "text": user_text or "Beschreibe dieses Bild."},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]
        with self._state_lock:
            if self._busy:
                self._pending_content = content
                self._pending_source = src
                self._pending_origin = resolved_origin
                queued = True
            else:
                self._busy = True
                self._current_source = src
                self._current_origin = resolved_origin
                queued = False
        if queued:
            self.status_message.emit(
                "Jarvis ist noch beschaeftigt - Bild wird gereiht.")
            return
        thread = threading.Thread(
            target=self._process,
            args=(user_text or "Beschreibe dieses Bild.",),
            kwargs={"user_content": content, "origin": resolved_origin},
            daemon=True,
        )
        thread.start()

    # ------------------------------------------------------------------
    _LOCAL_TOOL_REMINDER = (
        "\n\nWichtig: Wenn ein Werkzeug passt, antworte NUR mit dem JSON-Objekt "
        "{\"tool\": \"<name>\", \"arguments\": {...}} - ohne Text davor oder danach. "
        "Eine Datei oder einen Ordner OEFFNEN, ANZEIGEN, ANSCHAUEN oder LESEN -> "
        "open_path (NIE write_file oder create_folder dafuer). "
        "write_file nur, wenn der Nutzer ausdruecklich will, dass etwas neu "
        "angelegt, geschrieben, geaendert oder ueberschrieben wird; "
        "einen Ordner anlegen -> create_folder. "
        "Behaupte niemals 'geoeffnet', 'geschrieben' oder 'erledigt', bevor "
        "[TOOL RESULT] den Erfolg bestaetigt. "
        "Wiederhole keine frueheren Antworten woertlich; formuliere passend zur "
        "aktuellen Frage und erfinde nichts. "
        "Pfade auf Linux angeben (z. B. ~/Desktop), keine Windows-Pfade. "
        "MAUS/TASTATUR: Dafuer gibt es pc_control (move_mouse, click, drag, scroll, "
        "press_key, key_down/key_up, type_text) - nur im Rahmen der Rechte-"
        "Einstellung im Laufzeit-Block. Rufe pc_control nur auf, wenn die "
        "Aktion dort erlaubt ist; behaupte keine Rechte, die gesperrt sind."
    )

    def _with_local_tool_reminder(
        self, messages: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """Erinnerung an das JSON-Werkzeugformat fuer lokale und API-Modelle.

        Ergaenzt die Regeln um die Datei-Zuordnung (Oeffnen -> open_path, nicht
        write_file) und den zuletzt genannten Pfad fuer "diese Datei".
        """
        if not messages:
            return messages
        last = messages[-1]
        if not isinstance(last, dict) or last.get("role") != "user":
            return messages
        if last.get("internal") or last.get("origin") == "internal":
            return messages
        content = last.get("content")
        if not isinstance(content, str):
            return messages
        if content.lstrip().startswith(
                ("[TOOL RESULT]", "[TOOL ERROR]", "[VISION_IMAGE]")):
            return messages
        updated = list(messages)
        reminder = self._LOCAL_TOOL_REMINDER
        last_path = (
            self._last_mentioned_path(messages[:-1])
            if _LAST_FILE_HINT_RE.search(content) else ""
        )
        if last_path:
            reminder += (
                "\nMit 'diese Datei' oder 'den Ordner' ist der zuletzt genannte "
                f"Pfad gemeint: {last_path}. Zum Oeffnen genau diesen Pfad mit "
                "open_path aufrufen (nicht write_file)."
            )
        updated[-1] = {**last, "content": content + reminder}
        return updated

    @staticmethod
    def _clean_path_candidate(raw: str) -> str:
        text = str(raw or "").strip().strip("\"'`")
        return text.strip(".,;:!?").strip()

    @staticmethod
    def _last_mentioned_path(messages: List[Dict[str, Any]]) -> str:
        """Liefert den zuletzt im Verlauf genannten Datei-/Ordnerpfad."""
        for msg in reversed(messages or []):
            if not isinstance(msg, dict) or msg.get("role") == "system":
                continue
            content = msg.get("content")
            if not isinstance(content, str):
                continue
            calls, _display = extract_tool_calls(content)
            for call in reversed(calls):
                args = call.get("arguments") or {}
                if not isinstance(args, dict):
                    continue
                canonical_call = _canonical_tool_name(
                    call.get("tool") or "", args)
                if canonical_call not in _FILE_ARG_TOOLS:
                    continue
                for key in ("path", "source", "destination", "target", "file"):
                    value = args.get(key)
                    if isinstance(value, str) and value.strip():
                        return Agent._clean_path_candidate(value)
            if content.lstrip().startswith(("{", "[", "```")):
                continue
            match = _FILE_EXT_RE.search(content)
            if match:
                candidate = Agent._clean_path_candidate(match.group(0))
                if candidate:
                    return candidate
        return ""

    @staticmethod
    def _claim_is_unnegated(answer: str, pattern) -> bool:
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", str(answer or "")):
            if pattern.search(sentence) and not _NEGATED_CLAIM_RE.search(sentence):
                return True
        return False

    @staticmethod
    def _clean_failure_text(result_text: str) -> str:
        text = str(result_text or "").strip()
        text = re.sub(
            r"^\s*\[(?:TOOL ERROR|TOOL RESULT)\]\s*(?:\([^)]*\))?\s*", "",
            text, flags=re.IGNORECASE,
        )
        return text.strip()

    def _guard_truthful_answer(
        self,
        answer: str,
        user_text: str,
        ok_tools: set,
        last_failure: Optional[Tuple[str, str]],
    ) -> str:
        """Verhindert Erfolgsbehauptungen ohne passenden erfolgreichen Tool-Aufruf."""
        text = str(answer or "").strip()
        if not text:
            return text
        query = str(user_text or "")
        # Defensiv: falls ein Aufrufer nur den Gruppennamen uebergibt, zaehlt
        # die Gruppe fuer passende Gruppen-Faehigkeiten; der Agent selbst
        # ergaenzt zusaetzlich den kanonischen Altnamen (z.B. write_file).
        ok = set(ok_tools or set())
        if "files" in ok:
            ok.update({"write_file", "append_file", "create_folder",
                       "open_path", "read_file", "get_latest_item"})
        if "app" in ok:
            ok.update({"open_app", "open_path", "open_url"})
        if "memory" in ok:
            ok.update({"take_note", "memory_save"})
        opening_wanted = (
            bool(_OPEN_REQUEST_RE.search(query))
            or bool(ok & _OPEN_TOOLS)
            or (last_failure is not None and last_failure[0] in _OPEN_TOOLS)
        )
        if (opening_wanted
                and self._claim_is_unnegated(text, _OPEN_SUCCESS_CLAIM_RE)
                and not (ok & _OPEN_TOOLS)):
            if last_failure is not None and last_failure[0] in _OPEN_TOOLS:
                detail = self._clean_failure_text(last_failure[1])
                if detail:
                    return f"Das hat nicht geklappt: {detail}"
            return ("Ich habe nichts ge\u00f6ffnet - dafuer liegt kein erfolgreicher "
                    "Aufruf vor. Bitte nenne mir den genauen Pfad, dann "
                    "versuche ich es erneut.")
        writing_wanted = (
            bool(_WRITE_REQUEST_RE.search(query))
            or bool(ok & _WRITE_TOOLS)
            or (last_failure is not None and last_failure[0] in _WRITE_TOOLS)
        )
        if (writing_wanted
                and self._claim_is_unnegated(text, _WRITE_SUCCESS_CLAIM_RE)
                and not (ok & _WRITE_TOOLS)):
            if last_failure is not None and last_failure[0] in _WRITE_TOOLS:
                detail = self._clean_failure_text(last_failure[1])
                if detail:
                    return f"Das hat nicht geklappt: {detail}"
            return ("Ich habe nichts geschrieben oder angelegt - dafuer liegt "
                    "kein erfolgreicher Aufruf vor.")
        return text

    @staticmethod
    def _is_parroted_reply(answer: str, history: List[Dict[str, Any]],
                          current_user_text: str = "") -> bool:
        """True, wenn die Antwort woertlich eine fruehere Antwort wiederholt.

        Wiederholt der Nutzer selbst dieselbe Frage, ist eine gleiche Antwort
        kein Fehler und wird nicht beanstandet.
        """
        def _norm(value: str) -> str:
            low = str(value or "").lower()
            low = re.sub(r"[^a-z0-9\u00e4\u00f6\u00fc\u00df]+", " ", low)
            return re.sub(r"\s+", " ", low).strip()

        norm_answer = _norm(answer)
        if len(norm_answer) < 35:
            return False
        current_question = _norm(current_user_text)
        messages = list(history or [])
        for idx, item in enumerate(messages):
            if not isinstance(item, dict) or item.get("role") != "assistant":
                continue
            previous = item.get("content")
            if not isinstance(previous, str):
                continue
            if previous.lstrip().startswith(("{", "[")):
                continue
            if _norm(previous) != norm_answer:
                continue
            previous_question = ""
            for earlier in reversed(messages[:idx]):
                if (isinstance(earlier, dict)
                        and earlier.get("role") == "user"
                        and not earlier.get("internal")
                        and earlier.get("origin") != "internal"
                        and isinstance(earlier.get("content"), str)
                        and not earlier["content"].lstrip().startswith(
                            ("[TOOL RESULT]", "[TOOL ERROR]"))):
                    previous_question = _norm(earlier["content"])
                    break
            if current_question and current_question == previous_question:
                continue
            return True
        return False

    def _use_compact_specs(self) -> bool:
        """Kompakte Tool-Specs, wenn der Kontext knapp ist.

        Cloud-Modelle haben oft kleine Anfrage-Budgets (z.B. Groq-Free
        ~8K Tokens). Lokal zaehlt die Token-Groesse jetzt auch: das 9B-Modell
        laeuft mit 8K Kontext, damit es neben Whisper in den 12 GB VRAM passt.
        Kompakte Specs sind rund halb so lang -> schnelleres erstes Wort und
        weniger Strom.
        """
        if bool((self.client.api_key or "").strip()):
            return True
        if bool(getattr(self.settings, "is_local_mode", False)):
            try:
                return int(getattr(self.settings, "local_ctx", 8192) or 8192) <= 16384
            except (TypeError, ValueError):
                return True
        return False

    def _tool_filter_enabled(self) -> bool:
        """Ob nur anfrage-relevante Tools in den Prompt kommen (Performance)."""
        return bool(getattr(self.settings, "tool_filter_enabled", True))

    def _tool_for_call(self, name: str, arguments: Optional[Dict[str, Any]] = None):
        """Loest Werkzeug/Gruppe mit Argumenten auf (Policy/Anzeige pro Action).

        Test-Fakes kennen teilweise nur get(name) - daher toleranter Fallback.
        """
        args = dict(arguments or {})
        getter = self.registry.get
        try:
            tool = getter(name, args)
        except TypeError:
            tool = getter(name)
        if tool is None:
            try:
                tool = getter(name)
            except TypeError:
                pass
        return tool

    def _parallel_calls_allowed(self, calls: List[Dict[str, Any]]) -> bool:
        """Duerfen diese Aufrufe gefahrlos gleichzeitig laufen?

        Nur gueltige, nicht bestaetigungspflichtige Werkzeuge. Riskante
        Aktionen (Loeschen, Herunterfahren ...) muessen einzeln und in der
        Reihenfolge des Modells bestaetigt werden - dafuer ist der
        sequenzielle Pfad zustaendig.
        """
        for call in calls:
            name = str(call.get("tool") or "")
            arguments = call.get("arguments") or {}
            if _tool_call_signature(call) == getattr(self, "_last_exec_sig", None):
                # Bereits ausgefuehrt (Modell wiederholt sich) - nicht
                # parallel nachfeuern, der sequenzielle Pfad faengt es ab.
                return False
            ok, _error = self.registry.validate(name, dict(arguments))
            if not ok:
                return False
            tool = self._tool_for_call(name, arguments)
            if tool is None:
                return False
            try:
                needs_confirm = self.registry.requires_confirmation(
                    name, dict(arguments), self._source())
            except Exception:
                return False
            if needs_confirm and getattr(self.settings, "require_confirmation", True):
                return False
        return True

    def _run_calls_parallel(
        self, calls: List[Dict[str, Any]]
    ) -> Tuple[List[Tuple[str, bool, str]], bool]:
        """Fuehrt mehrere Tool-Aufrufe gleichzeitig aus (ThreadPoolExecutor).

        Rueckgabe: ([(tool, erfolg, ergebnis), ...], alle_terminal_erfolgreich).
        Die Qt-Signale werden NUR im Agenten-Thread emittiert (nach dem
        Einsammeln der Futures), damit GUI-Slots nicht aus Worker-Threads
        heraus laufen.
        """
        for call in calls:
            self.tool_started.emit(call["tool"], dict(call.get("arguments") or {}))
        self.status_message.emit(
            f"Fuehre {len(calls)} Aktionen parallel aus ...")

        started = time.monotonic()
        workers = max(1, min(4, len(calls)))
        results: List[Tuple[str, bool, str]] = []
        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="jarvis-tool"
        ) as pool:
            futures = [
                (call["tool"], pool.submit(
                    self.registry.execute, call["tool"],
                    dict(call.get("arguments") or {}),
                    source=self._source(), confirm_approved=False))
                for call in calls
            ]
            for name, future in futures:
                try:
                    success, result_text = future.result()
                except Exception as exc:  # noqa: BLE001
                    log.exception("Paralleles Tool '%s' fehlgeschlagen", name)
                    success, result_text = False, f"Fehler: {exc}"
                results.append((name, success, result_text))
        log.info("Parallel ausgefuehrt: %s in %.2f s",
                 ", ".join(name for name, _ok, _text in results),
                 time.monotonic() - started)

        for name, success, result_text in results:
            self.tool_finished.emit(name, success, result_text)

        terminal_ok = True
        for call, (name, success, _text) in zip(calls, results):
            if not success:
                terminal_ok = False
                continue
            tool = self._tool_for_call(name, call.get("arguments") or {})
            if tool is None or not tool.terminal:
                terminal_ok = False
        return results, terminal_ok

    @staticmethod
    def _combine_tool_results(
        results: List[Tuple[str, bool, str]],
        calls: Optional[List[Dict[str, Any]]] = None,
    ) -> str:
        """Fasst mehrere Werkzeug-Ergebnisse zu einer sprechbaren Antwort zusammen."""
        parts: List[str] = []
        for idx, (name, success, text) in enumerate(results):
            text = (text or "").strip()
            if not text:
                continue
            call_args = None
            if calls and idx < len(calls) and isinstance(calls[idx], dict):
                call_args = calls[idx].get("arguments")
            canonical = _canonical_tool_name(name, call_args)
            if success and canonical in ("search_files", "list_files"):
                text = _file_result_answer(text)
            parts.append(text)
        return "\n".join(parts) if parts else "Erledigt."

    # ------------------------------------------------------------------
    def _track_tool(
        self,
        name: str,
        arguments: Optional[Dict[str, Any]],
        success: bool,
        result_text: str,
        request: str,
        executed: List[Tuple[str, Dict[str, Any]]],
    ) -> None:
        """Verbucht ein Tool-Ergebnis in der Lern-Schleife.

        Fehler werden als Lektion gespeichert, ein spaeterer Erfolg desselben
        Werkzeugs markiert sie als geloest. Erfolgreiche Schritte sammelt der
        Aufrufer in ``executed`` (daraus entsteht ein wiederverwendbarer
        Ablauf). Die Lern-Schleife darf einen Auftrag NIE stoeren - alle
        Fehler hier werden nur protokolliert.
        """
        args = dict(arguments or {})
        executed.append((str(name), args))
        canonical = _canonical_tool_name(name, args)
        if success and canonical in ("write_file", "append_file"):
            # Wie viel Inhalt wurde in dieser Runde wirklich geschrieben?
            # Eine HTML-Datei gilt erst als fertig, wenn sie geschlossen ist
            # (sonst entsteht eine schwarze Seite mit halbem CSS).
            content = str(args.get("content") or "")
            self._build_chars += len(content)
            if len(self._build_text) < 400000:
                self._build_text += content
            target = str(args.get("path") or "").lower()
            if target.endswith((".html", ".htm")):
                self._build_html = True
            self._build_last_path = str(args.get("path") or self._build_last_path)
        self._last_tool_step = (str(name), args)
        self._last_request = request or ""
        self._last_tool_at = time.time()
        if self.task_active:
            # Statusanzeige zeigt waehrend der Arbeit den laufenden Schritt.
            self._set_task_progress(None, f"{name} ...")
        try:
            from jarvis.memory.learning import mark_tool_ok, record_tool_error

            if success:
                mark_tool_ok(name, args)
            else:
                record_tool_error(name, args, result_text, request)
        except Exception:
            log.exception("Lern-Schleife: Tool-Ergebnis konnte nicht verbucht werden")

    def _set_task_progress(self, percent: Optional[int], text: str = "") -> None:
        """Fortschritt einer langen Bau-Aufgabe setzen und melden.

        Wird alle 120 ms von ``/api/desktop/level`` gelesen; das Signal ist
        fuer die Qt-Oberflaeche da. Darf nie einen Auftrag stoeren.
        """
        if percent is not None:
            self.task_progress = max(0, min(100, int(percent)))
        self.task_text = str(text or "")
        try:
            self.task_progress_changed.emit(self.task_progress, self.task_text)
        except Exception:
            pass

    def _build_nudge(self) -> str:
        """Erinnerung ans Weiterarbeiten, wenn das Modell zu frueh aufhoert.

        Im Bau-Modus zaehlt nicht die Antwort, sondern der geschriebene Inhalt:
        solange die Datei zu klein ist, wird der naechste Schritt verlangt.
        """
        written = int(getattr(self, "_build_chars", 0) or 0)
        path = getattr(self, "_build_last_path", "") or ""
        if not written:
            return (
                "[SYSTEM] Es wurde noch NICHTS geschrieben. Antworte jetzt "
                "ausschliesslich mit einem JSON-Aufruf von write_file und gib "
                "BEIDE Argumente an: {\"path\": \"index.html\", \"content\": "
                "\"<!DOCTYPE html>...\"}. Kein Text, keine Erklaerung."
            )
        where = f" in '{path}'" if path else ""
        target = path or "index.html"
        missing = []
        if self._build_html:
            low = self._build_text.lower()
            if "</style>" not in low:
                missing.append("der Rest des CSS und </style>")
            if "<body" not in low:
                missing.append("<body> mit dem eigentlichen Inhalt")
            if "</body>" not in low or "</html>" not in low:
                missing.append("</body> und </html>")
        fehlt = (" Es fehlt noch: " + ", ".join(missing) + ".") if missing else ""
        return (
            f"[SYSTEM] Die Datei{where} hat erst {written} Zeichen und ist damit "
            f"unfertig.{fehlt} Schreibe den NAECHSTEN Teil mit append_file und gib "
            f"BEIDE Argumente an: {{\"path\": \"{target}\", \"content\": "
            "\"...\"}. Antworte NUR mit dem JSON-Aufruf - keine "
            "Zusammenfassung, solange die Aufgabe nicht fertig ist."
        )

    def _is_capability_refusal(self, answer: str, query: str) -> bool:
        """Ist die Antwort eine Ausrede zu einer fehlenden Faehigkeit?

        Nur dann, wenn das Werkstatt-Werkzeug ueberhaupt verfuegbar ist und
        die Anfrage nach einem Dienst/einer Schnittstelle klingt.
        """
        if self.registry.get("create_tool") is None:
            return False
        text = str(answer or "")
        if not text.strip():
            return False
        if not _REFUSAL_RE.search(text):
            return False
        return bool(_CAPABILITY_RE.search(str(query or "")))

    def _is_tool_refusal(self, answer: str, query: str = "") -> bool:
        """Behauptet die Antwort, vorhandene Werkzeuge fuer eine PC-Aktion fehlten?"""
        text = str(answer or "").strip()
        if not text:
            return False
        if not _TOOL_REFUSAL_RE.search(text):
            return False
        # Es muss ueberhaupt ein passendes Werkzeug geben.
        return bool(self._relevant_tool_names(str(query or text)))

    _REFUSAL_TOOL_PRIORITY = (
        "pc_control", "browser_control", "window_control",
        "move_window_to_monitor", "focus_window", "minimize_window",
        "maximize_window", "restore_window", "close_window", "media_control",
        "open_app", "open_url", "play_music", "media_seek", "open_path",
        "clip", "type_text", "press_key", "move_mouse", "click",
        "run_command",
    )

    def _tool_query_with_context(self, user_text: str) -> str:
        """Ergaenzt bei kurzen Folge-Befehlen ("ja, oeffne den") den Kontext.

        Nach einer Clip-Frage ("Soll ich den Clip oeffnen?") fehlt im Satz
        "oeffne den mal" das Wort Clip - sonst schickt die Tool-Auswahl die
        Clip-Gruppe nicht mit und das Modell behauptet, es fehle ein Werkzeug.
        """
        text = str(user_text or "")
        low = text.lower()
        if not re.search(
                r"\b(?:oeffne|\u00f6ffne|offne|zeig\w*|open|spiel\w*|"
                r"den|ihn|es|das)\b", low):
            return text
        for msg in reversed(self.history[-6:]):
            if not isinstance(msg, dict) or msg.get("role") != "assistant":
                continue
            content = msg.get("content")
            if not isinstance(content, str) or content.lstrip().startswith("{"):
                continue
            c = content.lower()
            if "clip" in c and any(
                    w in c for w in ("\u00f6ffnen", "oeffnen", "offnen",
                                     "open", "zeigen", "\u00f6ffne")):
                return f"{text} clip"
            break
        return text

    def _relevant_tool_names(self, query: str) -> List[str]:
        """Vorhandene, zur Anfrage passende Werkzeuge (max. 8)."""
        text = str(query or "").lower()
        names: List[str] = []
        def add(name: str) -> None:
            if name and name not in names and self.registry.get(name) is not None:
                names.append(name)
        # Explizite Fachbegriffe zuerst.
        if any(w in text for w in ("maus", "mouse", "cursor", "klick", "click", "drag", "zieh")):
            add("pc_control")
        if any(w in text for w in ("tastatur", "taste", "tippe", "tippe", "schreib", "drueck", "drück", "windows-taste", "super")):
            add("pc_control")
            add("press_key")
            add("type_text")
        if any(w in text for w in ("tab", "tabs", "browser", "brave", "chrome", "firefox", "youtube", "video")):
            add("browser_control")
        if any(w in text for w in ("pause", "pausier", "play", "wiedergabe", "musik", "spotify", "song", "lied", "titel")):
            add("browser_control")
            add("media_control")
            add("play_music")
        if any(w in text for w in ("fenster", "window", "minimier", "maximier", "groß", "gross", "vollbild", "fullscreen", "bildschirm", "monitor", "verschieb", "zieh")):
            for n in ("window_control", "minimize_window", "maximize_window",
                      "move_window_to_monitor", "focus_window", "restore_window",
                      "close_window"):
                add(n)
        if any(w in text for w in ("spotify", "app", "programm", "oeffne", "öffne", "starte", "freebuff", "free-buff")):
            add("open_app")
        if any(w in text for w in ("http", ".com", ".de", "webseite", "seite", "url")):
            add("open_url")
        if any(w in text for w in ("clip", "clips", "clippe", "clipped")):
            add("clip")
        # Dann die normale Tool-Auswahl des Registries.
        try:
            for tool in self.registry.select_tools(str(query or "")):
                if tool.name in self._REFUSAL_TOOL_PRIORITY:
                    add(tool.name)
        except Exception:
            pass
        for name in self._REFUSAL_TOOL_PRIORITY:
            if len(names) >= 8:
                break
            add(name)
        return names[:8]

    def _tool_refusal_nudge(self, query: str = "") -> str:
        """Klare Ansage gegen Falsch-Ablehnungen: Werkzeuge sind da, nutze sie."""
        names = self._relevant_tool_names(query)
        rows: List[str] = []
        for name in names:
            tool = self.registry.get(name)
            if tool is None:
                continue
            rows.append("- %s (%s): %s" % (
                name, ", ".join(tool.parameters) or "keine",
                (tool.description or "").replace("\n", " ")[:150]))
        examples: List[str] = []
        low = str(query or "").lower()
        if "pc_control" in names:
            if any(w in low for w in ("maus", "mouse", "cursor", "beweg")):
                examples.append('{"tool": "pc_control", "arguments": {"action": "move_mouse", "dx": 80, "dy": 0}}')
            elif any(w in low for w in ("tippe", "schreib", "text")):
                examples.append('{"tool": "pc_control", "arguments": {"action": "type_text", "text": "Spotify"}}')
            else:
                examples.append('{"tool": "pc_control", "arguments": {"action": "press_key", "keys": ["super"]}}')
        if "browser_control" in names:
            if any(w in low for w in ("pause", "pausier")):
                examples.append('{"tool": "browser_control", "arguments": {"action": "play_pause", "title": "Brave"}}')
            elif any(w in low for w in ("vollbild", "fullscreen")):
                examples.append('{"tool": "browser_control", "arguments": {"action": "exit_fullscreen", "title": "Brave"}}')
            elif "tab" in low:
                examples.append('{"tool": "browser_control", "arguments": {"action": "close_tab", "title": "Brave"}}')
        if "minimize_window" in names:
            examples.append('{"tool": "minimize_window", "arguments": {"title": "Brave"}}')
        if "focus_window" in names:
            examples.append('{"tool": "focus_window", "arguments": {"title": "Freebuff", "monitor": "1", "fullscreen": true}}')
        if "open_app" in names:
            examples.append('{"tool": "open_app", "arguments": {"name": "Spotify"}}')
        if "media_control" in names:
            examples.append('{"tool": "media_control", "arguments": {"action": "play_pause"}}')
        example_text = "\n".join(f"- {e}" for e in dict.fromkeys(examples[:4]))
        return (
            "[SYSTEM] Diese Antwort ist NICHT erlaubt: Die passenden Werkzeuge "
            "sind vorhanden. Pruefe die erlaubten Rechte-Stufen im Laufzeit-Block; "
            "ist eine Aktion gesperrt, nenne genau diesen Grund. Behaupte NIE, du "
            "haettest keine Werkzeuge oder koenntest Maus, Tastatur, Fenster, "
            "Browser oder Medien grundsaetzlich nicht steuern. Verfuegbar und passend:\n"
            + "\n".join(rows)
            + ("\nBeispiele:\n" + example_text if example_text else "")
            + "\nAntworte JETZT ausschliesslich mit EINEM JSON-Tool-Aufruf (kein Text "
            "davor/danach), der die Aktion ausfuehrt. Wenn ein Aufruf ungueltig war, "
            "korrigiere nur Namen/Argumente mit einem echten Werkzeug."
        )

    # Welches Werkzeug deckt welchen Dienst ab? Ohne das baute die Werkstatt
    # ein zweites Kalender-Werkzeug ("google_kalender_abrufen"), obwohl
    # google_kalender laengst angemeldet und einsatzbereit war.
    _SERVICE_TOOLS = (
        (r"kalender|termin\w*", ("google_kalender",)),
        (r"keep|merkzettel|einkaufsliste", ("google_keep",)),
        (r"gmail|\bmails?\b|postfach|posteingang", ("gmail",)),
        (r"\bdrive\b|cloud[- ]?speicher|hochladen|herunterladen", ("drive",)),
        (r"google|konto|account", ("google_konto", "google_kalender",
                                   "google_keep", "gmail", "drive")),
    )

    def _existing_service_tools(self, text: str) -> List[str]:
        """Registrierte Werkzeuge, die den angesprochenen Dienst abdecken."""
        low = str(text or "").lower()
        found: List[str] = []
        for pattern, names in self._SERVICE_TOOLS:
            if not re.search(pattern, low):
                continue
            for name in names:
                if name not in found and self.registry.get(name) is not None:
                    found.append(name)
        return found

    @staticmethod
    def _example_args(tool) -> str:
        """Beispielargumente fuer die Nudge - passend zu den Parametern."""
        params = tool.parameters or {}
        if "action" in params:
            action = (params["action"].get("enum") or ["liste"])[0]
            return '{"action": "%s"}' % action
        filled = {}
        for name in (tool.required or []):
            filled[name] = "..."
        return json.dumps(filled, ensure_ascii=False)

    def _capability_nudge(self, answer: str = "", query: str = "") -> str:
        """Klare Ansage: erst vorhandene Werkzeuge nutzen, sonst bauen."""
        have = self._existing_service_tools(str(answer) + " " + str(query))
        if have:
            rows = []
            for name in have:
                tool = self.registry.get(name)
                rows.append("- %s (Parameter: %s): %s" % (
                    name, ", ".join(tool.parameters) or "keine",
                    (tool.description or "").replace("\n", " ")[:160]))
            first = self.registry.get(have[0])
            return (
                "[SYSTEM] Fuer diesen Wunsch gibt es BEREITS fertige Werkzeuge "
                "- sie sind angemeldet und funktionieren:\n"
                + "\n".join(rows)
                + "\nAntworte JETZT ausschliesslich mit EINEM JSON-Aufruf auf "
                "eines davon, z.B. {\"tool\": \"%s\", \"arguments\": %s}. "
                "Fordere KEINEN neuen Zugang an, baue KEIN zweites Werkzeug und "
                "sage nicht, du haettest keinen Zugriff. Nur wenn das Werkzeug "
                "selbst einen Fehler oder eine fehlende Anmeldung meldet, darfst "
                "du handeln (action='login' bzw. request_secret)."
                % (have[0], self._example_args(first))
            )
        return (
            "[SYSTEM] Diese Antwort ist nicht erlaubt: eine fehlende "
            "Schnittstelle ist kein Grund abzulehnen - du baust sie. Antworte "
            "JETZT ausschliesslich mit EINEM JSON-Aufruf, ohne Text davor "
            "oder danach:\n"
            "- Zugang/Key noetig: {\"tool\": \"request_secret\", "
            "\"arguments\": {\"name\": \"GOOGLE_API_KEY\", \"wozu\": "
            "\"wofuer der Zugang ist\", \"url\": \"https://...\"}}\n"
            "- sonst direkt bauen: {\"tool\": \"create_tool\", "
            "\"arguments\": {\"name\": \"kalender_eintrag\", "
            "\"description\": \"was es tut\", \"code\": \"kompletter "
            "Python-Code mit TOOL-Dict und run()\", \"test_args\": \"{}\"}}\n"
            "Erster Schritt darf list_skills sein, wenn du pruefen willst, ob "
            "es das Werkzeug schon gibt. Frage den Nutzer NICHT, ob du es "
            "bauen sollst - tu es."
        )

    def _build_finished(self) -> bool:
        """Ist das Ergebnis dieser Runde wirklich fertig?

        Fuer HTML zaehlt nicht die Zeichenzahl, sondern der Abschluss: eine
        Datei ohne </style>, <body> oder </html> zeigt im Browser eine leere
        (schwarze) Seite - genau der Fehler, der als "fertig" durchging.
        """
        if not self._build_text:
            return False
        if self._build_html:
            low = self._build_text.lower()
            return (
                "</style>" in low
                and "<body" in low
                and "</body>" in low
                and "</html>" in low
            )
        return len(self._build_text) >= BUILD_MIN_CHARS

    def _note_correction(self, user_text: str) -> None:
        """Speichert Nutzer-Korrekturen als dauerhafte Regeln.

        Klare Korrekturformulierungen ("das war falsch", "ich meinte ...") und
        ausdrueckliche Regelwuensche ("ab jetzt immer ...", "nenn mich ...")
        werden gespeichert - mit letzter Tool-Aktion, falls sie frisch ist,
        sonst als allgemeine Antwort-/Verhaltensregel. Nur einmal pro Aktion.
        Die Lern-Schleife ist eine Aenderung (Stufe 2) und respektiert die
        zentrale Rechte-Einstellung.
        """
        source = self._source()
        if self.registry.tier_denial(2, source) is not None:
            log.info("Lern-Schleife uebersprungen: Quelle '%s' darf nur lesen", source)
            return
        text = " ".join(user_text.split()) if isinstance(user_text, str) else ""
        if not text or len(text) > 300:
            return
        is_correction = bool(_CORRECTION_RE.search(text))
        is_rule = bool(_RULE_RE.search(text))
        if not (is_correction or is_rule):
            return
        step = getattr(self, "_last_tool_step", None)
        recent_tool = (
            step is not None
            and (time.time() - getattr(self, "_last_tool_at", 0)) <= 600
        )
        request = getattr(self, "_last_request", "") or text
        if is_correction:
            tool = step[0] if recent_tool else "antwort"
        elif recent_tool:
            tool = step[0]
        else:
            tool = "regel"
        try:
            from jarvis.memory.learning import record_correction

            record_correction(
                request=request,
                correction=text,
                tool=tool,
            )
        except Exception:
            log.exception("Lern-Schleife: Korrektur konnte nicht gespeichert werden")
        finally:
            if recent_tool:
                self._last_tool_step = None

    @staticmethod
    def _timer_label(seconds: int) -> str:
        """Lesbare Dauer fuer die Timer-Bestaetigung."""
        if seconds >= 3600:
            hours, rest = divmod(int(seconds), 3600)
            minutes = rest // 60
            label = f"{hours} Stunde" + ("n" if hours != 1 else "")
            if minutes:
                label += f" {minutes} Minute" + ("n" if minutes != 1 else "")
            return label
        if seconds >= 60:
            minutes = int(seconds) // 60
            return f"{minutes} Minute" + ("n" if minutes != 1 else "")
        return f"{int(seconds)} Sekunde" + ("n" if int(seconds) != 1 else "")

    def _start_timer(self, seconds: int, note: str) -> str:
        """Startet einen lokalen Timer (Daemon-Thread) und bestaetigt ihn.

        Nutzt den gemeinsamen Timer-Zustand in ``schedule_tools`` (fluechtig,
        nicht persistiert) mit unveraenderter Meldung und Audit ``tool='timer'``.
        Ein Timer ist eine Aenderung (Stufe 2) und wird von der zentralen
        Rechte-Einstellung genauso begrenzt wie jedes andere Tool.
        """
        note = " ".join(str(note or "").split())[:100]
        source = self._source()
        denial = self.registry.tier_denial(2, source)
        if denial is not None:
            try:
                self.registry.audit(
                    action="denied", source=source, tool="timer",
                    args={"seconds": int(seconds), "note": note},
                    ok=False, error=denial, confirm=False, tier=2)
            except Exception:
                log.exception("Timer-Audit (verweigert) fehlgeschlagen")
            log.info("Timer verweigert (Quelle: %s): %s", source, denial)
            return denial
        try:
            started_ok, start_error = schedule_tools.add_ephemeral_timer(
                int(seconds), note, source)
        except Exception as exc:
            log.exception("Timer konnte nicht gestartet werden")
            return f"Timer konnte nicht gestartet werden: {exc}"
        if not started_ok:
            log.warning("Timer konnte nicht gestartet werden: %s", start_error)
            return f"Timer konnte nicht gestartet werden: {start_error}"
        try:
            self.registry.audit(
                action="started", source=source, tool="timer",
                args={"seconds": int(seconds), "note": note},
                ok=True, confirm=True, tier=1)
        except Exception:
            log.exception("Timer-Audit (Start) fehlgeschlagen")
        log.info("Timer gestartet: %d s%s (Quelle: %s)", int(seconds),
                 f", Notiz: {note}" if note else "", source)
        answer = f"Timer gestartet: {self._timer_label(seconds)}."
        if note:
            answer += f" ({note})"
        return answer

    def _deliver_reminder(self, text: str, source: str) -> None:
        """Stellt eine faellige Timer-/Erinnerungsmeldung an die Startquelle zu."""
        # Zustellung an die beim Start gespeicherte Quelle: Web/Telegram
        # pruefen agent._current_source im reply_ready-Slot. Nur im Leerlauf
        # kurz umschalten, damit eine laufende Anfrage nicht gestoert wird.
        switched = False
        previous_source = source
        try:
            with self._state_lock:
                previous_source = self._current_source
                if source and not self._busy:
                    self._current_source = source
                    switched = True
            self.reply_ready.emit(text)
        except Exception:
            log.exception("Timer-Benachrichtigung fehlgeschlagen")
        finally:
            if switched:
                with self._state_lock:
                    self._current_source = previous_source

    def _fire_timer(self, seconds: int, note: str, source: str) -> None:
        """Meldet den abgelaufenen Timer (Chat/Sprache/Web/Telegram)."""
        text = "Der Timer ist abgelaufen" + (f": {note}" if note else "!")
        log.info("Timer abgelaufen: %d s (Quelle: %s)", int(seconds), source)
        try:
            self.registry.audit(
                action="ok", source=source, tool="timer",
                args={"seconds": int(seconds), "note": note,
                      "event": "abgelaufen"},
                ok=True, confirm=True, tier=1)
        except Exception:
            log.exception("Timer-Audit (Ablauf) fehlgeschlagen")
        self._deliver_reminder(text, source)

    def _notify_schedule(self, text: str, source: str) -> None:
        """Meldet eine faellige Erinnerung aus dem schedule-Tool."""
        message = f"Erinnerung: {text}"
        try:
            self.registry.audit(
                action="ok", source=source or "gui", tool="schedule",
                args={"event": "abgelaufen", "text": str(text or "")[:100]},
                ok=True, confirm=True)
        except Exception:
            log.exception("Erinnerungs-Audit (Ablauf) fehlgeschlagen")
        self._deliver_reminder(message, source)

    def _process(self, user_text: str, user_content=None,
                 origin: Optional[str] = None) -> None:
        self._busy = True
        self._cancel.clear()
        self._confirm_cache = {}
        src_current = self._source()
        resolved_origin = _origin_for(
            src_current, origin or getattr(self, "_current_origin", None))
        with self._state_lock:
            self._current_origin = resolved_origin
        is_internal = resolved_origin == "internal"
        # Lern-Schleife: Korrektur der letzten Runde verbuchen und die
        # Tool-Schritte dieser Runde mitschreiben. Interne Hinweise sind nie
        # eine Nutzer-Korrektur.
        if not is_internal:
            self._note_correction(user_text)
        executed: List[Tuple[str, Dict[str, Any]]] = []
        failed_steps = 0
        self.thinking_changed.emit(True)
        # Stand der History VOR dieser Runde: bei Fehler/Abbruch wird
        # exakt bis zur user-Nachricht dieser Runde zurueckgerollt (nur
        # das user-POP liess vorher verwaiste assistant/tool-Nachrichten
        # stehen). Ueber Objekt-Identitaet suchen, denn _trim_history()
        # baut die Liste neu auf und verschiebt alle Indizes.
        turn_start = None
        turn_started = time.monotonic()
        try:
            content = user_content if user_content is not None else user_text
            user_msg = {
                "role": "user",
                "content": content,
                "origin": resolved_origin,
            }
            log.info(
                "Nutzer-Nachricht (Quelle=%s, Herkunft=%s): %s",
                src_current, resolved_origin,
                (str(user_text or ("[Bild]" if user_content is not None else ""))
                 .replace("\n", " ")[:120]),
            )
            self.history.append(user_msg)
            self._trim_history()
            try:
                turn_start = self.history.index(user_msg)
            except ValueError:
                turn_start = None

            final_answer = None
            steps = 0
            # Bau-Modus: grosse Auftraege (App, Seite, Datei, Projekt) bekommen
            # deutlich mehr Schritte und Zeit - sonst fasst das Modell nach
            # wenigen Werkzeugen zusammen und liefert etwas Halbfertiges.
            build_task = is_build_task(user_text)
            configured = max(2, int(getattr(self.settings, "max_tool_steps", 8)))
            max_steps = max(configured, BUILD_MAX_STEPS) if build_task else configured
            deadline = time.monotonic() + BUILD_TIME_BUDGET if build_task else None
            self.task_active = build_task
            self._build_chars = 0
            self._build_last_path = ""
            self._build_text = ""
            self._build_html = False
            nudges = 0
            capability_nudges = 0
            tool_refusal_nudges = 0
            if build_task:
                log.info("Bau-Modus: bis zu %d Schritte, %.0f s Zeit",
                         max_steps, BUILD_TIME_BUDGET)
                self._set_task_progress(2, "Ich fange an ...")
            # Ein abgeschnittener Tool-Aufruf (Antwortgrenze erreicht) darf
            # genau einmal wiederholt werden - danach eine ehrliche Meldung
            # statt einer Endlosschleife.
            truncation_retries = 0
            self._last_exec_sig = None
            self._last_exec_result = None
            self._last_parallel_sig = None
            self._last_parallel_result = None

            # Fast-Path: reine Konversation ("Wie geht es dir?") braucht kein
            # Werkzeug -> Tool-Liste und Tool-Regeln bleiben komplett aus dem
            # Prompt. Sobald in dieser Runde ein Tool lief, bleibt sie drin.
            tool_query = self._tool_query_with_context(user_text)
            tools_needed = (
                self.registry.needs_tools(tool_query)
                if self._tool_filter_enabled() else True
            )
            # Prompt + Tool-Liste sind innerhalb einer Runde konstant. Frueher
            # wurden sie bei JEDEM Tool-Roundtrip neu gebaut (Gedaechtnis-Suche,
            # Tool-Auswahl, JSON-Dump). Einmal bauen spart pro Folgeschritt
            # einige Millisekunden - und die Runde bleibt konsistent.
            prompt_cache: Dict[bool, str] = {}
            timing = {"prompt": 0.0, "llm": 0.0, "tool": 0.0}
            # Timer/Erinnerungen auch fuer getippte, Web- und Telegram-Eingaben
            # komplett lokal starten (kein LLM, keine Tool-Runde).
            timer_request = detect_timer_command(user_text)
            # Klare Dateisuche ("suche Datei X", "liste Dateien in Y") ist
            # lokal eindeutig: direkt ausfuehren statt erst das Modell zu
            # fragen. Spart eine komplette LLM-Runde (~1-2 s).
            direct_cmd = None
            if timer_request is None:
                direct_cmd = (
                    detect_file_command(user_text)
                    or detect_instant_safe(user_text)
                    or detect_explicit_command(user_text)
                    or detect_fast_command(user_text)
                )
            tool_attempted = False
            ok_tools: set = set()
            last_failure: Optional[Tuple[str, str]] = None
            parroted_nudges = 0
            auto_research_done = False
            while steps < max_steps:
                if self._cancel.is_set():
                    log.info("Agent verarbeitet Abbruchwunsch (Barge-In).")
                    break
                if deadline is not None and time.monotonic() > deadline:
                    log.info("Bau-Modus: Zeitbudget nach %d Schritten erreicht", steps)
                    final_answer = (
                        "Ich habe das Zeitbudget fuer diese Runde erreicht und "
                        "erst einmal aufgehoert. Was schon geschrieben ist, "
                        "bleibt liegen - sag weiter, dann mache ich an der "
                        "Stelle weiter."
                    )
                    break
                if timer_request is not None:
                    timer_seconds, timer_note = timer_request
                    timer_request = None
                    final_answer = self._start_timer(timer_seconds, timer_note)
                    break
                if build_task:
                    self._set_task_progress(
                        int(min(90, 5 + 85.0 * steps / max(max_steps, 1))),
                        f"Schritt {steps + 1} von bis zu {max_steps}",
                    )
                # Automatische Recherche: Wissensfragen bekommen vor der
                # ersten Antwort Angaben aus serioesen Quellen in den Kontext.
                # Laeuft nur einmal pro Runde, nie fuer klare Steuerbefehle,
                # Timer, Bau-Aufgaben oder interne Hinweise.
                if (not auto_research_done and steps == 0
                        and direct_cmd is None and timer_request is None
                        and not build_task and not is_internal
                        and user_content is None):
                    auto_research_done = True
                    try:
                        if auto_research.needs_research(user_text):
                            self.status_message.emit(
                                "Informiere mich in zuverlaessigen Quellen ...")
                            ok_research, research_text = \
                                auto_research.research_for_answer(user_text)
                            if ok_research and research_text:
                                self.history.append(_internal_message(
                                    research_text, "auto_research"))
                                # Recherche-Werkzeuge fuer Rueckfragen bereithalten.
                                tools_needed = True
                                log.info(
                                    "Auto-Recherche: %d Zeichen Quellen fuer '%s'",
                                    len(research_text),
                                    auto_research.topic_query(user_text)[:80],
                                )
                            else:
                                log.info("Auto-Recherche ohne Ergebnis: %s",
                                         str(research_text)[:120])
                    except Exception:
                        log.exception("Auto-Recherche fehlgeschlagen")
                if direct_cmd is not None:
                    tool_name, arguments = direct_cmd
                    direct_cmd = None
                    ok, error_message = self.registry.validate(
                        tool_name, dict(arguments))
                    if ok:
                        # Job 4.2: Bestaetigungs-/Quellenpflicht gilt auch im
                        # Direktpfad (Stufe 3 immer, Stufe 2 remote immer).
                        src = self._source()
                        probe = self._tool_for_call(tool_name, arguments)
                        direct_approved = False
                        if (probe is not None
                                and self.registry.requires_confirmation(
                                    tool_name, dict(arguments), src)
                                and getattr(self.settings,
                                            "require_confirmation", True)):
                            direct_approved = self._ask_confirmation(
                                tool_name,
                                probe.confirmation_text(dict(arguments)),
                                dict(arguments), source=src)
                            if not direct_approved:
                                self.registry.audit(
                                    action="denied", source=src,
                                    tool=tool_name, args=dict(arguments),
                                    ok=False, error="Bestaetigung abgelehnt",
                                    confirm=False, tier=probe.tier)
                                final_answer = (
                                    "Verstanden - ich habe nichts geaendert.")
                                break
                        self.history.append({
                            "role": "assistant",
                            "content": json.dumps(
                                {"tool": tool_name, "arguments": arguments},
                                ensure_ascii=False,
                            ),
                        })
                        self.tool_started.emit(tool_name, dict(arguments))
                        if _is_clip_save_call(tool_name, arguments):
                            self.status_message.emit("Clip wird gespeichert ...")
                            _play_clip_ack()
                        else:
                            self.status_message.emit(f"Fuehre aus: {tool_name} ...")
                        tool_attempted = True
                        t_tool = time.monotonic()
                        success, result_text = self.registry.execute(
                            tool_name, arguments, source=src,
                            confirm_approved=direct_approved)
                        timing["tool"] += time.monotonic() - t_tool
                        log.info("Direkt-Tool '%s' -> %s", tool_name,
                                 "OK" if success else "FEHLER")
                        self.tool_finished.emit(tool_name, success, result_text)
                        self._track_tool(tool_name, arguments, success,
                                         result_text, user_text, executed)
                        if success:
                            _record_ok_tool(ok_tools, tool_name, arguments)
                        else:
                            failed_steps += 1
                            last_failure = _failure_entry(tool_name, arguments, result_text)
                        tag = "[TOOL RESULT]" if success else "[TOOL ERROR]"
                        self.history.append(_tool_result_message(
                            tag, tool_name, result_text,
                            vision_ok=self._vision_ok))
                        final_answer = (
                            _file_result_answer(result_text)
                            if success else result_text
                        )
                        if success and _is_clip_save_call(tool_name, arguments):
                            final_answer = (
                                f"{final_answer} Soll ich den Clip öffnen?"
                            )
                        break
                    log.warning("Direkt-Tool '%s' ungueltig: %s",
                                tool_name, error_message)
                use_tools = tools_needed or steps > 0
                if use_tools not in prompt_cache:
                    t_prompt = time.monotonic()
                    allow_think = bool(self._want_thinking(
                        user_text, use_tools, build_task))
                    prompt_cache[use_tools] = build_system_prompt(
                        self.registry.specs_json(
                            compact=self._use_compact_specs(),
                            query=tool_query if (self._tool_filter_enabled() and use_tools) else "",
                            # Bau-Modus: nur Schreib-/Recherche-Werkzeuge -
                            # sonst greift das Modell zu open_url statt zu tippen.
                            only=BUILD_TOOLS if build_task else None,
                            # Filter-Schalter aus: weiterhin alle Tools senden.
                            full=(use_tools and not build_task
                                  and not self._tool_filter_enabled()),
                        ) if use_tools else "",
                        user_query=user_text,
                        tools_enabled=use_tools,
                        compact=self._use_compact_specs(),
                        build_mode=build_task,
                        # Schalter "Vor Aktionen nachfragen": aus -> der Prompt
                        # sagt ausdruecklich, dass direkt gehandelt wird.
                        auto_approve=not bool(getattr(
                            self.settings, "require_confirmation", True)),
                        # Echte Laufzeitwerte (Modell, Stimme, Spracherkennung):
                        # damit beantwortet das Modell Fragen zu sich selbst,
                        # statt zu raten oder ein Werkzeug zu rufen.
                        runtime=runtime_block(self.settings, source=self._source()),
                        allow_thinking=allow_think,
                        # Im Live-Anruf gelten Telefon-Regeln (kurz, auflegen
                        # moeglich, alle lokalen Werkzeuge erlaubt).
                        call_mode=(self._source() == "call"),
                    )
                    timing["prompt"] += time.monotonic() - t_prompt
                messages = [
                    {"role": "system", "content": prompt_cache[use_tools]}
                ] + self.history
                # Das JSON-Werkzeugprotokoll gilt fuer lokale UND API-Modelle;
                # die Erinnerung verhindert falsche Tool-Wahl (write_file statt
                # open_path) und nennt den zuletzt genannten Dateipfad.
                if use_tools:
                    messages = self._with_local_tool_reminder(messages)
                self.status_message.emit("Denke nach ...")
                # Denkprozess (CoT) und finale Antwort getrennt empfangen.
                # Nur die finale Antwort darf spaeter in Chat/TTS landen.
                # Mit Streaming erscheinen die ersten Woerter sofort in der UI.
                t_llm = time.monotonic()
                call_kwargs: Dict[str, Any] = {}
                # Bau-Modus: 4096 Token, damit grosse Dateien in Teilen fertig
                # werden (1024 Token reichen nur fuer ~60 Zeilen).
                if build_task:
                    call_kwargs["max_tokens"] = BUILD_MAX_TOKENS
                think = self._want_thinking(user_text, use_tools, build_task)
                if think is not None:
                    call_kwargs["enable_thinking"] = think
                raw, thought = self._chat_streaming(messages, **call_kwargs)
                timing["llm"] += time.monotonic() - t_llm
                # Defensive Aufraeumung: Sollten trotzdem Thinking-Tags
                # (evtl. mit eingebetteten Tool-JSON) durchkommen, werden sie
                # hier erneut abgetrennt - nie in Tool-Parsing/Antwort mischen.
                if thought or "<thinking>" in raw or "[thinking]" in raw:
                    extra_thought, raw = split_reasoning(raw)
                    if extra_thought:
                        thought = (thought + "\n\n" + extra_thought).strip() if thought else extra_thought
                if thought:
                    self.thought_ready.emit(thought)

                calls, display_text = extract_tool_calls(raw)
                call = calls[0] if calls else None
                if call is not None:
                    # Ein Tool-Aufruf ist KEINE sichtbare Antwort -> bereits
                    # gestreamten Zwischentext verwerfen.
                    self.reply_stream_reset.emit()
                if call is None and looks_like_tool_call(raw):
                    # Kein gueltiges JSON, aber die Form eines Aufrufs: das
                    # Modell ist mitten im Aufruf an die Antwortgrenze
                    # gelaufen (z.B. langer HTML-Code). Der halbe JSON-Text
                    # darf NIE als Antwort im Chat landen oder vorgelesen
                    # werden - lieber einmal gezielt aufteilen lassen.
                    self.reply_stream_reset.emit()
                    log.warning(
                        "Unvollstaendiger Tool-Aufruf (%d Zeichen) - Aufteilung anfordern.",
                        len(raw),
                    )
                    if truncation_retries < (
                        BUILD_TRUNCATION_RETRIES if build_task else 1
                    ):
                        truncation_retries += 1
                        self.history.append({"role": "assistant", "content": raw})
                        self.history.append(_internal_message(
                            _TRUNCATION_HINT, "truncation_hint"))
                        steps += 1
                        self.status_message.emit("Teile die Aufgabe auf ...")
                        continue
                    final_answer = (
                        "Der Werkzeug-Aufruf war zu lang fuer eine Antwort und "
                        "wurde abgebrochen - es wurde nichts ausgefuehrt. Sag mir "
                        "kurz, welchen Teil ich zuerst machen soll, dann teile "
                        "ich es in kleinere Schritte."
                    )
                    break
                if call is None:
                    answer_text = display_text or raw.strip()
                    if (tool_attempted and last_failure is not None
                            and not answer_text.strip()):
                        final_answer = (
                            "Das hat nicht geklappt: "
                            + self._clean_failure_text(last_failure[1])
                        )
                        break
                    if (not build_task and parroted_nudges < 1
                            and steps < max_steps - 1
                            and not _REPEAT_REQUEST_RE.search(user_text or "")
                            and self._is_parroted_reply(
                                answer_text, self.history, user_text)):
                        parroted_nudges += 1
                        log.info(
                            "Antwort wiederholt eine fruehere Antwort - "
                            "neue Formulierung anfordern."
                        )
                        self.reply_stream_reset.emit()
                        self.history.append({"role": "assistant", "content": raw})
                        self.history.append(_internal_message(
                            _REPEAT_NUDGE, "repeat_nudge"))
                        steps += 1
                        continue
                    # Sicherheitsnetz: klare Aktions-Befehle direkt ausfuehren,
                    # wenn das Modell nur mit Text 'ablehnt'. Nach einem bereits
                    # versuchten oder fehlgeschlagenen Werkzeug in dieser Runde
                    # wird NIE blind ein anderes Werkzeug nachgeschoben.
                    forced = (None if tool_attempted else detect_command(user_text))
                    if forced is not None:
                        tool_name, arguments = forced
                        ok, error_message = self.registry.validate(tool_name, dict(arguments))
                        if ok:
                            tool_attempted = True
                            tool = self._tool_for_call(tool_name, arguments)
                            src_fb = self._source()
                            confirm_approved = False
                            if (self.registry.requires_confirmation(
                                    tool_name, dict(arguments), src_fb)
                                    and getattr(
                                self.settings, "require_confirmation", True
                            )):
                                confirm_approved = self._ask_confirmation(
                                    tool_name,
                                    tool.confirmation_text(dict(arguments)),
                                    dict(arguments), source=src_fb,
                                )
                                if not confirm_approved:
                                    self.registry.audit(
                                        action="denied", source=src_fb,
                                        tool=tool_name, args=dict(arguments),
                                        ok=False, error="Bestaetigung abgelehnt",
                                        confirm=False, tier=tool.tier)
                                    final_answer = "Verstanden - ich habe nichts geoeffnet."
                                    break
                            self.history.append({
                                "role": "assistant",
                                "content": json.dumps(
                                    {"tool": tool_name, "arguments": arguments},
                                    ensure_ascii=False,
                                ),
                            })
                            self.reply_stream_reset.emit()
                            self.tool_started.emit(tool_name, dict(arguments))
                            if _is_clip_save_call(tool_name, arguments):
                                self.status_message.emit("Clip wird gespeichert ...")
                                _play_clip_ack()
                            else:
                                self.status_message.emit(f"Fuehre aus: {tool_name} ...")
                            success, result_text = self.registry.execute(
                                tool_name, arguments, source=src_fb,
                                confirm_approved=confirm_approved)
                            log.info("Fallback-Tool '%s' -> %s", tool_name, "OK" if success else "FEHLER")
                            self.tool_finished.emit(tool_name, success, result_text)
                            self._track_tool(tool_name, arguments, success,
                                             result_text, user_text, executed)
                            if success:
                                _record_ok_tool(ok_tools, tool_name, arguments)
                            else:
                                failed_steps += 1
                                last_failure = _failure_entry(tool_name, arguments, result_text)
                            tag = "[TOOL RESULT]" if success else "[TOOL ERROR]"
                            self.history.append(
                                _tool_result_message(tag, tool_name, result_text,
                                                     vision_ok=self._vision_ok)
                            )
                            final_answer = result_text
                            break
                    # Sicherheitsnetz Gedaechtnis: 'Merke dir ...' / 'Mein Name ist ...'
                    mem = (None if (tool_attempted or is_internal)
                           else detect_memory_command(user_text))
                    if mem is not None:
                        tool_name, arguments = mem
                        ok, error_message = self.registry.validate(tool_name, dict(arguments))
                        if ok:
                            tool_attempted = True
                            src_mem = self._source()
                            confirm_approved = False
                            tool = self._tool_for_call(tool_name, arguments)
                            if (tool is not None
                                    and self.registry.requires_confirmation(
                                        tool_name, dict(arguments), src_mem)
                                    and getattr(self.settings,
                                                "require_confirmation", True)):
                                confirm_approved = self._ask_confirmation(
                                    tool_name,
                                    tool.confirmation_text(dict(arguments)),
                                    dict(arguments), source=src_mem)
                                if not confirm_approved:
                                    self.registry.audit(
                                        action="denied", source=src_mem,
                                        tool=tool_name, args=dict(arguments),
                                        ok=False, error="Bestaetigung abgelehnt",
                                        confirm=False, tier=tool.tier)
                                    final_answer = (
                                        "Verstanden - ich habe nichts geaendert.")
                                    break
                            self.history.append({
                                "role": "assistant",
                                "content": json.dumps(
                                    {"tool": tool_name, "arguments": arguments},
                                    ensure_ascii=False,
                                ),
                            })
                            self.reply_stream_reset.emit()
                            self.tool_started.emit(tool_name, dict(arguments))
                            if _is_clip_save_call(tool_name, arguments):
                                self.status_message.emit("Clip wird gespeichert ...")
                                _play_clip_ack()
                            else:
                                self.status_message.emit(f"Fuehre aus: {tool_name} ...")
                            success, result_text = self.registry.execute(
                                tool_name, arguments, source=src_mem,
                                confirm_approved=confirm_approved)
                            log.info("Gedaechtnis-Tool '%s' -> %s", tool_name, "OK" if success else "FEHLER")
                            self.tool_finished.emit(tool_name, success, result_text)
                            self._track_tool(tool_name, arguments, success,
                                             result_text, user_text, executed)
                            if success:
                                _record_ok_tool(ok_tools, tool_name, arguments)
                            else:
                                failed_steps += 1
                                last_failure = _failure_entry(tool_name, arguments, result_text)
                            tag = "[TOOL RESULT]" if success else "[TOOL ERROR]"
                            self.history.append(
                                _tool_result_message(tag, tool_name, result_text,
                                                     vision_ok=self._vision_ok)
                            )
                            if tool_name == "recall":
                                final_answer = result_text
                            else:
                                detail = (arguments.get("detail") or result_text)
                                final_answer = (
                                    f"Ich habe mir gemerkt: {detail}."
                                    if success else result_text
                                )
                            break
                    if (build_task and nudges < BUILD_MAX_NUDGES
                            and steps < max_steps - 1
                            and not self._build_finished()):
                        # Das Modell wollte schon zusammenfassen, obwohl noch
                        # fast nichts auf der Platte steht: weiterarbeiten.
                        nudges += 1
                        log.info(
                            "Bau-Modus: erst %d Zeichen geschrieben - "
                            "weiterarbeiten (Erinnerung %d)",
                            self._build_chars, nudges,
                        )
                        self.reply_stream_reset.emit()
                        self.history.append({"role": "assistant", "content": raw})
                        self.history.append(_internal_message(
                            self._build_nudge(), "build_nudge"))
                        steps += 1
                        self._set_task_progress(
                            int(min(90, 5 + 85.0 * steps / max(max_steps, 1))),
                            f"Schritt {steps + 1} von bis zu {max_steps}",
                        )
                        continue
                    if (not build_task and use_tools
                            and tool_refusal_nudges < 2
                            and capability_nudges == 0
                            and steps < max_steps - 1
                            and not tool_attempted
                            and self._is_tool_refusal(
                                display_text or raw, user_text)):
                        tool_refusal_nudges += 1
                        log.info(
                            "Falsch-Ablehnung erkannt - Werkzeug-Nudge %d",
                            tool_refusal_nudges,
                        )
                        self.reply_stream_reset.emit()
                        self.history.append(
                            {"role": "assistant", "content": raw})
                        self.history.append(_internal_message(
                            self._tool_refusal_nudge(user_text),
                            "tool_refusal_nudge"))
                        steps += 1
                        continue
                    if (not build_task
                            and capability_nudges < _CAPABILITY_MAX_NUDGES
                            and steps < max_steps - 1
                            and self._is_capability_refusal(
                                display_text or raw, user_text)):
                        # Ausrede statt Bauen: Auftrag erteilen und weiter.
                        capability_nudges += 1
                        existing = self._existing_service_tools(
                            str(display_text or raw) + " " + str(user_text))
                        log.info(
                            "Werkstatt: fehlende Faehigkeit erkannt - "
                            "Werkzeug/Zugang wird verlangt (%d, vorhanden: %s)",
                            capability_nudges,
                            ", ".join(existing) or "keins",
                        )
                        self.reply_stream_reset.emit()
                        self.history.append(
                            {"role": "assistant", "content": raw})
                        self.history.append(_internal_message(
                            self._capability_nudge(
                                display_text or raw, user_text),
                            "capability_nudge"))
                        steps += 1
                        continue
                    final_answer = display_text or raw.strip()
                    break

                # Mehrere unabhaengige Aktionen in EINER Antwort: parallel
                # ausfuehren statt nacheinander (spart bei zwei Aktionen die
                # Summe der Wartezeiten). Riskante Aufrufe bleiben sequenziell.
                if len(calls) > 1 and self._parallel_calls_allowed(calls):
                    parallel_sig = frozenset(
                        _tool_call_signature(item) for item in calls)
                    if parallel_sig == self._last_parallel_sig:
                        log.info("Derselbe Mehrfach-Aufruf erneut - Schleife beendet.")
                        final_answer = (self._last_parallel_result
                                        or "Das habe ich bereits erledigt.")
                        break
                    self.history.append({
                        "role": "assistant",
                        "content": json.dumps(calls, ensure_ascii=False),
                    })
                    tool_attempted = True
                    t_tool = time.monotonic()
                    results, all_terminal = self._run_calls_parallel(calls)
                    timing["tool"] += time.monotonic() - t_tool
                    for parallel_call, (name, success, result_text) in zip(calls, results):
                        tag = "[TOOL RESULT]" if success else "[TOOL ERROR]"
                        self.history.append(_tool_result_message(
                            tag, name, result_text, vision_ok=self._vision_ok))
                        self._track_tool(name, parallel_call.get("arguments"),
                                         success, result_text, user_text, executed)
                        if success:
                            _record_ok_tool(ok_tools, name,
                                            parallel_call.get("arguments"))
                        else:
                            failed_steps += 1
                            last_failure = _failure_entry(
                                name, parallel_call.get("arguments"),
                                result_text)
                    steps += 1
                    self._last_exec_sig = None
                    self._last_exec_result = None
                    self._last_parallel_sig = parallel_sig
                    self._last_parallel_result = self._combine_tool_results(
                        results, calls)
                    if all_terminal and not _CHAIN_HINT_RE.search(user_text or ""):
                        final_answer = self._last_parallel_result
                        break
                    continue
                if len(calls) > 1:
                    log.info(
                        "Mehrfach-Aufruf enthaelt riskante/ungueltige Aktionen "
                        "- wird sequenziell abgearbeitet.")

                tool_name = call.get("tool", "")
                arguments = call.get("arguments") or {}
                # Haeufig halluzinierte Werkzeugnamen auf das echte Tool
                # umbiegen (z.B. "get_location" -> maps(action='geocode', wo='mir')).
                if str(tool_name).strip().lower() in {
                        "get_location", "phone_location", "get_phone_location",
                        "get_standort", "standort_abfragen", "location", "my_location",
                        "standort", "mein_standort"}:
                    log.info("Tool-Alias '%s' -> maps(action=geocode, wo=mir)",
                             tool_name)
                    tool_name = "maps"
                    arguments = {"action": "geocode", "wo": "mir"}
                    call = {"tool": tool_name, "arguments": arguments}
                tool_name, arguments = _reroute_tool_call(
                    user_text, tool_name, arguments)
                call = {"tool": tool_name, "arguments": arguments}
                log.info("Modell fordert Tool '%s' an: %s", tool_name, arguments)

                # Bau-Modus: alles ausser Schreiben/Recherchieren wird mit
                # einem klaren Hinweis abgelehnt - sonst oeffnet das Modell
                # den Browser und schreibt nie eine Datei.
                if build_task and tool_name not in BUILD_TOOLS:
                    tool_attempted = True
                    nudges += 1
                    if nudges <= BUILD_MAX_NUDGES:
                        log.info(
                            "Bau-Modus: '%s' nicht erlaubt - Weiterarbeiten "
                            "(Erinnerung %d)", tool_name, nudges,
                        )
                        self.history.append({
                            "role": "assistant",
                            "content": json.dumps(call, ensure_ascii=False),
                        })
                        self.history.append(_internal_message(
                            (
                                f"[TOOL ERROR] '{tool_name}' ist im Bau-Modus "
                                "nicht verfuegbar. Erlaubt sind: "
                                + ", ".join(BUILD_TOOLS)
                                + ". Schreibe die Datei jetzt mit write_file, "
                                "danach die weiteren Abschnitte mit append_file."
                            ),
                            "build_mode_tool_denied",
                        ))
                        steps += 1
                        continue
                    # Auch nach allen Erinnerungen kein erlaubtes Werkzeug:
                    # der Aufruf wird NICHT doch ausgefuehrt.
                    log.info(
                        "Bau-Modus: '%s' trotz Erinnerung nicht erlaubt - "
                        "Runde beendet", tool_name,
                    )
                    final_answer = (
                        "Ich komme beim Schreiben gerade nicht weiter. Sag "
                        "mir kurz, welchen Teil ich als Naechstes schreiben "
                        "soll."
                    )
                    break

                # Duplikat-Schutz VOR der Ausfuehrung: Fordert das Modell
                # EXAKT dieselbe Aktion erneut an (gleicher Tool + gleiche
                # Argumente), nicht nochmal ausfuehren - sonst wuerde z.B.
                # ein zweites YouTube-Fenster geoeffnet.
                try:
                    sig = (tool_name, json.dumps(arguments, sort_keys=True, ensure_ascii=False))
                except Exception:
                    sig = (tool_name, str(arguments))
                if sig == self._last_exec_sig:
                    if build_task and nudges < BUILD_MAX_NUDGES:
                        # Im Bau-Modus ist eine Wiederholung kein Grund
                        # aufzuhoeren - der naechste Abschnitt fehlt noch.
                        nudges += 1
                        self.history.append({"role": "assistant", "content": raw})
                        self.history.append(_internal_message(
                            self._build_nudge(), "build_nudge"))
                        steps += 1
                        continue
                    log.info("Doppelte Aktion '%s' ignoriert - Schleife beendet.", tool_name)
                    if self._last_exec_result:
                        final_answer = self._last_exec_result
                    elif last_failure is not None:
                        final_answer = (
                            "Das hat nicht geklappt: "
                            + self._clean_failure_text(last_failure[1])
                        )
                    else:
                        final_answer = "Das hat nicht geklappt."
                    break

                ok, error_message = self.registry.validate(tool_name, dict(arguments))
                if not ok:
                    log.warning("Tool '%s' ungueltig: %s", tool_name, error_message)
                    tool_attempted = True
                    last_failure = _failure_entry(
                        tool_name, arguments, error_message)
                    self.history.append({
                        "role": "assistant",
                        "content": json.dumps(call, ensure_ascii=False),
                    })
                    self.history.append(_internal_message(
                        (f"[TOOL ERROR] {error_message} Korrigiere den Aufruf "
                         "mit einem vorhandenen Werkzeug aus der Liste oben. "
                         "Behaupte NICHT, ein Werkzeug fehle oder du koenntest "
                         "Maus/Tastatur/Fenster/Browser nicht steuern. "
                         "Erlaubte Namen nicht erfinden."),
                        "tool_invalid_error",
                    ))
                    steps += 1
                    continue

                tool = self._tool_for_call(tool_name, arguments)
                src_main = self._source()
                confirm_approved = False
                if (self.registry.requires_confirmation(
                        tool_name, dict(arguments), src_main)
                        and getattr(self.settings, "require_confirmation", True)):
                    confirm_approved = self._ask_confirmation(
                        tool_name, tool.confirmation_text(dict(arguments)),
                        dict(arguments), source=src_main
                    )
                    if not confirm_approved:
                        self.registry.audit(
                            action="denied", source=src_main, tool=tool_name,
                            args=dict(arguments), ok=False,
                            error="Bestaetigung abgelehnt", confirm=False,
                            tier=tool.tier)
                        tool_attempted = True
                        self.history.append({
                            "role": "assistant",
                            "content": json.dumps(call, ensure_ascii=False),
                        })
                        self.history.append(_internal_message(
                            "[TOOL RESULT] Der Benutzer hat diese Aktion abgelehnt. Bestaetige kurz die Ablehnung und frage, wie es weitergehen soll.",
                            "confirmation_denied",
                        ))
                        steps += 1
                        continue

                tool_attempted = True
                self.history.append({
                    "role": "assistant",
                    "content": json.dumps(call, ensure_ascii=False),
                })
                self.tool_started.emit(tool_name, dict(arguments))
                if _is_clip_save_call(tool_name, arguments):
                    self.status_message.emit("Clip wird gespeichert ...")
                    _play_clip_ack()
                else:
                    self.status_message.emit(f"Fuehre aus: {tool_name} ...")
                t_tool = time.monotonic()
                success, result_text = self.registry.execute(
                    tool_name, arguments, source=src_main,
                    confirm_approved=confirm_approved)
                timing["tool"] += time.monotonic() - t_tool
                log.info("Tool '%s' -> %s", tool_name, "OK" if success else "FEHLER")
                self.tool_finished.emit(tool_name, success, result_text)
                self._track_tool(tool_name, arguments, success,
                                 result_text, user_text, executed)
                if success:
                    _record_ok_tool(ok_tools, tool_name, arguments)
                else:
                    failed_steps += 1
                    last_failure = _failure_entry(tool_name, arguments, result_text)

                tag = "[TOOL RESULT]" if success else "[TOOL ERROR]"
                self.history.append(_tool_result_message(
                    tag, tool_name, result_text, vision_ok=self._vision_ok))
                steps += 1

                # Multitasking/Ketten: Nach einer terminalen Aktion (oeffnen,
                # abspielen ...) NICHT sofort abbrechen - der Nutzer kann in
                # EINEM Satz mehrere Handlungen verlangen ("oeffne Chrome und
                # schliesse danach Discord"). Die Schleife laeuft weiter; das
                # Modell liefert entweder den naechsten Tool-Aufruf oder die
                # finale Bestaetigung. Schutz vor Doppelausfuehrung steht
                # VOR der Ausfuehrung (siehe oben).
                self._last_exec_sig = sig
                self._last_exec_result = result_text if success else None

                # Geschwindigkeit: Einfache Einzelaktion -> sofort abschlies-
                # sen (spart einen kompletten LLM-Durchlauf, der beim Cloud-
                # Modell 30+ Sekunden kosten kann). Nur wenn der Nutzertext
                # nach einer Kette klingt ("und", "dann", "danach" ...),
                # weiterlaufen und das Modell entscheiden lassen.
                if (tool.terminal and success and not build_task
                        and not _CHAIN_HINT_RE.search(user_text or "")):
                    if tool_name in ("search_files", "list_files"):
                        final_answer = _file_result_answer(result_text)
                    else:
                        final_answer = result_text
                    break

            if self._cancel.is_set():
                # Unterbrochen: keine Antwort ausgeben, History komplett
                # auf den Stand vor dieser Runde zuruecksetzen (sonst
                # haengen Tool-Nachrichten ohne finale Antwort drin).
                self._cancel.clear()
                self._rollback_turn(turn_start)
                self.reply_ready.emit("")
            elif final_answer is None:
                final_answer = (
                    "Ich habe die Aufgabe nach mehreren Werkzeug-Schritten abgebrochen. "
                    "Versuche es bitte mit einer einfacheren Anweisung."
                )
            else:
                # Interne Protokoll-Tags ([TOOL RESULT] etc.) duerfen nie
                # in Chat/TTS landen.
                final_answer = clean_answer(final_answer)
                final_answer = final_answer.strip() or "(Keine Antwort erhalten.)"
                guarded = self._guard_truthful_answer(
                    final_answer, user_text, ok_tools, last_failure,
                )
                if guarded != final_answer:
                    log.warning(
                        "Erfolgsbehauptung ohne Tool-Erfolg korrigiert: %r -> %r",
                        final_answer[:120], guarded[:120],
                    )
                final_answer = guarded
                log.info(
                    "Antwort in %.2f s (Prompt %.0f ms, LLM %.0f ms, Tools %.0f ms, %d Schritt(e))",
                    time.monotonic() - turn_started,
                    timing.get("prompt", 0.0) * 1000,
                    timing.get("llm", 0.0) * 1000,
                    timing.get("tool", 0.0) * 1000,
                    steps,
                )
                self.history.append({"role": "assistant", "content": final_answer})
                # Kurzzeit-Gedaechtnis: Dialogrunde automatisch wegschreiben
                # (wird fuer SYSTEM-PROMPT-KONtext aktueller Fragen genutzt).
                try:
                    if (not is_internal and isinstance(user_text, str)
                            and user_text.strip()):
                        from jarvis.memory.store import remember_conversation
                        remember_conversation(
                            user_text, final_answer, origin=resolved_origin)
                except Exception:
                    log.exception("ST-Gedaechtnis konnte nicht geschrieben werden")
                # Lern-Schleife: eine erfolgreiche mehrstufige Kette wird als
                # wiederverwendbarer Ablauf gemerkt (Hermes-Idee "skills").
                if (not is_internal and len(executed) >= 2
                        and failed_steps == 0 and isinstance(user_text, str)):
                    try:
                        from jarvis.memory.learning import record_skill

                        record_skill(user_text, executed, origin=resolved_origin)
                    except Exception:
                        log.exception("Lern-Schleife: Ablauf nicht gespeichert")
                self.reply_ready.emit(final_answer)

        except LMStudioRequestCancelled:
            # Der Nutzer hat abgebrochen. Das ist kein Fehler: Runde
            # zurueckrollen, History bereinigen, keine Fehlermeldung.
            self._cancel.clear()
            self._rollback_turn(turn_start)
            log.info("Anfrage vom Nutzer abgebrochen.")
            self.reply_ready.emit("")
        except LMStudioError as exc:
            # Runde komplett zurueckrollen: nur das letzte user-Poppen
            # liess Tool-Call/Ergebnis-Nachrichten ohne Partner stehen
            # (defekte Historie fuer die naechste Anfrage).
            self._rollback_turn(turn_start)
            log.error("LM-Studio-Fehler: %s", exc)
            self.reply_stream_reset.emit()
            self.error_occurred.emit(str(exc))
        except Exception as exc:
            self._rollback_turn(turn_start)
            log.exception("Unerwarteter Agenten-Fehler")
            self.reply_stream_reset.emit()
            self.error_occurred.emit(f"Unerwarteter Fehler: {exc}")
        finally:
            self.task_active = False
            self._set_task_progress(0, "")
            # Pending UNTER SCHLOSS sichten: erst abarbeiten, dann busy
            # freigeben. Vorher wurde busy zuerst False gesetzt - ein
            # paralleler submit() konnte dazwischen starten und es lief
            # ZWEI Worker gleichzeitig.
            with self._state_lock:
                pending = self._pending_text
                pending_source = self._pending_source
                pending_origin = self._pending_origin
                if pending is None and self._pending_content is not None:
                    pending = self._pending_content
                if pending is None:
                    self._busy = False
                else:
                    self._pending_text = None
                    self._pending_content = None
                    self._pending_source = None
                    self._pending_origin = None
            self.thinking_changed.emit(False)
            self.status_message.emit("Bereit")
            if pending is not None:
                log.info("Verarbeite gereihte Anfrage")
                try:
                    queued_origin = pending_origin or _origin_for(
                        pending_source or ("web" if isinstance(pending, list) else "gui"))
                    if isinstance(pending, list):
                        with self._state_lock:
                            self._current_source = pending_source or "web"
                            self._current_origin = queued_origin
                        threading.Thread(
                            target=self._process,
                            args=("Bild",),
                            kwargs={"user_content": pending,
                                    "origin": queued_origin},
                            daemon=True,
                        ).start()
                    else:
                        with self._state_lock:
                            self._current_source = pending_source or "gui"
                            self._current_origin = queued_origin
                        threading.Thread(
                            target=self._process,
                            args=(pending,),
                            kwargs={"origin": queued_origin},
                            daemon=True,
                        ).start()
                except Exception:
                    # Thread nicht startbar -> busy trotzdem freigeben,
                    # sonst haengt Jarvis fuer alle Folgeanfragen.
                    log.exception("Naechste Anfrage konnte nicht gestartet werden")
                    with self._state_lock:
                        self._busy = False

    def _ask_confirmation(self, tool_name: str, message: str,
                          args: Optional[Dict[str, Any]] = None,
                          source: str = "gui") -> bool:
        # Selbe risikoreiche Aktion innerhalb eines Durchlaufs nicht ein zweites Mal fragen.
        # Job 4.2: Bei entfernten Quellen wird die Bestaetigung STRENG an die
        # konkrete Aktion gebunden (Werkzeug + Argumente) - kein Tag-Gruppen-
        # Cache, damit keine Sammelfreigabe eine andere Aktion gilt.
        tool = self._tool_for_call(tool_name, args)
        tag = getattr(tool, "confirm_tag", None) if tool is not None else None
        src = (source or "gui").strip().lower()
        remote = src in REMOTE_SOURCES
        build_workshop = (
            not remote
            and bool(getattr(self, "task_active", False))
            and tool_name in _BUILD_WORKSHOP_TOOLS
        )
        if build_workshop:
            # Im Bau-Modus einmal pro Bau-Aufgabe fragen statt bei jedem
            # Schreibvorgang an write_own_source/create_tool.
            cache_key = ("build_workshop",)
            message = (message or tool_name) + _BUILD_WORKSHOP_NOTE
        elif tag and not remote:
            cache_key = (tag,)
        else:
            norm = tuple(sorted((k, str(v)) for k, v in (args or {}).items()))
            cache_key = (tool_name, norm)
        if cache_key in self._confirm_cache:
            log.info("Bestaetigung fuer '%s' bereits in diesem Durchlauf beantwortet: %s", tool_name, self._confirm_cache[cache_key])
            return self._confirm_cache[cache_key]

        log.info("Bestaetigung angefordert fuer Tool '%s'", tool_name)

        # Optionaler externer Provider (Telegram/Web): wenn einer ein Ergebnis
        # liefert, wird der GUI-Dialog uebersprungen.
        providers = self.confirmation_provider
        if providers is not None:
            if isinstance(providers, (list, tuple)):
                provider_list = list(providers)
            else:
                provider_list = [providers]
            for provider in provider_list:
                try:
                    external = provider(tool_name, message, args)
                except Exception:
                    log.exception("Bestaetigungs-Provider fehlgeschlagen")
                    external = None
                if external is not None:
                    log.info("Bestaetigung '%s' (extern): %s", tool_name, external)
                    self._confirm_cache[cache_key] = bool(external)
                    return bool(external)

        self.status_message.emit("Warte auf Bestaetigung ...")
        self._confirm_event.clear()
        self._confirm_result = False
        self.confirmation_needed.emit(f"Aktion bestaetigen: {tool_name}", message)
        timeout = int(getattr(self.settings, "confirm_timeout", CONFIRM_TIMEOUT_SECONDS))
        approved_event = self._confirm_event.wait(timeout=timeout)
        result = self._confirm_result if approved_event else False
        log.info("Bestaetigung '%s': %s", tool_name, result)
        self._confirm_cache[cache_key] = result
        return result

    def _trim_history(self) -> None:
        """Haelt den Verlauf im Limit. Bei langen Gespraechen werden alte
        Runden per LLM knapp zusammengefasst, damit der Kontext nicht ueberlaeuft
        (lokale Modelle haben begrenzten Kontext) und wichtige Fakten erhalten
        bleiben."""
        limit = max(4, int(getattr(self.settings, "history_limit", 8))) * 2
        if len(self.history) <= limit:
            return
        keep = max(4, limit - 4)
        old = self.history[:-keep]
        recent = self.history[-keep:]
        summary = self._summarize(old)
        if summary:
            # Aeltere Gespraechsteile zusaetzlich dauerhaft im Gedaechtnis
            # zusammenfassen (rollender Summary-Eintrag, ueberlebt Neustarts).
            try:
                from jarvis.memory.store import record_conversation_summary

                record_conversation_summary(summary)
            except Exception:
                log.exception("Gedaechtnis: Zusammenfassung konnte nicht gespeichert werden")
            self.history = [
                {
                    "role": "system",
                    "content": (
                        "Kurze Zusammenfassung der bisherigen Konversation:\n" + summary
                    ),
                }
            ] + recent
        else:
            self.history = recent

    @staticmethod
    def _fallback_summary(turns: List[Dict[str, str]]) -> Optional[str]:
        """Lokale Notfall-Zusammenfassung, falls das LLM nicht antwortet."""
        bullets: List[str] = []
        pending_user = ""
        for turn in turns or []:
            if not isinstance(turn, dict):
                continue
            if turn.get("internal") or turn.get("origin") == "internal":
                continue
            role = str(turn.get("role", ""))
            content = turn.get("content", "")
            if isinstance(content, list):
                content = " ".join(
                    str(part.get("text", ""))
                    for part in content if isinstance(part, dict)
                )
            text = re.sub(r"\s+", " ", str(content or "")).strip()
            if not text or role in ("system", "tool"):
                continue
            if role == "user":
                if pending_user:
                    bullets.append(f"- Nutzer: {pending_user}")
                pending_user = text[:170]
            elif role == "assistant":
                if pending_user:
                    bullets.append(
                        f"- Nutzer: {pending_user} -> Antwort: {text[:200]}"
                    )
                    pending_user = ""
                else:
                    bullets.append(f"- Antwort: {text[:200]}")
        if pending_user:
            bullets.append(f"- Nutzer: {pending_user}")
        if not bullets:
            return None
        out: List[str] = []
        used = 0
        for bullet in bullets[-5:]:
            if used + len(bullet) > 900:
                break
            out.append(bullet)
            used += len(bullet) + 1
        return "\n".join(out) or None

    def _summarize(self, turns: List[Dict[str, str]]) -> Optional[str]:
        try:
            blocks = []
            for turn in turns:
                if not isinstance(turn, dict):
                    continue
                if turn.get("internal") or turn.get("origin") == "internal":
                    continue
                role = turn.get("role", "?")
                content = str(turn.get("content", ""))
                if isinstance(content, list):
                    content = " ".join(
                        part.get("text", "")
                        for part in content
                        if isinstance(part, dict)
                    )
                blocks.append(f"{role}: {content}")
            if not blocks:
                return None
            text = "\n".join(blocks)
            if len(text) > 6000:
                text = text[-6000:]
            messages = [
                {
                    "role": "system",
                    "content": (
                        "Fasse die folgende Konversation extrem knapp in 3-5 "
                        "Stichpunkten zusammen (Deutsch). Nur wesentliche Fakten, "
                        "getroffene Entscheidungen und offene Punkte."
                    ),
                },
                {"role": "user", "content": text,
                 "origin": "internal", "internal": True,
                 "reason": "conversation_summary_request"},
            ]
            # Nebenaufgabe: leichtes Modell bevorzugen, um das Tageslimit des
            # Hauptmodells zu schonen. Quellen der Idee: sharith45/atlas-Assistant
            # (Commit 2401b63), core/config.py (Rolle memory_cortex); VORNEX-01/
            # JARVIS-VORNEX (Commit 6c0545c), core/gemini.py (FAST/SMART-Leiter);
            # Details in jarvis/ai/model_router.py.
            # Aeltere Test-/Fake-Clients kennen den task-Parameter nicht.
            try:
                summary = self.client.chat(
                    messages, max_tokens=200, task="auxiliary")
            except TypeError as exc:
                if "task" not in str(exc):
                    raise
                summary = self.client.chat(messages, max_tokens=200)
            text_summary = str(summary or "").strip()
            return text_summary or self._fallback_summary(turns)
        except Exception as exc:  # noqa: BLE001
            log.warning("Verlauf-Zusammenfassung fehlgeschlagen: %s", exc)
            return self._fallback_summary(turns)
