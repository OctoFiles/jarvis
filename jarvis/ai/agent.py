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
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QObject, Signal

from jarvis.ai.command_fallback import (
    detect_command,
    detect_file_command,
    detect_instant_safe,
    detect_memory_command,
)
from jarvis.ai.lm_studio_client import (
    LMStudioClient,
    LMStudioError,
    LMStudioRequestCancelled,
)
from jarvis.ai.system_prompt import build_system_prompt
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
from jarvis.tools import ask
from jarvis.tools.registry import ToolRegistry
from jarvis.utils.logger import log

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

# Hinweise auf Mehrfach-Aufgaben in einem Satz (Multitasking-Kette).
_CHAIN_HINT_RE = re.compile(
    r"\b(?:und\s+(?:dann|danach)|dann|danach|anschliessend|anschlie\u00dfend"
    r"|im\s+anschluss|und\s+(?:oeffne|offne|starte|schliess|schlie\u00df|beende"
    r"|spiel|lade|maximier|minimier|pausier|spul|spring))\b",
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


def _tool_result_message(
    tag: str, tool_name: str, result_text: str, vision_ok: bool = True
) -> Dict[str, Any]:
    """Baut die Tool-Result-Nachricht; VISION-Marker werden zum Bild.

    Bei einem Vision-Modell (z.B. qwen2.5-vl) enthaelt die Nachricht das
    Screenshot-Bild als Base64-Data-URL, damit das Modell es 'sehen' kann.
    Ohne Vision-Modell (z.B. text-only Free-Tier) wird der Marker durch eine
    einfache Textbeschreibung ersetzt, damit das Modell nicht haengen bleibt.
    """
    if result_text.startswith(VISION_MARKER) and not vision_ok:
        _first, _rest = result_text.split("\n", 1)
        return {
            "role": "user",
            "content": f"{tag} ({tool_name}) {_rest[:2500]} "
                       "(Screenshot angefordert, aber das aktuelle Modell kann "
                       "keine Bilder sehen - Bildbeschreibung/OCR nutzen.)",
        }
    if result_text.startswith(VISION_MARKER):
        try:
            first_line, rest = result_text.split("\n", 1)
            image_path = first_line[len(VISION_MARKER):].strip()
            with open(image_path, "rb") as fh:
                b64 = base64.b64encode(fh.read()).decode("ascii")
            text = f"{tag} ({tool_name}) Screenshot ist angehaengt. Auftrag: {rest[:1500]}"
            return {
                "role": "user",
                "content": [
                    {"type": "text", "text": text},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                    },
                ],
            }
        except Exception:
            log.exception("Vision-Nachricht konnte nicht gebaut werden")
    return {"role": "user", "content": f"{tag} ({tool_name}) {result_text[:4000]}"}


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
        self._pending_content = None  # gereihte Bild-Nachricht (Content-Liste)
        self._confirm_event = threading.Event()
        self._confirm_result = False
        self._confirm_cache: Dict[tuple, bool] = {}
        # Lern-Schleife: letzte Tool-Aktion + Anfrage, damit eine spaetere
        # Nutzer-Korrektur ("das war falsch") genau dazu gespeichert wird.
        self._last_tool_step: Optional[Tuple[str, Dict[str, Any]]] = None
        self._last_request: str = ""
        self._last_tool_at: float = 0.0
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
        # Optionaler Bestaetigungs-Provider. Wenn gesetzt und einer liefert ein
        # Ergebnis (True/False), ersetzt er den GUI-Modal-Dialog. Geben alle
        # None zurueck, faellt es auf den GUI-Dialog zurueck. Mehrere Bridges
        # (Web, Telegram) koennen sich hier eintragen.
        self.confirmation_provider = None  # callable | list[callable]
        # Rueckfragen mitten in der Aufgabe (ask_user): der Broker zeigt die
        # Frage ueber die eingetragenen Kanaele und wartet auf die Antwort.
        ask.add_provider(self._show_question)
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

    def _chat_streaming(
        self, messages, max_tokens: Optional[int] = None
    ) -> Tuple[str, str]:
        """Ruft das Modell mit Token-Streaming auf und zeigt Text live an.

        Sichtbare Antwortstuecke gehen ueber ``reply_stream`` an die UI (und
        damit an den Satelliten-Client). Tool-JSON und Denkbloecke werden vom
        _StreamGate zurueckgehalten.
        """
        if not self._use_stream():
            return self.client.chat_with_reasoning(messages, max_tokens=max_tokens)
        gate = _StreamGate(self.reply_stream.emit)
        return self.client.chat_stream(
            messages, max_tokens=max_tokens, on_delta=gate.feed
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
            self._pending_source = None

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

    def submit(self, user_text: str, source: str = "gui") -> None:
        # Offene Rueckfrage (ask_user): der Nutzer antwortet mitten in der
        # laufenden Aufgabe - die Antwort geht an den wartenden Durchlauf,
        # nicht in die Warteschlange.
        if ask.is_open() and ask.answer(user_text):
            return
        # Atomar: Busy-Flag UND Pending-Queue unter demselben Schloss -
        # sonst koennen zwei Aufrufe gleichzeitig "frei" sehen und beide
        # einen Worker-Thread starten (History-Korruption).
        with self._state_lock:
            if self._busy:
                self._pending_text = user_text
                self._pending_source = source or "gui"
                queued = True
            else:
                self._busy = True
                self._current_source = source or "gui"
                queued = False
        if queued:
            self.status_message.emit(
                "Jarvis ist noch beschaeftigt - Anfrage wird gereiht.")
            return
        thread = threading.Thread(target=self._process, args=(user_text,), daemon=True)
        thread.start()

    def submit_image(self, image_path: str, user_text: str = "", source: str = "gui") -> None:
        """Reicht ein Bild als echte Kontext-Nachricht (Text + Bild) ein, damit das
        (Vision-)Modell es 'sieht' und in Folge-Fragen darauf Bezug nehmen kann.
        """
        import base64

        with open(image_path, "rb") as fh:
            b64 = base64.b64encode(fh.read()).decode("ascii")
        content = [
            {"type": "text", "text": user_text or "Beschreibe dieses Bild."},
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
        ]
        with self._state_lock:
            if self._busy:
                self._pending_content = content
                self._pending_source = source or "gui"
                queued = True
            else:
                self._busy = True
                self._current_source = source or "gui"
                queued = False
        if queued:
            self.status_message.emit(
                "Jarvis ist noch beschaeftigt - Bild wird gereiht.")
            return
        thread = threading.Thread(
            target=self._process,
            args=(user_text or "Beschreibe dieses Bild.",),
            kwargs={"user_content": content},
            daemon=True,
        )
        thread.start()

    # ------------------------------------------------------------------
    def _use_compact_specs(self) -> bool:
        """Cloud-Modelle haben oft kleine Anfrage-Budgets (z.B. Groq-Free
        ~8K Tokens): dann kompakte Tool-Specs verwenden. Lokal (LM Studio,
        kein Key) zaehlt Token-Groesse kaum, dort bleiben die vollen Specs."""
        return bool((self.client.api_key or "").strip())

    def _tool_filter_enabled(self) -> bool:
        """Ob nur anfrage-relevante Tools in den Prompt kommen (Performance)."""
        return bool(getattr(self.settings, "tool_filter_enabled", True))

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
            tool = self.registry.get(name)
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
            tool = self.registry.get(name)
            if tool is None or not tool.terminal:
                terminal_ok = False
        return results, terminal_ok

    @staticmethod
    def _combine_tool_results(
        results: List[Tuple[str, bool, str]]
    ) -> str:
        """Fasst mehrere Werkzeug-Ergebnisse zu einer sprechbaren Antwort zusammen."""
        parts: List[str] = []
        for name, success, text in results:
            text = (text or "").strip()
            if not text:
                continue
            if success and name in ("search_files", "list_files"):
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
        if success and name in ("write_file", "append_file"):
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
                mark_tool_ok(name)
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
        """Speichert eine Nutzer-Korrektur zur letzten Tool-Aktion.

        Nur bei klaren Korrekturformulierungen, nur einmal pro Aktion und nur,
        wenn die Aktion nicht laenger als zehn Minuten her ist.
        """
        text = " ".join(user_text.split()) if isinstance(user_text, str) else ""
        if not text or len(text) > 300 or not _CORRECTION_RE.search(text):
            return
        step = self._last_tool_step
        if step is None or (time.time() - self._last_tool_at) > 600:
            return
        try:
            from jarvis.memory.learning import record_correction

            record_correction(
                request=self._last_request,
                correction=text,
                tool=step[0],
            )
        except Exception:
            log.exception("Lern-Schleife: Korrektur konnte nicht gespeichert werden")
        finally:
            self._last_tool_step = None

    def _process(self, user_text: str, user_content=None) -> None:
        self._busy = True
        self._cancel.clear()
        self._confirm_cache = {}
        # Lern-Schleife: Korrektur der letzten Runde verbuchen und die
        # Tool-Schritte dieser Runde mitschreiben.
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
            user_msg = {"role": "user", "content": content}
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
            tools_needed = (
                self.registry.needs_tools(user_text)
                if self._tool_filter_enabled() else True
            )
            # Prompt + Tool-Liste sind innerhalb einer Runde konstant. Frueher
            # wurden sie bei JEDEM Tool-Roundtrip neu gebaut (Gedaechtnis-Suche,
            # Tool-Auswahl, JSON-Dump). Einmal bauen spart pro Folgeschritt
            # einige Millisekunden - und die Runde bleibt konsistent.
            prompt_cache: Dict[bool, str] = {}
            timing = {"prompt": 0.0, "llm": 0.0, "tool": 0.0}
            # Klare Dateisuche ("suche Datei X", "liste Dateien in Y") ist
            # lokal eindeutig: direkt ausfuehren statt erst das Modell zu
            # fragen. Spart eine komplette LLM-Runde (~1-2 s).
            direct_cmd = (
                detect_file_command(user_text) or detect_instant_safe(user_text)
            )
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
                if build_task:
                    self._set_task_progress(
                        int(min(90, 5 + 85.0 * steps / max(max_steps, 1))),
                        f"Schritt {steps + 1} von bis zu {max_steps}",
                    )
                if direct_cmd is not None:
                    tool_name, arguments = direct_cmd
                    direct_cmd = None
                    ok, error_message = self.registry.validate(
                        tool_name, dict(arguments))
                    if ok:
                        # Job 4.2: Bestaetigungs-/Quellenpflicht gilt auch im
                        # Direktpfad (Stufe 3 immer, Stufe 2 remote immer).
                        src = self._source()
                        probe = self.registry.get(tool_name)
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
                        self.status_message.emit(f"Fuehre aus: {tool_name} ...")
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
                        if not success:
                            failed_steps += 1
                        tag = "[TOOL RESULT]" if success else "[TOOL ERROR]"
                        self.history.append(_tool_result_message(
                            tag, tool_name, result_text,
                            vision_ok=self._vision_ok))
                        final_answer = (
                            _file_result_answer(result_text)
                            if success else result_text
                        )
                        break
                    log.warning("Direkt-Tool '%s' ungueltig: %s",
                                tool_name, error_message)
                use_tools = tools_needed or steps > 0
                if use_tools not in prompt_cache:
                    t_prompt = time.monotonic()
                    prompt_cache[use_tools] = build_system_prompt(
                        self.registry.specs_json(
                            compact=self._use_compact_specs(),
                            query=user_text if (self._tool_filter_enabled() and use_tools) else "",
                            # Bau-Modus: nur Schreib-/Recherche-Werkzeuge -
                            # sonst greift das Modell zu open_url statt zu tippen.
                            only=BUILD_TOOLS if build_task else None,
                        ) if use_tools else "",
                        user_query=user_text,
                        tools_enabled=use_tools,
                        compact=self._use_compact_specs(),
                        build_mode=build_task,
                        # Schalter "Vor Aktionen nachfragen": aus -> der Prompt
                        # sagt ausdruecklich, dass direkt gehandelt wird.
                        auto_approve=not bool(getattr(
                            self.settings, "require_confirmation", True)),
                    )
                    timing["prompt"] += time.monotonic() - t_prompt
                messages = [
                    {"role": "system", "content": prompt_cache[use_tools]}
                ] + self.history
                self.status_message.emit("Denke nach ...")
                # Denkprozess (CoT) und finale Antwort getrennt empfangen.
                # Nur die finale Antwort darf spaeter in Chat/TTS landen.
                # Mit Streaming erscheinen die ersten Woerter sofort in der UI.
                t_llm = time.monotonic()
                raw, thought = self._chat_streaming(
                    messages,
                    # Bau-Modus: 1024 Token reichen fuer ~60 Zeilen - damit
                    # wird keine vollstaendige Seite fertig.
                    max_tokens=BUILD_MAX_TOKENS if build_task else None,
                )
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
                        self.history.append({
                            "role": "user",
                            "content": _TRUNCATION_HINT,
                        })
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
                    # Sicherheitsnetz: klare Aktions-Befehle direkt ausfuehren,
                    # wenn das Modell nur mit Text 'ablehnt'.
                    forced = detect_command(user_text)
                    if forced is not None:
                        tool_name, arguments = forced
                        ok, error_message = self.registry.validate(tool_name, dict(arguments))
                        if ok:
                            tool = self.registry.get(tool_name)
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
                                    final_answer = "Verstanden - ich habe nichts geÃ¶ffnet."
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
                            self.status_message.emit(f"Fuehre aus: {tool_name} ...")
                            success, result_text = self.registry.execute(
                                tool_name, arguments, source=src_fb,
                                confirm_approved=confirm_approved)
                            log.info("Fallback-Tool '%s' -> %s", tool_name, "OK" if success else "FEHLER")
                            self.tool_finished.emit(tool_name, success, result_text)
                            self._track_tool(tool_name, arguments, success,
                                             result_text, user_text, executed)
                            if not success:
                                failed_steps += 1
                            tag = "[TOOL RESULT]" if success else "[TOOL ERROR]"
                            self.history.append(
                                _tool_result_message(tag, tool_name, result_text,
                                                     vision_ok=self._vision_ok)
                            )
                            final_answer = result_text
                            break
                    # Sicherheitsnetz Gedaechtnis: 'Merke dir ...' / 'Mein Name ist ...'
                    mem = detect_memory_command(user_text)
                    if mem is not None:
                        tool_name, arguments = mem
                        ok, error_message = self.registry.validate(tool_name, dict(arguments))
                        if ok:
                            src_mem = self._source()
                            confirm_approved = False
                            tool = self.registry.get(tool_name)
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
                            self.status_message.emit(f"Fuehre aus: {tool_name} ...")
                            success, result_text = self.registry.execute(
                                tool_name, arguments, source=src_mem,
                                confirm_approved=confirm_approved)
                            log.info("Gedaechtnis-Tool '%s' -> %s", tool_name, "OK" if success else "FEHLER")
                            self.tool_finished.emit(tool_name, success, result_text)
                            self._track_tool(tool_name, arguments, success,
                                             result_text, user_text, executed)
                            if not success:
                                failed_steps += 1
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
                        self.history.append({
                            "role": "user", "content": self._build_nudge(),
                        })
                        steps += 1
                        self._set_task_progress(
                            int(min(90, 5 + 85.0 * steps / max(max_steps, 1))),
                            f"Schritt {steps + 1} von bis zu {max_steps}",
                        )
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
                        self.history.append({
                            "role": "user",
                            "content": self._capability_nudge(
                                display_text or raw, user_text),
                        })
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
                    t_tool = time.monotonic()
                    results, all_terminal = self._run_calls_parallel(calls)
                    timing["tool"] += time.monotonic() - t_tool
                    for parallel_call, (name, success, result_text) in zip(calls, results):
                        tag = "[TOOL RESULT]" if success else "[TOOL ERROR]"
                        self.history.append(_tool_result_message(
                            tag, name, result_text, vision_ok=self._vision_ok))
                        self._track_tool(name, parallel_call.get("arguments"),
                                         success, result_text, user_text, executed)
                        if not success:
                            failed_steps += 1
                    steps += 1
                    self._last_exec_sig = None
                    self._last_exec_result = None
                    self._last_parallel_sig = parallel_sig
                    self._last_parallel_result = self._combine_tool_results(results)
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
                log.info("Modell fordert Tool '%s' an: %s", tool_name, arguments)

                # Bau-Modus: alles ausser Schreiben/Recherchieren wird mit
                # einem klaren Hinweis abgelehnt - sonst oeffnet das Modell
                # den Browser und schreibt nie eine Datei.
                if build_task and tool_name not in BUILD_TOOLS:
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
                        self.history.append({
                            "role": "user",
                            "content": (
                                f"[TOOL ERROR] '{tool_name}' ist im Bau-Modus "
                                "nicht verfuegbar. Erlaubt sind: "
                                + ", ".join(BUILD_TOOLS)
                                + ". Schreibe die Datei jetzt mit write_file, "
                                "danach die weiteren Abschnitte mit append_file."
                            ),
                        })
                        steps += 1
                        continue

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
                        self.history.append({
                            "role": "user", "content": self._build_nudge(),
                        })
                        steps += 1
                        continue
                    log.info("Doppelte Aktion '%s' ignoriert - Schleife beendet.", tool_name)
                    final_answer = self._last_exec_result or (
                        "Das habe ich bereits erledigt.")
                    break

                ok, error_message = self.registry.validate(tool_name, dict(arguments))
                if not ok:
                    self.history.append({
                        "role": "assistant",
                        "content": json.dumps(call, ensure_ascii=False),
                    })
                    self.history.append({
                        "role": "user",
                        "content": f"[TOOL ERROR] {error_message} Korrigiere den Aufruf oder antworte ohne Tool.",
                    })
                    steps += 1
                    continue

                tool = self.registry.get(tool_name)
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
                        self.history.append({
                            "role": "assistant",
                            "content": json.dumps(call, ensure_ascii=False),
                        })
                        self.history.append({
                            "role": "user",
                            "content": "[TOOL RESULT] Der Benutzer hat diese Aktion abgelehnt. Bestaetige kurz die Ablehnung und frage, wie es weitergehen soll.",
                        })
                        steps += 1
                        continue

                self.history.append({
                    "role": "assistant",
                    "content": json.dumps(call, ensure_ascii=False),
                })
                self.tool_started.emit(tool_name, dict(arguments))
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
                if not success:
                    failed_steps += 1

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
                    if isinstance(user_text, str) and user_text.strip():
                        from jarvis.memory.store import remember_conversation
                        remember_conversation(user_text, final_answer)
                except Exception:
                    log.exception("ST-Gedaechtnis konnte nicht geschrieben werden")
                # Lern-Schleife: eine erfolgreiche mehrstufige Kette wird als
                # wiederverwendbarer Ablauf gemerkt (Hermes-Idee "skills").
                if len(executed) >= 2 and failed_steps == 0 and isinstance(
                    user_text, str
                ):
                    try:
                        from jarvis.memory.learning import record_skill

                        record_skill(user_text, executed)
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
                if pending is None and self._pending_content is not None:
                    pending = self._pending_content
                if pending is None:
                    self._busy = False
                else:
                    self._pending_text = None
                    self._pending_content = None
                    self._pending_source = None
            self.thinking_changed.emit(False)
            self.status_message.emit("Bereit")
            if pending is not None:
                log.info("Verarbeite gereihte Anfrage")
                try:
                    if isinstance(pending, list):
                        with self._state_lock:
                            self._current_source = pending_source or "web"
                        threading.Thread(
                            target=self._process,
                            args=("Bild",),
                            kwargs={"user_content": pending},
                            daemon=True,
                        ).start()
                    else:
                        with self._state_lock:
                            self._current_source = pending_source or "gui"
                        threading.Thread(
                            target=self._process,
                            args=(pending,),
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
        tool = self.registry.get(tool_name)
        tag = getattr(tool, "confirm_tag", None) if tool is not None else None
        src = (source or "gui").strip().lower()
        if tag and src not in ("web", "telegram", "satellite"):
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

    def _summarize(self, turns: List[Dict[str, str]]) -> Optional[str]:
        try:
            blocks = []
            for turn in turns:
                role = turn.get("role", "?")
                content = str(turn.get("content", ""))
                if isinstance(content, list):
                    content = " ".join(
                        part.get("text", "")
                        for part in content
                        if isinstance(part, dict)
                    )
                blocks.append(f"{role}: {content}")
            text = "\n".join(blocks)
            if len(text) > 6000:
                text = text[-6000:]
            summary = self.client.chat(
                [
                    {
                        "role": "system",
                        "content": (
                            "Fasse die folgende Konversation extrem knapp in 3-5 "
                            "Stichpunkten zusammen (Deutsch). Nur wesentliche Fakten, "
                            "getroffene Entscheidungen und offene Punkte."
                        ),
                    },
                    {"role": "user", "content": text},
                ],
                max_tokens=200,
            )
            return summary.strip() or None
        except Exception as exc:  # noqa: BLE001
            log.warning("Verlauf-Zusammenfassung fehlgeschlagen: %s", exc)
            return None
