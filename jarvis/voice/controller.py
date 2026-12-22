"""VoiceController: nimmt Sprache auf, transkribiert und leitet Text weiter.

Laeuft als QThread, damit Aufnahme und Whisper-Transkription die GUI
niemals blockieren. Unterstuetzt Dauerbetrieb (Sprachsteuerung) und
Einzel-Aufnahme (Mikrofon-Button).
"""
from __future__ import annotations

import re
import statistics
import threading
import time
from collections import deque
from difflib import SequenceMatcher

import numpy as np
from PySide6.QtCore import QThread, Signal

from jarvis.utils.logger import log
from jarvis.voice.recorder import (
    AudioRecorder, MicUnavailableError, SAMPLE_RATE, _condition_audio,
)
from jarvis.voice import mic_select
from jarvis.voice.stt import Transcriber, TranscriberError
from jarvis.voice.hallucination import clean_transcript

FOLLOWUP_WINDOW_SECONDS = 6.0   # Mikrofon bleibt nach jeder Antwort so lange offen
# Wie oft nach einer Antwort ohne Wake-Word nachgefasst werden darf. Ohne
# diese Grenze lief die Nachfrage-Schleife endlos: Musik/Fernsehton im Raum
# wurde in jeder Runde als neue Frage transkribiert, Jarvis antwortete
# durchgehend und kam nie in den Hotword-Standby zurueck.
MAX_FOLLOWUPS = 2
# Obergrenze fuer die gesamte Nachfrage-Kette (Antwort + 6-s-Fenster je Runde).
FOLLOWUP_CHAIN_SECONDS = 45.0
# Absolute Notbremse fuer EINE Aeusserung. 45 s waren zu lang, 25 s noch
# zu lang: bei Dauer-Hintergrund (Discord, Musik, lautes Mikrofon) blieb das
# Mikrofon offen und Jarvis wirkte, als hoerte er nie auf zu zuhoeren.
# 15 s reichen fuer einen langen gesprochenen Satz.
MAX_UTTERANCE_SECONDS = 15.0
ANSWER_DONE_TIMEOUT_SECONDS = 180.0  # Sicherheitsnetz, falls die GUI nicht meldet
BARGE_IN_FRAMES = 6             # ~0.3 s kontinuierliche Sprache = Unterbrechung
# Ende der Aeusserung (VAD-Nachlauf). 1,2 s waren zu knapp: wer mitten im
# Satz kurz Luft holt oder ueberlegt ("ich moechte ... aeh ... die Datei"),
# wurde abgeschnitten und der halbe Satz ging als Befehl raus. Der Wert ist
# in den Einstellungen aenderbar (silence_after_speech).
SILENCE_AFTER_SPEECH = 2.6
SILENCE_AFTER_INTERRUPT = 1.6   # Nachlauf nach Barge-In bis zur Transkription
MIN_SILENCE_AFTER_SPEECH = 0.8
MAX_SILENCE_AFTER_SPEECH = 6.0
CALIBRATION_BLOCKS = 15  # ~0.75 s
# Whisper darf eine Unterbrechung nur bestaetigen, wenn im Mitschnitt
# ueberhaupt Sprache steckt. Auf reiner Stille/Rauschen erfindet das Modell
# sonst "Stop." und schaltet Jarvis' Antwort grundlos ab.
BARGE_IN_WHISPER_MIN_RMS = 0.012
BARGE_IN_WHISPER_ECHO_FACTOR = 1.10
# Wie oft waehrend der Ausgabe geprueft wird, ob der Benutzer spricht.
BARGE_IN_WHISPER_INTERVAL = 0.7
# Einzelne Woerter, die schon allein als Abbruch gelten ("Stopp!").
SINGLE_STOP_WORDS = frozenset({
    "stopp", "stop", "halt", "ruhe", "schweig", "abbrechen", "abbruch",
    "stille", "genug", "aufhoeren", "aufhoren", "aus",
})
# Freie Zwischenrede (weder Stop-Befehl noch Wake-Wort) bricht keine Antwort
# mehr ab: Hintergrundton (YouTube, Musik, TV) wuerde sonst staendig laufende
# Antworten killen. Unterbrechen darf nur ein klarer Stop-Befehl, das
# Wake-Word oder eine klar an Jarvis gerichtete Aeusserung (siehe
# is_directed_barge_in); der Echo-/Textabgleich schuetzt zusaetzlich vor TTS.
BARGE_IN_SPEECH_MIN_RMS = 0.012

# Gespraechsmodus am PC - gleiches Hoerverhalten wie der Handy-Anruf
# (VoiceCallSession): offenes Mikrofon, 0,9 s Stille beendet die Aussage,
# jede klare Zwischenrede unterbricht sofort, kein 6-s-/Nachfrage-Limit.
CALL_SILENCE_S = 0.9
CALL_MIN_UTTERANCE_S = 0.30
CALL_PRE_ROLL_FRAMES = 8          # ~0,64 s Vorlauf (80-ms-Frames)
CALL_BARGE_IN_FRAMES = 4          # ~0,32 s Sprache = Unterbrechung
CALL_MAX_UTTERANCE_S = 15.0
CALL_VALIDATE_INTERVAL = 0.55
CALL_SPEECH_FLOOR = 0.015         # absolut: ganz leise Geraeusche ignorieren
CALL_FIRST_WAIT_S = 8.0           # nach "Hey Jarvis" auf den Befehl warten
CALL_FOLLOWUP_WAIT_S = 5.0        # nach der Antwort auf Nachsatz warten
CALL_BARGE_WORDS = frozenset({
    "stopp", "stop", "halt", "ruhe", "schweig", "abbrechen", "abbruch",
    "stille", "genug", "aufhoeren", "aufhoren", "aus",
    "nein", "warte", "falsch", "doch", "nicht", "quatsch", "moment",
    "anhalten",
})

WAKE_VARIANTS = (
    "hey jarvis", "jarvis", "jarwis", "jarbis", "jarves", "jarvise",
    "jar vis", "dschawis", "jasper", "javis", "tscharwis", "dschawiss",
    # Whisper schreibt das Wort oft so (Log: "Hey Javas.", Score 0.96 wurde
    # danach verworfen) - ohne diese Formen reisst jedes zweite Wake-Word ab.
    "javas", "jarwas", "jervis", "jarvus", "jarbas",
    # "Hey, Job.": Whisper hoert den Kurznamen oft als englisches Wort.
    # Ohne diese Varianten wurde der Treffer als Befehl ans Modell geschickt.
    "hey job", "hey jobs", "hey jop", "hey job's",
)
MIN_COMMAND_WORDS_AFTER_WAKE = 2

# Zweitpruefung nach einem Hotword-Treffer. openWakeWord schlaegt bei Musik,
# Geraueschen und aehnlich klingenden Woertern gelegentlich mit hohem Score
# (0.8) an, obwohl niemand "Jarvis" sagt - Jarvis sagte dann grundlos "Ja?".
# Deshalb wird der Mitschnitt des Treffers einmal schnell transkribiert:
# steht dort kein "Jarvis", wird der Treffer verworfen (kein Sound, kein
# Zuhoeren, zurueck in den Standby).
# Deaktiviert: Die Zweitpruefung lief mit dem grossen Whisper-Modell (~4 s)
# und blockierte vor der Aufnahme den ersten Befehl. Der Wake-Gate-Treffer
# gilt sofort; Fehltreffer werden ueber VAD/Zeitfenster abgefangen.
WAKE_VERIFY_ENABLED = False
WAKE_VERIFY_MIN_RATIO = 0.70


def _mentions_wake(text: str, wake_word: str = "jarvis") -> bool:
    """Steht das Wake-Word (auch verhoert) im Text?"""
    if contains_wake_word(text, wake_word):
        return True
    target = normalize_for_wake(wake_word) or "jarvis"
    # Nur Woerter mit demselben Anfang zulassen ("jav..."): sonst rutschen
    # beliebige kurze Woerter aus dem Raum durch die Aehnlichkeitspruefung.
    prefix = target[:3]
    for token in normalize_for_wake(text).split():
        if len(token) < 4 or not token.startswith(prefix):
            continue
        if SequenceMatcher(None, token, target).ratio() >= WAKE_VERIFY_MIN_RATIO:
            return True
    return False


def _rms(audio) -> float:
    """Effektivwert eines Audiosignals (0.0 bei leerem Array)."""
    if audio is None or len(audio) == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.asarray(audio, dtype="float32") ** 2)) + 1e-9)


def _speech_peak(audio, frame: int = 1280, percentile: float = 90.0) -> float:
    """Lautstaerke der lautesten Sprachanteile (90. Perzentil der Frames).

    Ein einfaches RMS ueber den ganzen Mitschnitt wird von langen Pausen
    heruntergezogen: 1 s Sprache + 3 s Stille ergibt nur ein Viertel des
    Pegels. Fuer die Frage "war da ueberhaupt Sprache?" ist der Frame-Pegel
    aussagekraeftiger.
    """
    if audio is None or len(audio) < frame:
        return _rms(audio)
    data = np.asarray(audio, dtype="float32")
    count = data.size // frame
    blocks = data[:count * frame].reshape(count, frame)
    levels = np.sqrt(np.mean(blocks ** 2, axis=1))
    return float(np.percentile(levels, percentile))


def _is_quiet_stop(text: str, audio) -> bool:
    """Ein leises, einzeln erfundenes "Stop" darf keine Antwort abbrechen.

    Whisper hoert bei Rauschen und Nachhall gelegentlich ein isoliertes
    "Stop". Nur klar gesprochene Abbrueche (Pegel ueber dem Barge-In-Minimum)
    duerfen die laufende Antwort beenden.
    """
    try:
        if not looks_like_stop_command(text):
            return False
    except Exception:
        return False
    peak = _speech_peak(audio)
    if peak >= BARGE_IN_SPEECH_MIN_RMS:
        return False
    log.info("Leiser Stop ignoriert (peak %.3f): %r", peak,
             (text or "").strip()[:60])
    return True


def normalize_for_wake(text: str) -> str:
    text = (text or "").lower().strip()
    replacements = {"ä": "a", "ö": "o", "ü": "u", "ß": "ss"}
    for source, target in replacements.items():
        text = text.replace(source, target)
    cleaned = []
    for char in text:
        if char.isalnum() or char.isspace():
            cleaned.append(char)
        else:
            cleaned.append(" ")
    return " ".join("".join(cleaned).split())


# Fuellwoerter, die beim Echo-Vergleich nichts aussagen: "das ist doch ..."
# wuerde sonst jede beliebige Unterhaltung als Echo der Antwort werten.
_STOPWORDS = {
    "der", "die", "das", "den", "dem", "des", "ein", "eine", "einen",
    "einem", "einer", "und", "oder", "aber", "ist", "sind", "war", "waren",
    "bin", "bist", "ich", "du", "er", "sie", "es", "wir", "ihr", "mich",
    "dich", "sich", "mir", "dir", "zu", "zum", "zur", "in", "im", "an",
    "am", "auf", "mit", "von", "vom", "fuer", "bei", "aus", "als", "auch",
    "nicht", "kein", "keine", "noch", "so", "wie", "was", "wer", "wo",
    "dann", "mal", "bitte", "ja", "nein", "ok", "okay", "halt", "eben",
    "schon", "nur", "mehr", "sehr", "hier", "da", "dort", "jetzt", "sir",
}


def _content_words(text: str) -> set[str]:
    """Inhaltswoerter eines Satzes (ohne Fuellwoerter).

    Sind nur Fuellwoerter vorhanden, werden alle Woerter zurueckgegeben -
    sonst waere der Vergleich mit einem kurzen "Ja, bitte" immer 0.
    """
    words = set(normalize_for_wake(text).split())
    content = words - _STOPWORDS
    return content or words


def normalize_keep_length(text: str) -> str:
    """Normalisiert 1:1 (gleiche Zeichenlaenge), fuer Positionsmapping."""
    lowered = (text or "").lower()
    out = []
    for char in lowered:
        if char == "ä":
            out.append("a")
        elif char == "ö":
            out.append("o")
        elif char == "ü":
            out.append("u")
        elif char.isalnum():
            out.append(char)
        else:
            out.append(" ")
    return "".join(out)


def find_wake_span(text: str, wake_word: str = "jarvis"):
    """Gibt (start, ende) des Wake Words im Originaltext zurueck oder None."""
    haystack = normalize_keep_length(text)
    candidates = []
    custom = normalize_keep_length(wake_word)
    if custom:
        candidates.append(custom)
    candidates.extend(WAKE_VARIANTS)
    for variant in candidates:
        if not variant:
            continue
        position = haystack.find(variant)
        if position >= 0:
            return (position, position + len(variant))
        # Satzzeichen werden zu Leerzeichen: "Hey, Job." ergibt zwei
        # Leerzeichen zwischen den Woertern. Flexibler Abstand findet die
        # Variante trotzdem, ohne die Laengen-Zuordnung zu zerstoeren.
        pattern = r"\s+".join(re.escape(part) for part in variant.split())
        match = re.search(pattern, haystack)
        if match:
            return (match.start(), match.end())
    return None


def contains_wake_word(text: str, wake_word: str = "jarvis") -> bool:
    haystack = normalize_for_wake(text)
    variants = list(WAKE_VARIANTS)
    custom = normalize_for_wake(wake_word)
    if custom and custom not in variants:
        variants.insert(0, custom)
    return any(variant in haystack for variant in variants)


def strip_wake_word(text: str, wake_word: str = "jarvis") -> str:
    """Entfernt das Wake Word und erhaelt Original-Schreibweise/Umlaute."""
    span = find_wake_span(text, wake_word)
    if span is None:
        return normalize_for_wake(text)
    remainder = (text or "")[span[1]:].lstrip(" \t,.!?;:-")
    return remainder.strip()


_WAKE_ALT = "|".join(re.escape(v) for v in WAKE_VARIANTS if v)
_STOP_CMD_RE = re.compile(
    "^(?:(?:hey\\s+)?(?:" + _WAKE_ALT + ")[,\\s]*)?"
    # "hoer/hor auf": normalize_for_wake ersetzt ö -> o, deshalb braucht
    # "hör auf" die Variante "hor auf" - sonst wird der Befehl nicht erkannt.
    "(?:stop|stopp|halt|abbrechen|abbruch|schweig\\w*|ruhe|"
    "hoer auf|hor auf|sei still|shut up)\\b",
    re.IGNORECASE,
)


def looks_like_stop_command(text: str) -> bool:
    """True, wenn der (Echo-/Barge-In-)Text wie ein Stop-Befehl beginnt."""
    norm = normalize_for_wake(text or "")
    if not _STOP_CMD_RE.match(norm):
        return False
    # Schutz gegen Jarvis' eigenes Echo: kurze Aeusserungen only.
    return len(norm.split()) <= 6


def barge_in_whisper_ok(level: float, echo_max: float) -> bool:
    """Darf ein erkannter Stop-Befehl als echt gelten?

    Nur wenn der Mitschnitt mehr Pegel enthaelt als Jarvis' eigenes Echo bzw.
    eine Mindest-Lautstaerke. Ohne diese Sperre transkribiert Whisper reines
    Rauschen als "Stop." und schaltet die Antwort grundlos ab. Fuer freie
    Zwischenrede entscheidet stattdessen der Textabgleich (speech_overlap).
    """
    return float(level) >= max(BARGE_IN_WHISPER_MIN_RMS,
                               float(echo_max) * BARGE_IN_WHISPER_ECHO_FACTOR)


def looks_like_spoken_stop(text: str, allow_single: bool = False) -> bool:
    """Stop-Befehl mit mindestens zwei Woertern.

    Ein einzelnes Wort ist bei Whisper auf kurzen Ausschnitten fast immer
    eine Halluzination ("Stop.", "Verst\u00f6pft.") - ein echter Befehl ist
    "Jarvis, stopp" oder lauter und kommt ueber den Pegel-Trigger.
    Deshalb gilt ein Einzelwort nur, wenn der Aufrufer es ausdruecklich
    erlaubt (allow_single) - also wenn der Pegel klar ueber dem eigenen Echo
    liegt und damit eine echte Stimme ist.
    """
    words = normalize_for_wake(text or "").split()
    if len(words) >= 2 and looks_like_stop_command(text):
        return True
    return bool(allow_single and len(words) == 1
                and words[0] in SINGLE_STOP_WORDS)


def speech_overlap(heard: str, spoken: str) -> float:
    """Anteil der gehoerten Woerter, die auch im TTS-Text stecken (0..1).

    Wird benutzt, um Jarvis' eigenes Echo von einer echten Unterbrechung zu
    unterscheiden: Was er selbst gerade vorliest, darf kein Barge-In ausloesen.
    Fuellwoerter ("das", "ist", "ich" ...) zaehlen nicht, sonst haetten zwei
    voellig verschiedene Saetze schon eine hohe Trefferquote.
    """
    heard_words = _content_words(heard)
    spoken_words = _content_words(spoken)
    if not heard_words or not spoken_words:
        return 0.0
    return len(heard_words & spoken_words) / len(heard_words)


def is_directed_barge_in(text: str, wake_word: str = "jarvis") -> bool:
    """Ist eine Zwischenrede klar an Jarvis gerichtet (Stop-Befehl/Wake)?

    Freie Sprache ohne Anrede oder Stop-Befehl darf keine Antwort abbrechen:
    Sonst reisst Hintergrundton (YouTube, Musik, TV, Podcast) staendig
    laufende Antworten ab. Genau das passierte am 2026-12-19 um 13:47, als
    ein YouTube-Satz ("Let the sky fall.") den Minecraft-Befehl abbrach.
    """
    text = (text or "").strip()
    if not text:
        return False
    if looks_like_stop_command(text):
        return True
    return _mentions_wake(text, wake_word)


class VoiceController(QThread):
    state_changed = Signal(str)          # "listening" | "transcribing" | "standby" | "off"
    transcript_ready = Signal(str)
    info_message = Signal(str)
    error_occurred = Signal(str)
    listening_stopped = Signal()
    wake_detected = Signal()
    level_updated = Signal(float)        # Mikrofon-Pegel (RMS) waehrend des Zuhörens
    interrupt_triggered = Signal()       # Barge-In: Benutzer unterbricht die Ausgabe

    def __init__(self, settings, transcriber: Transcriber, parent=None) -> None:
        super().__init__(parent)
        self._settings = settings
        self._transcriber = transcriber
        self._enabled = False
        self._armed = False
        # "Jetzt zuhören" aus Tray/Mikrofonknopf: Force-Trigger fuer das
        # Wake-Gate. Der Dauerbetrieb bleibt dabei unangetastet.
        self._manual_listen = threading.Event()
        # True nur fuer einen manuellen Einzelauftrag ohne Dauerbetrieb.
        self._manual_once = False
        # Der Nutzer will den Dauerbetrieb (nicht nur eine Einzelaufnahme).
        self._continuous_wanted = False
        # Grund des letzten Gate-Aufnahmeendes (Ruhe/Sprachspitze/Limit ...).
        self.last_capture_end_reason = ""
        # True, waehrend Jarvis selbst spricht (TTS) - verhindert, dass er
        # seine eigene Antwort aufnimmt und sich damit selbst abschaltet.
        self.suppress_input = False
        # True nur waehrend einer AKTIVEN AUDIOAUSGABE (TTS/Ack-Sound):
        # in dieser Phase laeuft das Barge-In-VAD (Unterbrechung).
        self.output_playing = False
        # Live-Pegel 0..1 fuer die Oberflaeche (Kern-Pulsieren).
        self._level = 0.0
        # Setzt die GUI, sobald eine Antwort inkl. Vorlesen abgeschlossen ist;
        # danach oeffnet sich das 6-Sekunden-Follow-up-Fenster.
        self.answer_done_event = threading.Event()
        # Text, den Jarvis gerade vorliest. Damit kann das Barge-In echtes
        # Dazwischenreden von der eigenen TTS-Wiedergabe unterscheiden.
        self._spoken_text = ""
        # Zuletzt gestellte Frage: waehrend Jarvis noch DENKT (also nichts
        # spricht), darf deren Nachhall kein zweites Barge-In ausloesen.
        self._last_question_text = ""
        # Text, der beim Unterbrechen gerade gesprochen wurde - damit der
        # Nachlauf nicht nur als Echo durchgeht.
        self._interrupt_spoken_text = ""
        # Rauschpegel fuer den Gespraechsmodus (wird laufend angepasst).
        self._call_noise = 0.04

    # ------------------------------------------------------------------
    def is_listening(self) -> bool:
        return self.isRunning() and self._enabled

    def start_continuous(self) -> None:
        """Dauerbetrieb. Laeuft schon ein Gate-Thread, nur den Wunsch merken."""
        if self.isRunning():
            # Eine laufende Einzelaufnahme laeuft zu Ende, statt mitten im
            # Satz zu sterben; danach bleibt der Thread im Dauerbetrieb.
            self._continuous_wanted = True
            self._manual_once = False
            self._enabled = True
            return
        self._manual_listen.clear()
        self._enabled = True
        self._continuous_wanted = True
        self._manual_once = False
        self._armed = False
        self.start()

    def request_once(self) -> None:
        """'Jetzt zuhoeren': genau eine Aufnahme ohne neues Wake-Word."""
        if self.isRunning():
            if not self._enabled:
                # Thread laeuft gerade aus: keinen Force-Trigger fuer den
                # naechsten Start hinterlassen.
                return
            if self._manual_once and not self._continuous_wanted:
                # Zweiter Klick bricht die laufende Einzelaufnahme ab.
                self.stop_listening()
                return
            self._manual_listen.set()
            # Spricht Jarvis gerade, soll "Jetzt zuhoeren" die Ausgabe
            # beenden und direkt in die naechste Aufnahme gehen.
            self.answer_done_event.set()
            if self.output_playing and self._spoken_text:
                self.interrupt_triggered.emit()
            return
        self._manual_listen.clear()
        self._enabled = True
        self._continuous_wanted = False
        self._manual_once = True
        self._armed = False
        self._manual_listen.set()
        self.start()

    def is_continuous(self) -> bool:
        return self.isRunning() and self._enabled and self._continuous_wanted

    def stop_listening(self) -> None:
        self._enabled = False
        self._continuous_wanted = False
        self._manual_once = False
        self._manual_listen.clear()

    def set_spoken_text(self, text: str) -> None:
        """Merkt sich, was Jarvis gerade vorliest (fuer die Echo-Erkennung).

        Der Text wird gesammelt, weil das Streaming mehrere Saetze einreiht,
        waehrend der erste noch gesprochen wird. So passt der Vergleich auch
        dann, wenn die Ausgabe etwas hinterherlaeuft.
        """
        text = (text or "").strip()
        if not text:
            return
        combined = f"{self._spoken_text} {text}".strip()
        self._spoken_text = combined[-800:]

    def clear_spoken_text(self) -> None:
        self._spoken_text = ""

    # ------------------------------------------------------------------
    def run(self) -> None:
        wake_enabled = bool(getattr(self._settings, "wake_word_enabled", True))
        gate = None
        if wake_enabled or self._manual_once:
            device = int(getattr(self._settings, "mic_device_index", -1))
            try:
                from jarvis.voice.wake_gate import WakeWordGate
                gate = WakeWordGate(
                    device=None if device < 0 else device,
                    threshold=float(getattr(self._settings, "wake_threshold", 0.5)),
                    allow_downloads=bool(getattr(self._settings, "allow_downloads", False)),
                    device_name=str(getattr(self._settings, "mic_device_name", "") or ""),
                )
            except Exception as exc:
                log.warning("Hotword-Gate nicht verfuegbar (%s) - "
                            "Fallback auf Whisper-Gate.", exc)
                self.info_message.emit(
                    f"\u26a0 Hotword-Standby nicht verf\u00fclgbar ({exc}) - "
                    "F\u00e4llt auf Whisper-Erkennung zur\u00fcck."
                )

        if gate is not None:
            self._run_gated(gate)
        else:
            self._run_classic()

    def _run_gated(self, gate) -> None:
        """Standby mit Hotword-Gate: STT/LLM laufen nur nach Detektion."""
        log.info("Sprachsteuerung im Hotword-Standby (openWakeWord)")
        # Lokales Whisper im Hintergrund vorladen, damit der erste Befehl
        # nicht ~10 s auf den Modell-Load warten muss. Das Gate lauscht
        # waehrenddessen schon; der Wake-Treffer wird nicht blockiert.
        threading.Thread(target=self._warm_verify_model, daemon=True,
                         name="jarvis-stt-warmup").start()
        # Das Gate fuer die Weboberflaeche sichtbar machen (Live-Pegel).
        self._gate = gate
        # Ein einzelner Fehler (Mikrofon kurz belegt, Stream abgerissen) soll
        # den Dauerbetrieb nicht sofort beenden - erst nach 3 Fehlversuchen.
        gate_failures = 0
        try:
            while self._enabled:
                # STANDBY: exklusiv aufs Wake Word lauschen (Low-CPU,
                # kein Whisper/STT, kein LLM).
                # Pegel zuruecksetzen: sonst liefert die Oberflaeche den
                # letzten Aufnahmewert weiter und der Kern pulsiert, obwohl
                # Jarvis nur noch auf das Wake-Word wartet.
                self._level = 0.0
                # Pegel an die Oberflaeche zuruecksetzen, damit der Kern im
                # Standby ganz ruhig bleibt (statt den letzten Aufnahmewert
                # weiterzupulsieren).
                self.level_updated.emit(0.0)
                self.state_changed.emit("standby")
                try:
                    gate.start()
                    gate_failures = 0
                    self._active_mic = gate.active_device
                    label = gate.device_label or f"Index {gate.active_device}"
                    self._mic_label = label
                    self._mic_signal_ok = bool(gate.signal_ok)
                    if gate.signal_ok:
                        log.info("Mikrofon aktiv: %s", label)
                        self.info_message.emit(f"Mikrofon: {label}")
                    else:
                        self.info_message.emit(
                            "Kein Mikrofon-Signal - bitte Mikrofon anschliessen "
                            "oder am Headset entsperren")
                    triggered = gate.wait_for_trigger(
                        lambda: self._enabled, self._manual_listen)
                    if not triggered or not self._enabled:
                        break
                except Exception as exc:
                    log.exception("Hotword-Standby fehlgeschlagen")
                    gate_failures += 1
                    if not self._enabled:
                        break
                    if gate_failures >= 3:
                        self.error_occurred.emit(
                            f"Hotword-Standby fehlgeschlagen: {exc}"
                        )
                        break
                    log.warning(
                        "Hotword-Standby: neuer Versuch %d/3 in 2 s",
                        gate_failures)
                    time.sleep(2.0)
                    continue

                # Gate-Stream BLEIBT offen, damit Barge-In (waehrend der
                # Antwort) die Mikrofon-Frames mitnutzen kann.
                manual = bool(getattr(gate, "last_trigger_manual", False))
                # Zweitpruefung NICHT mehr blockierend vor der Aufnahme:
                # Whisper brauchte dafuer 4-5 s (erster Kaltstart), in dieser
                # Zeit war der erste Befehl schon gesprochen und ging verloren.
                # Sie laeuft jetzt parallel zur Aufnahme und verwirft nur noch
                # eindeutige Fehltreffer, bevor ein Befehl an den Agenten geht.
                wake_verify = None
                if not manual and WAKE_VERIFY_ENABLED:
                    wake_audio = None
                    try:
                        wake_audio = gate.last_wake_audio()
                        if wake_audio is not None:
                            wake_audio = np.array(wake_audio, copy=True)
                    except Exception:
                        wake_audio = None
                    verify_event = threading.Event()
                    verify_result = {"ok": True}

                    def _verify() -> None:
                        try:
                            verify_result["ok"] = bool(
                                self._wake_word_confirmed(gate, audio=wake_audio))
                        except Exception:
                            verify_result["ok"] = True
                        finally:
                            verify_event.set()

                    threading.Thread(target=_verify, daemon=True,
                                     name="jarvis-wake-verify").start()
                    wake_verify = (verify_event, verify_result)
                self.wake_detected.emit()
                # Sofort sichtbar "hoert zu": die Oberflaeche soll schon mit
                # dem Wake-Word umschalten, nicht erst wenn die Aufnahme nach
                # dem Bestaetigungs-Sound wirklich laeuft.
                self.state_changed.emit("listening")
                # Bestaetigungs-Sound abwarten, aber die bereits gepufferten
                # Frames (Befehl direkt nach "Hey Jarvis") NICHT verwerfen.
                time.sleep(0.25)
                self._wait_while_suppressed()

                self._run_call_session(
                    gate, manual_once=(self._manual_once and not self._continuous_wanted),
                    wake_verify=wake_verify)
                if self._manual_once and not self._continuous_wanted:
                    # "Jetzt zuhoeren" ist beantwortet: zurueck in den Standby,
                    # auch wenn der Dauerbetrieb nie eingeschaltet war.
                    break
                # Zurueck in den Hotword-Standby (z.B. nach "auflegen").

        except MicUnavailableError as exc:
            if self._enabled:
                self.error_occurred.emit(str(exc))
        except TranscriberError as exc:
            if self._enabled:
                self.error_occurred.emit(str(exc))
        except Exception as exc:
            log.exception("Unerwarteter Fehler in der Sprachsteuerung")
            if self._enabled:
                self.error_occurred.emit(f"Sprachsteuerung fehlgeschlagen: {exc}")
        finally:
            gate.stop()
            self._enabled = False
            self.state_changed.emit("off")
            self.listening_stopped.emit()
            log.info("Sprachsteuerung beendet")

    def _warm_verify_model(self) -> None:
        """Laedt die Spracherkennung im Hintergrund fuer die Wake-Pruefung."""
        try:
            # is_loaded ist je nach Transcriber ein Attribut ODER eine Methode.
            loaded = getattr(self._transcriber, "is_loaded", False)
            if callable(loaded):
                loaded = loaded()
            if loaded:
                return
            log.info("Lade Spracherkennung im Hintergrund (Wake-Word-Pruefung) ...")
            self._transcriber.ensure_loaded()
            log.info("Wake-Word-Pruefung bereit")
        except Exception as exc:  # noqa: BLE001
            log.warning("Wake-Word-Pruefung: Modell nicht vorladbar (%s)", exc)

    def _wake_word_confirmed(self, gate, audio=None) -> bool:
        """Zweitpruefung: wurde beim Treffer wirklich 'Jarvis' gesagt?

        openWakeWord allein ist zu empfindlich: Musik, Tuerknallen oder ein
        aehnlich klingendes Wort reichen fuer Score 0.8, danach hoerte Jarvis
        sechs Sekunden umsonst zu und sagte vorher grundlos "Ja?". Hier wird
        der Audiomitschnitt des Treffers (letzte ~3 s) einmal schnell mit
        Whisper geprueft. Faellt die Pruefung technisch aus (kein Modell,
        Fehler), bleibt der Treffer gueltig - lieber einmal zu viel zuhoeren
        als das Wake-Word unbrauchbar machen.
        """
        if not WAKE_VERIFY_ENABLED:
            return True
        # Ohne geladenes Whisper-Modell dauert die Pruefung ~25 s (das Modell
        # wird erst geladen). In dieser Zeit spricht der Nutzer laengst
        # weiter, die Aufnahme startet danach ins Leere - genau der gemeldete
        # Riesen-Delay. Solange das Modell nicht bereit ist, gilt der Treffer
        # des Wake-Modells (Schwelle + Verhoerer-Liste oben).
        try:
            loaded = getattr(self._transcriber, "is_loaded", False)
            if callable(loaded):
                loaded = loaded()
        except Exception:
            loaded = False
        if not loaded:
            log.info("Wake-Word ohne Zweitpruefung (Spracherkennung noch nicht geladen)")
            return True
        if audio is None:
            try:
                audio = gate.last_wake_audio()
            except Exception:
                audio = None
        if audio is None or np.size(audio) < SAMPLE_RATE // 2:
            return True
        data = np.asarray(audio)
        if np.issubdtype(data.dtype, np.integer):
            data = data.astype("float32") / 32768.0
        else:
            data = data.astype("float32")
        # Nur die letzten ~1,8 s pruefen. Das genuegt fuer "Jarvis" und haelt
        # die Verifikation kurz - sie laeuft VOR der Aufnahme und verzoegert
        # damit jedes "Hey Jarvis".
        limit = int(SAMPLE_RATE * 1.8)
        if data.size > limit:
            data = data[-limit:]
        wake_word = getattr(self._settings, "wake_word", "jarvis") or "jarvis"
        language = getattr(self._settings, "stt_language", "de")
        try:
            text = self._transcriber.transcribe(
                data, language=language, quick=True) or ""
        except TranscriberError as exc:
            log.debug("Wake-Pruefung nicht moeglich (%s) - Treffer gilt", exc)
            return True
        except Exception:
            log.exception("Wake-Pruefung fehlgeschlagen - Treffer gilt")
            return True
        if _mentions_wake(text, wake_word):
            return True
        log.info("Wake-Word verworfen - kein 'Jarvis' im Mitschnitt (%r, peak %.3f)",
                 text.strip()[:80] or "-", _speech_peak(data))
        return False

    def _pause_tolerance(self) -> float:
        """Ruhezeit bis zum Ende der Aeusserung (aus den Einstellungen)."""
        raw = getattr(self._settings, "silence_after_speech", SILENCE_AFTER_SPEECH)
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return SILENCE_AFTER_SPEECH
        if value <= 0:
            return SILENCE_AFTER_SPEECH
        return min(MAX_SILENCE_AFTER_SPEECH, max(MIN_SILENCE_AFTER_SPEECH, value))

    def _wait_while_suppressed(self) -> None:
        while self._enabled and self.suppress_input:
            time.sleep(0.1)

    def _wait_for_answer_done(self, gate=None) -> bool:
        """Wartet auf das Antwort-Ende (inkl. vollstaendiger Audioausgabe).

        Waehrend der GESAMTEN Antwort-Phase (LLM denkt ODER Jarvis spricht)
        laeuft ein Barge-In-Monitoring ueber den vorhandenen Gate-Audiostream:
        Spricht der Benutzer dazwischen (Wake-Wort 'Hey Jarvis' ODER ein
        deutlicher Pegel-Burst ueber das Echo-Grundrauschen hinaus), wird die
        GUI angewiesen, TTS sofort zu stoppen. Rueckgabe True bei Unterbrechung.
        """
        interrupted = False
        loud_frames = 0
        pre_frames = deque(maxlen=40)   # ~3.2 s Vorgeschichte fuer Barge-In-Text
        score_peaks = deque(maxlen=16)  # ~1.3 s Score-Fenster
        noise_frames = deque(maxlen=120)  # ~2.4 s Raum-Grundrauschen
        last_whisper_check = time.monotonic()
        echo_max = 0.0           # laufendes Maximum = Wiedergabe-Lautstaerke
        noise_floor = 0.001      # wird aus den Frames gelernt
        base = 0.0025            # Sprach-Schwelle ueber dem Raum
        started = time.monotonic()
        wake_word = getattr(self._settings, "wake_word", "jarvis") or "jarvis"
        last_ignored_snippet = ""
        if not bool(getattr(self._settings, "barge_in_enabled", True)):
            # Unterbrechen abgeschaltet: nur auf das Antwort-Ende warten.
            while self._enabled and not self.answer_done_event.is_set():
                if time.monotonic() - started > ANSWER_DONE_TIMEOUT_SECONDS:
                    log.warning("Antwort-Wartezeit ueberschritten - gebe frei.")
                    break
                time.sleep(0.1)
            return False
        last_log = 0.0
        wake_stop = float(getattr(self._settings, "wake_threshold", 0.5)) * 0.6
        wake_stop = min(0.35, max(0.22, wake_stop))
        if gate is not None:
            gate.score_frame(None)  # Modell sicherstellen
            # Der Gate-Stream laeuft waehrend der Aufnahme weiter: in der
            # Warteschlange liegen dann die Frames der gerade gesprochenen
            # Frage. Ohne Leeren bewertet openWakeWord sofort diese alten
            # Frames ("Wake-Wort waehrend Ausgabe") und die GUI bricht die
            # eben gestartete Anfrage ab - Jarvis antwortet dann nie.
            gate.clear_queue()
        log.info("Barge-In startet (Wake-Stop-Schwelle %.2f)", wake_stop)
        try:
            while self._enabled and not self.answer_done_event.is_set():
                if time.monotonic() - started > ANSWER_DONE_TIMEOUT_SECONDS:
                    log.warning("Antwort-Wartezeit ueberschritten - gebe frei.")
                    break
                # Frames aus dem Gate-Puffer (laeuft waehrend der Antwort weiter).
                frame = gate.read_frame(0.05) if gate is not None else None
                if frame is None:
                    time.sleep(0.05)
                    continue
                audio_f = frame.astype("float32") / 32768.0
                pre_frames.append(audio_f)
                rms = float(np.sqrt(np.mean(audio_f ** 2))) if audio_f.size else 0.0

                score = 0.0
                if gate is not None:
                    try:
                        score = gate.score_frame(frame)
                    except Exception:
                        score = 0.0

                # Echo-Profil: das Maximum der letzten Pegel = Jarvis' eigene
                # Wiedergabe ueber Lautsprecher. WICHTIG: erst gegen den
                # VORHERIGEN Pegel vergleichen, erst DANACH aktualisieren -
                # sonst waere rms > echo_max*1.3 nach dem Update immer
                # rms > rms*1.3 und der Energy-Trigger tot.
                # Grundrauschen des Raums: die Schwellen MUESSEN relativ
                # dazu sein. Ein leises Mikrofon liefert beim Sprechen nur
                # ~0.01 - absolute Werte wie 0.045 wurden dort nie erreicht,
                # deshalb brach "Stopp" nie ab.
                noise_frames.append(rms)
                if len(noise_frames) >= 12:
                    ordered = sorted(noise_frames)
                    noise_floor = ordered[len(ordered) // 4]
                else:
                    noise_floor = min(rms, 0.002)
                base = max(noise_floor * 2.5, 0.0025)
                prev_echo = echo_max
                echo_max = max(rms, echo_max - 0.003)
                # Als Echo zaehlt nur, was deutlich ueber dem Raum liegt (TTS
                # ueber Lautsprecher). Sonst frisst das Grundrauschen die
                # Schwelle auf und niemand kann unterbrechen.
                echo_level = echo_max if echo_max > noise_floor * 3.0 else 0.0
                threshold = max(base, echo_level * 1.15)
                prev_echo_level = (prev_echo if prev_echo > noise_floor * 3.0
                                   else 0.0)
                prev_threshold = max(base, prev_echo_level * 1.15)
                score_peaks.append(score)
                # Pegel an die Oberflaeche (Rand/Kern reagiert auf die Stimme).
                # Nur der Anteil ueber dem eigenen Echo: sonst wuerde der Rand
                # auch ohne Benutzer im Takt von Jarvis' Stimme leuchten.
                self.level_updated.emit(max(0.0, rms - prev_echo * 0.9))

                # 1) Wake-Wort: Peak ueber ein Fenster statt Einzelwert -
                #    uebersieht auch detektierte "Jarvis"-Rufe im Echo nicht.
                peak_score = max(score_peaks) if score_peaks else 0.0
                wake_trigger = peak_score >= wake_stop and rms > threshold

                # 2) Klassisch: Sprache ueber dem Raum-/Echo-Pegel. Absolute
                #    Werte taugen nicht - der Pegel haengt am Mikrofon.
                energy_trigger = rms > prev_threshold

                elapsed = time.monotonic() - started
                if elapsed > 0.6 and (energy_trigger or wake_trigger):
                    loud_frames += 1
                else:
                    loud_frames = max(0, loud_frames - 1)

                # 3) Whisper-Verifikation (alle ~0,7 s): erkennt Stop-Befehle
                #    (auch ohne Wake-Word, z.B. "Stopp!") und klar an Jarvis
                #    gerichtete Zwischenrede ("Jarvis, warte mal"). Beliebige
                #    Hintergrundsprache ohne Anrede/Stop wird ignoriert.
                now_monotonic = time.monotonic()
                if (now_monotonic - last_whisper_check >= BARGE_IN_WHISPER_INTERVAL
                        and elapsed >= 0.6):
                    last_whisper_check = now_monotonic
                    if len(pre_frames) >= 12:   # mind. ~1 s Audio vorhanden
                        tail = np.concatenate(list(pre_frames)[-30:])
                        # Fuer Sprache zaehlt der lauteste Anteil, nicht das
                        # RMS ueber das ganze Fenster: ein kurzes "Stopp" in
                        # 2 s Stille verschwindet im Mittel sonst.
                        tail_peak = _speech_peak(tail)
                        # Nur Sprache ueber dem Raumrauschen transkribieren -
                        # auf reiner Stille halluziniert Whisper sonst ein
                        # "Stop." und schaltet die Antwort grundlos ab.
                        if tail_peak >= max(base * 1.2, noise_floor * 3.0):
                            snippet = self._quick_transcribe(tail)
                            # Ab hier zaehlt der INHALT: ein "Stopp" (auch
                            # als einzelnes Wort) bricht ab; freie Zwischenrede
                            # nur, wenn sie klar an Jarvis gerichtet ist
                            # (Stop-Befehl oder Wake-Word). Beliebige
                            # Hintergrundsprache (YouTube/Musik/TV) darf keine
                            # laufende Antwort abbrechen.
                            # Sprache muss deutlich ueber dem eigenen Echo
                            # liegen. Sonst unterbricht sich Jarvis mit seiner
                            # eigenen Stimme (Log: "Ich nutze gerade die
                            # Schreibung.", "Untertitelung des ZDF, 2020").
                            strong = tail_peak >= max(base * 2.0,
                                                      noise_floor * 4.0,
                                                      echo_level * 1.6)
                            echo_like = bool(
                                snippet and self._spoken_text
                                and speech_overlap(
                                    snippet, self._spoken_text) >= 0.55)
                            if snippet and not echo_like:
                                if looks_like_spoken_stop(
                                        snippet, allow_single=strong):
                                    log.info(
                                        "Barge-In: Stop-Befehl erkannt: %s "
                                        "(peak %.3f, raum %.3f)",
                                        snippet[:60], tail_peak, noise_floor)
                                    interrupted = True
                                    break
                                words = normalize_for_wake(snippet).split()
                                question_like = bool(
                                    self._last_question_text
                                    and speech_overlap(
                                        snippet,
                                        self._last_question_text) >= 0.6)
                                directed = is_directed_barge_in(snippet, wake_word)
                                if (strong and directed and not question_like
                                        and len(words) >= 2):
                                    log.info(
                                        "Barge-In: Zwischenrede erkannt: %s "
                                        "(rms %.3f, echo %.3f, raum %.3f)",
                                        snippet[:70], rms, echo_max,
                                        noise_floor)
                                    interrupted = True
                                    break
                                if (strong and not directed and not question_like
                                        and len(words) >= 2
                                        and snippet.strip() != last_ignored_snippet):
                                    last_ignored_snippet = snippet.strip()
                                    log.info(
                                        "Barge-In: Hintergrundrede ignoriert "
                                        "(kein Wake-/Stop-Befehl): %s",
                                        snippet[:70])

                # Direkt nach dem Start ist noch kein frisches Audio da:
                # ein Treffer waere hier fast immer ein Rest der Frage.
                if wake_trigger and elapsed > 0.35:
                    log.info("Barge-In: Wake-Wort waehrend Ausgabe "
                             "(peak %.2f, rms %.3f)", peak_score, rms)
                    interrupted = True
                    break
                if loud_frames >= BARGE_IN_FRAMES:
                    log.info("Barge-In: Sprach-Burst (rms %.3f > echo_max "
                             "%.3f, raum %.3f)", rms, echo_max, noise_floor)
                    interrupted = True
                    break

                if time.monotonic() - last_log > 2.0:
                    last_log = time.monotonic()
                    log.info("[Barge-In] rms=%.3f echo_max=%.3f score=%.2f "
                             "peak=%.2f", rms, echo_max, score, peak_score)
                time.sleep(0.02)
        finally:
            if gate is not None:
                gate.clear_queue()

        if interrupted and self._enabled:
            log.info("Barge-In: Benutzer unterbricht die Ausgabe")
            self._interrupt_spoken_text = self._spoken_text
            self.interrupt_triggered.emit()
            deadline = time.monotonic() + 3.0
            while (self._enabled and self.suppress_input
                   and not self.answer_done_event.is_set()
                   and time.monotonic() < deadline):
                time.sleep(0.05)
            self.suppress_input = False
            # Gesagtes ("Jarvis stop" etc.) nachverarbeiten statt verwerfen.
            if self._enabled:
                self._handle_interrupt_command(gate, pre_frames)
        return interrupted

    def _interrupt_tail(self) -> float:
        """Nachlauf nach einem Barge-In (etwas kuerzer als eine normale Pause)."""
        return min(SILENCE_AFTER_INTERRUPT, self._pause_tolerance())

    def _quick_transcribe(self, audio: np.ndarray) -> str:
        """Stille Whisper-Transkription (keine UI-Meldungen) fuer Barge-In.

        Nutzt den Quick-Modus (greedy, ohne VAD): diese Pruefung laeuft waehrend
        jeder Antwort sekundenweise und darf nicht mit der vollen Decodierung
        (beam_size=5, best_of=5, Temperatur-Fallback) das GPU belasten.
        """
        try:
            language = getattr(self._settings, "stt_language", "de")
            return self._transcriber.transcribe(
                audio, language=language, quick=True) or ""
        except TranscriberError as exc:
            # Fehlt das lokale Whisper-Modell, lief das vorher alle 0,7 s in
            # einen Traceback. Einmal warnen, danach still ohne Verifikation
            # weiterarbeiten (die Pegel-Erkennung greift weiterhin).
            if not getattr(self, "_quick_stt_warned", False):
                self._quick_stt_warned = True
                log.warning(
                    "Barge-In-Schnelltranskription nicht verfuegbar (%s) - "
                    "Unterbrechung laeuft nur ueber den Pegel", exc)
            return ""
        except Exception:
            log.exception("Barge-In-Schnelltranskription fehlgeschlagen")
            return ""

    def _capture_after_interrupt(self, gate, pre_frames):
        """Nimmt nach dem Barge-In das Ende der Aeusserung mit auf.

        Startet mit den gepufferten Frames VOR dem Trigger (damit "Jarvis"
        in "Hey Jarvis stop" nicht verloren geht) und liest weiter, bis
        SILENCE_AFTER_INTERRUPT Sekunden Stille vergehen (max. 4 s).
        """
        frames = [f for f in pre_frames if f.size]
        silence = 0.0
        # 4 s waren zu knapp: mitten im Nachsatz war die Aufnahme zu Ende und
        # nur der Anfang wurde als Befehl ausgefuehrt. Ende jetzt wie ueberall
        # ueber die Ruhezeit, 20 s als Notbremse.
        deadline = time.monotonic() + 20.0
        echo_max = 0.02
        while self._enabled and time.monotonic() < deadline:
            frame = gate.read_frame(0.05) if gate is not None else None
            if frame is None:
                silence += 0.05
                if frames and silence >= self._interrupt_tail():
                    break
                continue
            audio_f = frame.astype("float32") / 32768.0
            frames.append(audio_f)
            rms = float(np.sqrt(np.mean(audio_f ** 2))) if audio_f.size else 0.0
            echo_max = max(rms, echo_max - 0.0008)
            if rms > max(echo_max * 1.15, 0.02):
                silence = 0.0
            else:
                silence += 0.08
                if frames and silence >= self._interrupt_tail():
                    break
        if not frames:
            return None
        return np.concatenate(frames)

    def _handle_interrupt_command(self, gate, pre_frames) -> None:
        """Transkribiert die Unterbrechung und leitet sie als Befehl weiter.

        Damit funktionieren Stop-Befehle ("Jarvis stop") direkt waehrend
        der Ausgabe - ohne erneutes Wake Word und ohne verlorenen Text.
        """
        try:
            audio = self._capture_after_interrupt(gate, pre_frames)
            if audio is None or audio.size < SAMPLE_RATE // 4:
                log.info("Barge-In: keine Nachlauf-Audio-Daten")
                return
            # Reine Stille/Echo niemals als Befehl weitergeben - sonst
            # interpretiert Jarvis sein eigenes Rauschen ("Verstöpft.").
            # Der Frame-Peak statt RMS: der Nachlauf enthaelt viel Stille.
            peak = _speech_peak(audio)
            if peak < 0.004:   # nur echte Stille/Quantisierungsrauschen
                log.info("Barge-In: Nachlauf zu leise (peak %.3f) - verworfen",
                         peak)
                return
            text = self._transcribe(audio)
            if not text or not self._enabled:
                return
            command = self._strip_wake_from_command(text)
            if not command:
                return
            # Der Nachlauf enthaelt auch die letzten TTS-Frames. Wenn er fast
            # wortgleich mit dem gerade Gesprochenen ist, war es nur Echo.
            if (self._interrupt_spoken_text
                    and speech_overlap(command, self._interrupt_spoken_text) >= 0.85):
                log.info("Barge-In: Nachlauf nur Echo - verworfen: %s",
                         command[:60])
                return
            log.info("Barge-In-Befehl erkannt: %s", command[:80])
            self._last_question_text = command
            self.answer_done_event.clear()
            self.transcript_ready.emit(command)
            self.state_changed.emit("thinking")
        except Exception:
            log.exception("Barge-In-Nachverarbeitung fehlgeschlagen")

    def notify_answer_finished(self) -> None:
        """GUI-Meldung: Antwort (Text + TTS) ist fertig -> naechstes Fenster."""
        self.answer_done_event.set()

    def _strip_wake_from_command(self, text: str) -> str:
        wake_word = getattr(self._settings, "wake_word", "jarvis") or "jarvis"
        if contains_wake_word(text, wake_word):
            # Nur das Wake-Word ohne Befehl -> leere Eingabe. Frueher wurde
            # dann "Hey Jarvis." selbst ans LLM geschickt.
            return strip_wake_word(text, wake_word).strip()
        return text

    # ------------------------------------------------------------------
    # Gespraechsmodus wie beim Handy-Anruf
    # ------------------------------------------------------------------
    @staticmethod
    def _pcm_rms(frame) -> float:
        if frame is None or np.size(frame) == 0:
            return 0.0
        data = np.asarray(frame, dtype=np.float32) / 32768.0
        return float(np.sqrt(np.mean(data * data)) + 1e-9)

    @staticmethod
    def _condition_call_audio(frames) -> np.ndarray:
        if not frames:
            return np.zeros(0, dtype=np.float32)
        data = np.concatenate([
            np.asarray(f, dtype=np.float32) / 32768.0 for f in frames
        ])
        return _condition_audio(data.astype(np.float32))

    @staticmethod
    def _is_hangup_command(text: str) -> bool:
        """"Auflegen" beendet den Gespraechsmodus (wie am Handy)."""
        try:
            from jarvis.bridge.voice_call import VoiceCallSession

            return bool(VoiceCallSession._is_hangup_phrase(text))
        except Exception:
            norm = normalize_for_wake(text or "")
            return bool(re.search(
                r"\b(auflegen|leg auf|lege auf|gesprach beenden|"
                r"gesprach|anruf beenden|beende den anruf|beende das gesprach)\b",
                norm))

    def _call_text_is_barge(self, snippet: str, peak: float, noise: float) -> bool:
        """Darf dieser Zwischenruf die Antwort sofort stoppen?"""
        snippet = (snippet or "").strip()
        if not snippet:
            return False
        # Eigenes TTS-Echo und Nachhall der eigenen Frage nie als Unterbrechung.
        if self._spoken_text and speech_overlap(snippet, self._spoken_text) >= 0.55:
            return False
        if (self._last_question_text
                and speech_overlap(snippet, self._last_question_text) >= 0.75):
            return False
        words = normalize_for_wake(snippet).split()
        if not words:
            return False
        if len(words) <= 10 and any(w in CALL_BARGE_WORDS for w in words):
            return peak >= max(CALL_SPEECH_FLOOR, noise * 1.5)
        if len(words) >= 2:
            return peak >= max(CALL_SPEECH_FLOOR * 1.25, noise * 1.9)
        return False

    def _capture_call_utterance(self, gate, max_wait=None):
        """Eine Aussage im Gespraechsmodus aufnehmen (VAD wie am Handy)."""
        self.state_changed.emit("listening")
        pre = deque(maxlen=CALL_PRE_ROLL_FRAMES)
        utter = []
        speaking = False
        speech_frames = 0
        smooth = 0.0
        peak = 0.0
        silence = 0.0
        noise = min(max(float(getattr(self, "_call_noise", 0.012) or 0.012),
                        0.003), 0.10)
        # Gleitende Rauschschaetzung (25. Perzentil der letzten ~2 s).
        recent = deque([noise] * 10, maxlen=24)
        started = time.monotonic()
        frame_dur = 0.08
        while self._enabled:
            now = time.monotonic()
            if max_wait is not None and not speaking and now - started >= max_wait:
                self.last_capture_end_reason = "keine Sprache"
                return ("timeout", None)
            raw = gate.read_frame(0.08)
            if raw is None:
                continue
            frame = np.asarray(raw, dtype=np.int16)
            if frame.size == 0:
                continue
            rms = self._pcm_rms(frame)
            smooth = rms if smooth <= 0 else (0.55 * smooth + 0.45 * rms)
            if not speaking:
                recent.append(rms)
                noise = min(max(float(np.percentile(recent, 25)), 0.003), 0.10)
                self._call_noise = noise
                # Deutlich ueber dem Raum-Grundrauschen; ganz leise Geraeusche
                # (Luefter, Tastatur, leise Musik) loesen nichts aus.
                thresh = max(CALL_SPEECH_FLOOR, noise * 1.75)
                pre.append(frame)
                if smooth >= thresh:
                    speech_frames += 1
                else:
                    speech_frames = 0
                if speech_frames >= 2:
                    speaking = True
                    utter = list(pre)
                    peak = smooth
                    silence = 0.0
                    speech_frames = 0
                continue
            utter.append(frame)
            peak = max(smooth, peak * 0.96)
            if smooth < noise:
                noise = 0.7 * noise + 0.3 * smooth
            duration = len(utter) * frame_dur
            # Ende auch bei gleichmaessigem Hintergrund (Musik/TV): relativ
            # zur eigenen Stimme UND zum Grundrauschen.
            # Schwelle nie unter das Grundrauschen legen: vorher fiel
            # end_level bei gleichmaessigem Hintergrund unter den
            # Rauschpegel, die Stille-Erkennung griff nie und jede Aufnahme
            # lief bis zum 15-s-Limit. noise*1.25 liegt immer ueber dem
            # Ruhepegel; peak*0.40 beendet laute Sprache zuegig.
            end_level = max(0.010, noise * 1.25, peak * 0.40)
            self.level_updated.emit(max(0.0, smooth))
            if smooth >= end_level:
                silence = 0.0
            else:
                silence += frame_dur
            if (duration >= CALL_MAX_UTTERANCE_S
                    or (silence >= CALL_SILENCE_S
                        and duration >= CALL_MIN_UTTERANCE_S)):
                audio = self._condition_call_audio(utter)
                self.last_capture_end_reason = (
                    "Limit" if duration >= CALL_MAX_UTTERANCE_S
                    and silence < CALL_SILENCE_S else "Ruhe")
                log.info(
                    "Aufnahme (Gespr\u00e4ch): %.1f s Audio | Ende=%s | Rauschen=%.3f",
                    duration, self.last_capture_end_reason, noise)
                if audio is not None and audio.size:
                    return ("ok", audio)
                return ("timeout", None)
        return ("abort", None)

    def _wait_answer_with_barge(self, gate):
        """Wartet auf das Antwort-Ende und erkennt Zwischenreden sofort.

        Rueckgabe: ("done", None) | ("interrupted", audio) |
                   ("utterance", audio) | ("abort", None).
        "utterance" bedeutet: die Antwort war fertig und der Nutzer hat
        gleich weitergesprochen - der Text wird direkt als naechster Befehl
        verarbeitet (wie ein fortlaufendes Gespraech am Handy).
        """
        if gate is not None:
            gate.clear_queue()
            try:
                gate.score_frame(None)
            except Exception:
                pass
        started = time.monotonic()
        pre = deque(maxlen=CALL_PRE_ROLL_FRAMES)
        utter = []
        speaking = False
        speech_frames = 0
        smooth = 0.0
        peak = 0.0
        silence = 0.0
        noise = min(max(float(getattr(self, "_call_noise", 0.012) or 0.012),
                        0.003), 0.10)
        validated = False
        cut = 0
        last_check = 0.0
        frame_dur = 0.08
        echo_level = 0.0
        echo_ref = 0.0
        started_in_think = False
        listening_emitted = False

        def _announce_listening():
            """Oberflaeche sofort auf 'hoert zu' schalten (nicht 'Bereit')."""
            nonlocal listening_emitted
            if not listening_emitted and self._enabled:
                listening_emitted = True
                self.state_changed.emit("listening")

        def _finish_candidate(as_interrupt: bool, trim: bool = False):
            frames = utter[cut:] if (validated and cut) else utter
            if trim and len(frames) > 22:
                frames = frames[-22:]
            audio = self._condition_call_audio(frames)
            if audio is None or not audio.size:
                return ("done", None)
            return ("interrupted" if as_interrupt else "utterance", audio)

        while self._enabled:
            now = time.monotonic()
            if now - started > ANSWER_DONE_TIMEOUT_SECONDS:
                log.warning("Antwort-Wartezeit ueberschritten - gebe frei.")
                return ("done", None)
            if self.answer_done_event.is_set() and not speaking:
                return ("done", None)
            raw = gate.read_frame(0.08) if gate is not None else None
            if raw is None:
                continue
            frame = np.asarray(raw, dtype=np.int16)
            if frame.size == 0:
                continue
            rms = self._pcm_rms(frame)
            smooth = rms if smooth <= 0 else (0.55 * smooth + 0.45 * rms)
            tts_active = bool(self.output_playing or self.suppress_input)
            if speaking and not tts_active and self.answer_done_event.is_set():
                # Antwort ist gerade fertig geworden, waehrend der Nutzer
                # schon weiterspricht -> Anzeige auf "hoert zu" schalten.
                _announce_listening()
            if tts_active:
                echo_level = max(smooth, echo_level * 0.98)
            else:
                echo_level = 0.0
            if not speaking:
                if smooth < noise:
                    noise = 0.7 * noise + 0.3 * smooth
                elif not tts_active and smooth < max(0.012, noise * 1.5):
                    noise = min(smooth, noise * 1.04 + 0.0004)
                self._call_noise = max(0.003, noise)
                thresh = max(CALL_SPEECH_FLOOR, noise * 1.75)
                pre.append(frame)
                if smooth >= thresh:
                    speech_frames += 1
                else:
                    speech_frames = 0
                if speech_frames >= 2:
                    speaking = True
                    utter = list(pre)
                    peak = smooth
                    silence = 0.0
                    speech_frames = 0
                    validated = False
                    cut = 0
                    last_check = 0.0
                    echo_ref = echo_level
                    started_in_think = (
                        not tts_active and not self.answer_done_event.is_set())
                    if not tts_active and self.answer_done_event.is_set():
                        # Antwort ist fertig und der Nutzer spricht direkt
                        # weiter: sofort "hoert zu" zeigen statt "Bereit".
                        _announce_listening()
                continue

            utter.append(frame)
            peak = max(smooth, peak * 0.96)
            duration = len(utter) * frame_dur
            # Schwelle nie unter das Grundrauschen legen: vorher fiel
            # end_level bei gleichmaessigem Hintergrund unter den
            # Rauschpegel, die Stille-Erkennung griff nie und jede Aufnahme
            # lief bis zum 15-s-Limit. noise*1.25 liegt immer ueber dem
            # Ruhepegel; peak*0.40 beendet laute Sprache zuegig.
            end_level = max(0.010, noise * 1.25, peak * 0.40)
            if smooth >= end_level:
                silence = 0.0
            else:
                silence += frame_dur

            if not validated:
                # Nur waehrend laufender TTS-Ausgabe darf freie Zwischenrede
                # stoppen. In der Denkphase (kein Ton) wuerde sonst jede
                # Hintergrundsprache die Antwort grundlos abbrechen; dort
                # zaehlt nur ein klarer Stopp-/Wake-Befehl.
                if (now - last_check >= CALL_VALIDATE_INTERVAL
                        and duration >= 0.45):
                    last_check = now
                    tail = utter[-22:]
                    tail_audio = np.concatenate([
                        np.asarray(f, dtype=np.float32) / 32768.0
                        for f in tail
                    ])
                    tail_peak = _speech_peak(tail_audio)
                    min_peak = max(CALL_SPEECH_FLOOR, noise * 1.75)
                    if tts_active:
                        min_peak = max(min_peak, echo_ref * 1.30)
                    if tail_peak >= min_peak:
                        snippet = self._quick_transcribe(tail_audio)
                        if snippet:
                            echo_like = bool(
                                (self._spoken_text
                                 and speech_overlap(snippet, self._spoken_text) >= 0.55)
                                or (self._last_question_text
                                    and speech_overlap(
                                        snippet, self._last_question_text) >= 0.75))
                            if echo_like:
                                # Eigenes Echo: Kandidat verwerfen und auf die
                                # echte Stimme warten.
                                speaking = False
                                utter = []
                                pre.clear()
                                smooth = 0.0
                                peak = 0.0
                                silence = 0.0
                                speech_frames = 0
                                echo_ref = 0.0
                                continue
                            wake_word = (getattr(self._settings, "wake_word", "jarvis")
                                         or "jarvis")
                            if tts_active:
                                # Stoppbefehl ODER klare Zwischenrede.
                                ok = self._call_text_is_barge(
                                    snippet, tail_peak, noise)
                            else:
                                ok = (is_directed_barge_in(snippet, wake_word)
                                      and self._call_text_is_barge(
                                          snippet, tail_peak, noise))
                            if ok:
                                validated = True
                                cut = max(0, len(utter) - 14)
                                self._interrupt_spoken_text = self._spoken_text
                                log.info(
                                    "Barge-In (Gespr\u00e4ch): %s (peak %.3f, rauschen %.3f)",
                                    snippet[:70], tail_peak, noise)
                                self.interrupt_triggered.emit()
                                # Ausgabe wird sofort gestoppt - der Nutzer
                                # spricht weiter, also hoert Jarvis jetzt zu.
                                _announce_listening()

            if validated:
                self.level_updated.emit(max(0.0, smooth))

            finished = (duration >= CALL_MAX_UTTERANCE_S
                        or (silence >= CALL_SILENCE_S
                            and duration >= CALL_MIN_UTTERANCE_S))
            if finished:
                if validated:
                    return _finish_candidate(True)
                if self.answer_done_event.is_set():
                    # Sprache, die schon waehrend der Denkphase lief, war
                    # Hintergrund (TV/Musik/Andere) - nicht als naechsten
                    # Befehl uebernehmen, sonst bricht Jarvis grundlos ab.
                    if started_in_think and not validated:
                        return ("done", None)
                    # Antwort ist vorbei und der Nutzer spricht weiter:
                    # Inhalt pruefen (kein Echo/Rauschen) und als naechsten
                    # Befehl verwenden.
                    tail = utter[-22:]
                    tail_audio = np.concatenate([
                        np.asarray(f, dtype=np.float32) / 32768.0
                        for f in tail
                    ])
                    tail_peak = _speech_peak(tail_audio)
                    snippet = (self._quick_transcribe(tail_audio)
                               if tail_peak >= max(CALL_SPEECH_FLOOR, noise * 1.6) else "")
                    if snippet and self._call_text_is_barge(
                            snippet, tail_peak, noise):
                        return _finish_candidate(False, trim=True)
                    return ("done", None)
                # Kandidat war nur Echo/Rauschen waehrend der Antwort.
                speaking = False
                utter = []
                pre.clear()
                smooth = 0.0
                peak = 0.0
                silence = 0.0
                speech_frames = 0
                validated = False
                cut = 0
                echo_ref = 0.0
        return ("abort", None)

    def _run_call_session(self, gate, manual_once: bool = False,
                          wake_verify=None) -> None:
        """Dialog auf dem offenen Gate-Stream (wie Handy, aber mit Pause).

        Auf dem PC kehrt Jarvis nach einer kurzen Nachfrage-Pause wieder in
        den Hotword-Standby zurueck. So hoert er nicht endlos mit und schickt
        nicht jedes leise Hintergrundgeraesch an das Modell.
        """
        log.info("Gespraechsmodus aktiv (wie Handy-Anruf)")
        try:
            ambient = float(gate.ambient_rms())
        except Exception:
            ambient = 0.0
        self._call_noise = min(max(ambient if ambient > 0 else 0.012,
                                   0.004), 0.08)
        # WICHTIG: gate.clear_queue() NICHT aufrufen. Direkt nach "Hey Jarvis"
        # gesprochene Befehle stecken schon in der Warteschlange und gingen
        # sonst verloren (erste Reden wurde nicht beantwortet).
        pending_audio = None
        first_round = True
        verify_checked = False
        while self._enabled:
            if pending_audio is None:
                wait_s = (CALL_FIRST_WAIT_S if first_round
                          else CALL_FOLLOWUP_WAIT_S)
                status, audio = self._capture_call_utterance(
                    gate, max_wait=wait_s)
                if not self._enabled or status == "abort":
                    return
                if status == "timeout":
                    if manual_once:
                        log.info("Einzelaufnahme beendet (keine Sprache)")
                    else:
                        log.info("Keine Sprache mehr - zurueck in Hotword-Standby")
                    return
                if status != "ok" or audio is None:
                    if manual_once or not first_round:
                        return
                    continue
            else:
                audio = pending_audio
                pending_audio = None
            text = self._transcribe(audio)
            if not self._enabled:
                return
            if not text:
                log.info("Leere Erkennung - zurueck in Hotword-Standby")
                return
            if _is_quiet_stop(text, audio):
                if manual_once or not first_round:
                    return
                continue
            command = self._strip_wake_from_command(text)
            if not command:
                if first_round:
                    continue
                return
            if wake_verify is not None and not verify_checked and not manual_once:
                verify_checked = True
                event, result = wake_verify
                if not event.wait(timeout=0.8):
                    log.info("Wake-Pruefung dauert laenger - Befehl wird angenommen")
                elif not result.get("ok", True):
                    log.info("Wake-Pruefung: kein 'Jarvis' erkannt - Befehl verworfen")
                    self.state_changed.emit("standby")
                    return
            if self._is_hangup_command(command):
                log.info("Gespraech beendet durch: %s", command[:60])
                self.info_message.emit("\U0001f4f4 Gespr\u00e4ch beendet.")
                self.state_changed.emit("standby")
                return
            self._last_question_text = command
            self.answer_done_event.clear()
            self.transcript_ready.emit(command)
            self.state_changed.emit("thinking")
            mode, tail = self._wait_answer_with_barge(gate)
            if not self._enabled or mode == "abort":
                return
            first_round = False
            if manual_once:
                log.info("Einzelaufnahme beendet")
                return
            if tail is not None:
                pending_audio = tail

    def _run_classic(self) -> None:
        """Dauermodus: jedes Mikrofon-Ereignis wird transkribiert und geprueft."""
        log.info("Sprachsteuerung im Dauermodus (ohne Wake-Word)")
        log.info("Sprachsteuerung gestartet (Wake-Word: %s)",
                 getattr(self._settings, "wake_word_enabled", True))
        self._armed = False
        try:
            while self._enabled:
                status, audio = self._safe_capture(None)
                if status == "abort" or not self._enabled:
                    break
                if status == "timeout":
                    continue
                text = self._transcribe(audio)
                if not self._enabled:
                    break
                if text:
                    command = self._handle_transcript(text)
                    if command:
                        self.transcript_ready.emit(command)
        except MicUnavailableError as exc:
            if self._enabled:
                self.error_occurred.emit(str(exc))
        except TranscriberError as exc:
            if self._enabled:
                self.error_occurred.emit(str(exc))
        except Exception as exc:
            log.exception("Unerwarteter Fehler in der Sprachsteuerung")
            if self._enabled:
                self.error_occurred.emit(f"Sprachsteuerung fehlgeschlagen: {exc}")
        finally:
            self._enabled = False
            self.state_changed.emit("off")
            self.listening_stopped.emit()
            log.info("Sprachsteuerung beendet")

    # ------------------------------------------------------------------
    def _handle_transcript(self, text: str) -> str | None:
        """Wendet Wake-Word-Regeln an. Gibt den Befehl oder None zurueck."""
        wake_enabled = bool(getattr(self._settings, "wake_word_enabled", True))
        if not wake_enabled:
            # Dauermodus: alles ist ein Befehl. Ein eventuell mitgesprochenes
            # "Hey Jarvis" wird trotzdem entfernt.
            return self._strip_wake_from_command(text)

        wake_word = getattr(self._settings, "wake_word", "jarvis") or "jarvis"

        if not self._armed:
            if contains_wake_word(text, wake_word):
                self.wake_detected.emit()
                remainder = strip_wake_word(text, wake_word)
                if len(remainder.split()) >= MIN_COMMAND_WORDS_AFTER_WAKE:
                    return remainder
                self._armed = True
                self.info_message.emit("\U0001f916 Ja? Ich hoere zu ...")
            return None

        self._armed = False
        if contains_wake_word(text, wake_word):
            remainder = strip_wake_word(text, wake_word)
            return remainder if remainder else text
        return text

    # ------------------------------------------------------------------
    def _capture_command(self, gate, followup: bool = False,
                         hard_limit: Optional[float] = None):
        """Nimmt den Befehl auf - bevorzugt direkt aus dem Gate-Audiostream.

        Das Gate hoert bereits auf genau dem Mikrofon, das das Wake-Word
        erkannt hat. Ein zweiter Stream auf demselben Geraet (WDM-KS) liefert
        oft nur Stille, deshalb wird hier derselbe Audiostream weiterbenutzt.

        ``followup=True`` gilt fuer die Zeit nach einer Antwort: dort ist die
        Aufnahme auf das 6-s-Fenster plus Nachlauf begrenzt, damit Jarvis
        danach zuverlaessig in den Hotword-Standby zurueckkehrt.
        """
        # Die Aufnahme ist jetzt offen: ein Force-Trigger von vorher wuerde
        # sonst nach dieser Runde eine zweite, ungewollte Aufnahme starten.
        self._manual_listen.clear()
        limit = (FOLLOWUP_WINDOW_SECONDS + self._pause_tolerance()
                 if followup else None)
        if getattr(gate, "has_stream", lambda: False)():
            return self._capture_from_gate(
                gate, FOLLOWUP_WINDOW_SECONDS, max_seconds=limit,
                hard_limit=hard_limit)
        gate.pause()
        try:
            return self._safe_capture(limit or FOLLOWUP_WINDOW_SECONDS)
        finally:
            if self._enabled:
                gate.resume()

    def _capture_from_gate(self, gate, speech_window: Optional[float] = None,
                           max_seconds: Optional[float] = None,
                           hard_limit: Optional[float] = None):
        """VAD-Aufnahme auf den 16-kHz-Frames des Wake-Gates."""
        frames = []
        had_voice = False
        # Pegel des Vorlaufs = Raumrauschen VOR der Sprache. Es ist die
        # verlaesslichste Rauschschaetzung, die es gibt.
        pre_levels: "list[float]" = []
        # Vorlauf: bereits gepufferte Frames enthalten den Befehlsbeginn.
        # 24 statt 12 Frames (~1,9 s), damit Sprache waehrend der Wake-Pruefung
        # oder des Bestaetigungstons nicht am Anfang verloren geht.
        while len(frames) < 24:
            frame = gate.read_frame(timeout=0.02)
            if frame is None:
                break
            frames.append(frame)
            pre_rms = float(np.sqrt(np.mean(
                (frame.astype(np.float32) / 32768.0) ** 2)))
            pre_levels.append(pre_rms)
        # Der Vorlauf zaehlt NICHT als Sprache: bei lautem Raum liegt er immer
        # ueber 0,002, und Jarvis transkribierte dann nur Raumrauschen.
        # Sprache zaehlt erst ab drei Sprachframes NACH dem Start.

        self.state_changed.emit("listening")
        end_reason = "lauf"
        self.last_capture_end_reason = ""
        tolerance = self._pause_tolerance()
        # Zeitfenster: beim Follow-up 6 s, sonst die Notbremse. Innerhalb des
        # Fensters wird gewartet, bis Sprache beginnt; danach entscheiden die
        # Ruhe-Regeln unten.
        max_seconds = float(max_seconds) if max_seconds else 120.0
        started = time.monotonic()
        spoken = False
        speech_frames = 0
        last_voice = started
        # Letzte Stelle mit KLARER Sprache (ueber der Anzeige-Schwelle).
        # Damit endet die Aufnahme auch bei gleichmaessigem Hintergrund.
        last_speech = started
        # Sprachspitze der letzten Sekunden (klingt langsam ab) und Beginn der
        # aktuellen Pause darunter. Damit endet die Aufnahme auch in einem
        # lauten Raum: sobald der Pegel klar unter die eigene Stimme faellt.
        peak_level = 0.0
        pause_since = 0.0
        # Rauschpegel aus dem Vorlauf (25. Perzentil). Frames ueber 0,05
        # ausschliessen: sonst landet der laute Bestaetigungston ("Ja?") in
        # der Schaetzung und echte Sprache faellt unter die Schwelle. Im
        # Betrieb faellt der Wert sofort auf leisere Stellen, steigt nur
        # langsam (0,2 % pro Frame).
        pre_quiet = [v for v in pre_levels if 0.0 < v <= 0.05]
        if pre_quiet:
            noise_ref = float(np.percentile(pre_quiet, 25))
        elif pre_levels:
            noise_ref = min(pre_levels)
        else:
            noise_ref = 0.0
        speech_level = 0.0

        while self._enabled:
            frame = gate.read_frame(timeout=0.1)
            now = time.monotonic()
            if frame is not None:
                frames.append(frame)
                rms = float(np.sqrt(np.mean(
                    (frame.astype(np.float32) / 32768.0) ** 2)))
                if noise_ref <= 0.0 or rms < noise_ref:
                    noise_ref = rms            # leiser -> sofort uebernehmen
                else:
                    noise_ref = min(noise_ref * 1.002, rms)   # langsam nach oben
                noise = noise_ref
                # Spitzenpegel zuruecknehmen (Halbwertszeit rund 1,4 s): ein
                # einzelner lauter Ton (Husten, Tuer, Stuhlschrammen) darf die
                # Schwelle nicht hoch halten und leise Sprache danach als
                # Pause werten.
                speech_level = max(rms, speech_level * 0.94)
                # Schwelle fuer "hier spricht jemand" (Anzeige, Sprachbeginn).
                speech_thresh = max(0.0015, noise * 2.0)
                if speech_level > 0.0:
                    # Schwelle nie unter das Grundrauschen legen - sonst gilt
                    # Dauer-Hintergrund (Discord, Musik) als Sprache und die
                    # Aufnahme endet nie. Der Boden bleibt aber unter der
                    # halben Stimme, damit gleichmaessige Rede zaehlt.
                    floor = max(0.0015, noise * 1.5)
                    ceiling = max(speech_level * 0.35, floor)
                    speech_thresh = max(floor, min(
                        max(speech_thresh, speech_level * 0.15), ceiling))
                    # Ruhe: nie unter dem gemessenen Raumrauschen. Vorher
                    # konnte min(noise*1.35, speech*0.22) unter dem Rauschen
                    # liegen - die Aufnahme lief dann bei Dauerrauschen bis
                    # zum Limit und "Hey, Job." wurde als Befehl gesendet.
                    quiet_thresh = max(0.0012, noise * 1.35,
                                       speech_level * 0.22)
                else:
                    quiet_thresh = max(0.0012, noise * 1.35)
                speaking = rms > speech_thresh
                # Anzeige: nur echte Sprache bewegt den Kern. Raumrauschen
                # und ferne Stimmen lassen ihn jetzt ruhig.
                self.level_updated.emit(rms if speaking else 0.0)
                self._level = (min(1.0, rms / max(speech_thresh * 4.0, 0.0008))
                               if speaking else 0.0)
                if rms > quiet_thresh:
                    last_voice = now
                if speaking:
                    speech_frames += 1
                    spoken = True
                    # Erst ab drei Sprachframes (~240 ms) gilt die Aufnahme
                    # als echte Aeusserung, nicht als einzelner Knall.
                    had_voice = speech_frames >= 3
                    last_speech = now
                # Sprachspitze nachfuehren und Pausen darunter messen. Auch
                # wenn der Pegel als Sprache gilt: bei Dauerrauschen (Musik,
                # Luefter) ist der Abfall unter die eigene Spitze das einzige
                # verlaessliche Ende.
                peak_level = max(rms, peak_level * 0.985)
                if (peak_level > 0.010 and rms < peak_level * 0.55):
                    if pause_since == 0.0:
                        pause_since = now
                else:
                    pause_since = 0.0
            # Follow-up-Fenster abgelaufen, ohne dass wirklich gesprochen
            # wurde: zurueck in den Hotword-Standby. Ohne diese Grenze zog
            # leises Raumrauschen die Aufnahme bis zum 2-Minuten-Limit und
            # Jarvis beantwortete jedes Gespraech im Raum.
            # Noch keine Sprache: nur das Zeitfenster darf beenden.
            if (speech_window and now - started >= float(speech_window)
                    and not spoken):
                self.last_capture_end_reason = "keine Sprache"
                log.info(
                    "Keine Sprache in %.1f s - zurueck in den Hotword-Standby",
                    float(speech_window))
                return ("timeout", None)
            # Ab hier nur beenden, wenn schon Sprache erkannt wurde. Sonst
            # endete die Aufnahme 2,6 s nach dem Wake-Word, bevor der Nutzer
            # ueberhaupt anfing zu sprechen (gemeldet: "bricht einfach ab").
            # Erst stoppen, wenn wirklich Ruhe ist - nie mitten im Satz.
            if spoken and now - last_voice >= tolerance and now - started > 1.0:
                end_reason = "Ruhe"
                break
            # Klar unter die eigene Stimme gefallen: die Aeusserung ist zu Ende.
            # Das greift auch, wenn im Raum dauerhaft etwas rauscht (Discord,
            # Musik) und deshalb nie echte Stille kommt.
            if (spoken and pause_since
                    and now - pause_since >= max(1.2, tolerance * 0.6)
                    and now - started > 1.5):
                end_reason = "Sprachspitze"
                break
            # Auch bei Dauer-Hintergrund (Discord, Luefter, Musik) muss die
            # Aufnahme enden: 4 s ohne eine einzige klare Sprachstelle = Ende.
            # Ohne diese Grenze lief sie bei gleichmaessigem Rauschen bis zum
            # Limit - Jarvis "hoerte nicht auf zuzuhoeren".
            if (spoken and now - last_speech >= max(4.0, tolerance * 1.5)
                    and now - started > 1.5):
                end_reason = "Sprache"
                break
            if hard_limit is not None and now - started >= float(hard_limit):
                # Einzelaufnahme hart begrenzen: nie 2 Minuten Raumton an
                # das Modell schicken, nur weil Hintergrundsprache laeuft.
                end_reason = "Limit"
                break
            # Das Zeitfenster (Follow-up: 6 s + Nachlauf) darf nur beenden,
            # wenn wirklich Ruhe ist. Vorher brach die Aufnahme bei genau
            # 8,6 s ab, auch wenn der Nutzer gerade sprach - die halbe Frage
            # landete dann als Befehl beim LLM.
            if (now - started >= max_seconds
                    and (not spoken or now - last_voice >= tolerance)):
                end_reason = "Fenster"
                break
            if now - started >= MAX_UTTERANCE_SECONDS:
                end_reason = "Limit"
                break

        if not frames or not had_voice:
            # Niemand hat gesprochen -> zurueck in den Standby, statt endlos
            # weiter aufzunehmen und Stille zu transkribieren.
            return ("timeout", None)
        audio = _condition_audio(
            np.concatenate(frames).astype(np.float32) / 32768.0)
        self.state_changed.emit("transcribing")
        if audio.size < SAMPLE_RATE // 2:
            return ("timeout", None)
        if not self._enabled:
            end_reason = "Abbruch"
        self.last_capture_end_reason = end_reason
        log.info(
            "Aufnahme (Gate): %.1f s Audio | Ende=%s | Sprache=%.3f | Rauschen=%.3f",
            audio.size / SAMPLE_RATE, end_reason, speech_level, noise_ref)
        return ("ok", audio)

    # ------------------------------------------------------------------
    def _safe_capture(self, speech_window: Optional[float] = None):
        """_capture, aber ein Mikrofonfehler beendet nicht die Sprachsteuerung.

        Vorher bedeutete ein einziger fehlgeschlagener Aufnahmeversuch, dass
        der gesamte Standby-Thread starb und die Steuerung aus blieb.
        """
        try:
            return self._capture(speech_window)
        except MicUnavailableError as exc:
            log.warning("Aufnahme fehlgeschlagen (%s) - Standby laeuft weiter", exc)
            self.info_message.emit(
                "Aufnahme fehlgeschlagen - Mikrofon wird neu gesucht ...")
            time.sleep(1.0)
            return ("timeout", None)

    def _capture(self, speech_window: Optional[float] = None):
        """VAD-Aufnahme ohne Phrasen-Limit.

        Wartet bis zu ``speech_window`` Sekunden auf den Beginn der Sprache
        (None = unbegrenzt). Hat der Benutzer begonnen zu sprechen, wird die
        Aufnahme NIEMALS unterbrochen - sie endet erst nach SILENCE_AFTER_
        SPEECH Sekunden Stille (oder beim Abschalten).

        Rueckgabe: (status, audio) mit status in:
          "ok"      - Aufnahme fertig, audio enthaelt PCM-Daten
          "timeout" - Sprachfenster abgelaufen ohne Sprachbeginn
          "abort"   - Sprachsteuerung wurde beendet
        """
        # Immer das GERAET DES GATES nehmen: die Windows-Indizes aendern
        # sich, und das Gate waehlt bei Bedarf ein anderes Mikrofon.
        device = getattr(getattr(self, "_gate", None), "active_device", None)
        if device is None:
            device = getattr(self, "_active_mic", None)
        if device is None:
            # Auch im Dauermodus den Namen aufloesen statt blind den
            # Windows-Index zu nehmen (der zeigt nach dem Umstecken falsch).
            device = mic_select.resolve_index(
                str(getattr(self._settings, "mic_device_name", "") or ""),
                int(getattr(self._settings, "mic_device_index", -1)))
            if device is not None:
                self._active_mic = device
        if device is None:
            device = int(getattr(self._settings, "mic_device_index", -1))
        recorder = AudioRecorder(device=None if int(device) < 0 else int(device))
        recorder.start()
        self.state_changed.emit("listening")

        tolerance = self._pause_tolerance()
        threshold = None
        had_speech = False
        quiet_seconds = 0.0
        waited = 0.0

        # Phase 1: auf Sprachbeginn warten (max. speech_window Sekunden).
        while True:
            if not self._enabled:
                recorder.abort()
                return ("abort", None)
            if speech_window is not None and waited >= speech_window:
                recorder.stop()
                return ("timeout", None)

            level = recorder.read_level()
            self._level = min(1.0, level * 8.0)
            # Nur echte Sprache bewegt die Oberflaeche, nicht das Raumrauschen.
            self.level_updated.emit(
                level if (threshold is not None and level > threshold) else 0.0)
            if threshold is None and recorder.level_count >= CALIBRATION_BLOCKS:
                threshold = max(0.003, recorder.noise_floor() * 2.5)
            if threshold is not None and level > threshold:
                had_speech = True
                break
            time.sleep(0.05)
            waited += 0.05

        # Phase 2: mitschneiden, solange gesprochen wird - kein Limit.
        while True:
            if not self._enabled:
                recorder.abort()
                return ("abort", None)
            level = recorder.read_level()
            self._level = min(1.0, level * 8.0)
            self.level_updated.emit(
                level if (threshold is not None and level > threshold) else 0.0)
            if threshold is not None and level > threshold:
                had_speech = True
                quiet_seconds = 0.0
            elif had_speech:
                quiet_seconds += 0.05
                if quiet_seconds >= tolerance:
                    break
            time.sleep(0.05)

        audio = recorder.stop()
        self.state_changed.emit("transcribing")
        if audio.size:
            log.info("Aufnahme beendet: %.1f s Audio nach %.1f s Pause "
                     "(Grenze %.1f s)", audio.size / SAMPLE_RATE,
                     quiet_seconds, tolerance)
        if audio.size < SAMPLE_RATE // 2:
            return ("timeout", None)
        return ("ok", audio)

    def _transcribe(self, audio: np.ndarray) -> str:
        language = getattr(self._settings, "stt_language", "de")
        self.info_message.emit("Transkribiere ...")
        try:
            text = self._transcriber.transcribe(
                audio,
                language=language,
                on_progress=lambda msg: self.info_message.emit(msg),
            )
        except TranscriberError as exc:
            # Ein STT-Ausfall darf die Sprachsteuerung nicht beenden: vorher
            # starb der ganze Standby-Thread, wenn Gemini kurz nicht
            # antwortete und kein lokales Whisper-Modell installiert war.
            log.warning("Transkription fehlgeschlagen (%s) - hoere weiter zu", exc)
            return ""
        finally:
            self.info_message.emit("")
        return clean_transcript(text, audio=audio, logger=log)
