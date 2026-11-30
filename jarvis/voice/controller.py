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

import numpy as np
from PySide6.QtCore import QThread, Signal

from jarvis.utils.logger import log
from jarvis.voice.recorder import (
    AudioRecorder, MicUnavailableError, SAMPLE_RATE, _condition_audio,
)
from jarvis.voice import mic_select
from jarvis.voice.stt import Transcriber, TranscriberError

FOLLOWUP_WINDOW_SECONDS = 8.0   # Mikrofon bleibt nach jeder Antwort so lange offen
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
# Fuer FREIE Sprache (nicht nur "stop") reicht ein klarer Sprachpegel. Ein
# Vergleich gegen das eigene Echo bringt hier nichts: das Echo-Maximum passt
# sich sofort an, sodass laengeres Dazwischenreden nie "lauter" waere. Ob es
# wirklich der Benutzer ist, entscheidet stattdessen der Textabgleich mit dem
# gerade vorgelesenen Satz (speech_overlap).
BARGE_IN_SPEECH_MIN_RMS = 0.012

WAKE_VARIANTS = (
    "hey jarvis", "jarvis", "jarwis", "jarbis", "jarves", "jarvise",
    "jar vis", "dschawis", "jasper", "javis", "tscharwis", "dschawiss",
)
MIN_COMMAND_WORDS_AFTER_WAKE = 2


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
        self._once_mode = False
        self._armed = False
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

    # ------------------------------------------------------------------
    def is_listening(self) -> bool:
        return self.isRunning() and self._enabled

    def start_once(self) -> None:
        if self.isRunning():
            return
        self._enabled = True
        self._once_mode = True
        self._armed = False
        self.start()

    def start_continuous(self) -> None:
        if self.isRunning():
            return
        self._enabled = True
        self._once_mode = False
        self._armed = False
        self.start()

    def stop_listening(self) -> None:
        self._enabled = False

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
        if not self._once_mode and wake_enabled:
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
        # Das Gate fuer die Weboberflaeche sichtbar machen (Live-Pegel).
        self._gate = gate
        try:
            while self._enabled:
                # STANDBY: exklusiv aufs Wake Word lauschen (Low-CPU,
                # kein Whisper/STT, kein LLM).
                # Pegel zuruecksetzen: sonst liefert die Oberflaeche den
                # letzten Aufnahmewert weiter und der Kern pulsiert, obwohl
                # Jarvis nur noch auf das Wake-Word wartet.
                self._level = 0.0
                self.state_changed.emit("standby")
                try:
                    gate.start()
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
                    triggered = gate.wait_for_trigger(lambda: self._enabled)
                    if not triggered or not self._enabled:
                        break
                except Exception as exc:
                    log.exception("Hotword-Standby fehlgeschlagen")
                    if self._enabled:
                        self.error_occurred.emit(
                            f"Hotword-Standby fehlgeschlagen: {exc}"
                        )
                    break

                # Gate-Stream BLEIBT offen, damit Barge-In (waehrend der
                # Antwort) die Mikrofon-Frames mitnutzen kann.
                self.wake_detected.emit()
                # Sofort sichtbar "hoert zu": die Oberflaeche soll schon mit
                # dem Wake-Word umschalten, nicht erst wenn die Aufnahme nach
                # dem Bestaetigungs-Sound wirklich laeuft.
                self.state_changed.emit("listening")
                # Kurze Pause: Bestaetigungs-Sound nicht mitaufnehmen; die
                # GUI schaltet suppress_input bis zum Sound-Ende.
                time.sleep(0.3)
                self._wait_while_suppressed()

                # Gate schliessen: WDM-KS-Geraete erlauben keinen zweiten
                # Stream, sonst verstummt das Gate und die Standby-Pruefung
                # haelt das Mikrofon faelschlich fuer tot.
                status, audio = self._capture_command(gate)
                if status == "abort" or not self._enabled:
                    break
                if status == "timeout":
                    continue          # 6 s Stille -> Status = STANDBY
                text = self._transcribe(audio)
                if not (text and self._enabled):
                    continue
                command = self._strip_wake_from_command(text)
                if not command:
                    continue
                self._last_question_text = command
                # Timer-Reset: jede Frage wartet auf ihr EIGENES Antwort-Ende,
                # danach startet das 6-s-Fenster neu.
                self.answer_done_event.clear()
                self.transcript_ready.emit(command)
                self.state_changed.emit("thinking")

                # Follow-up-Schleife: nach jeder abgeschlossenen Antwort
                # bleibt das Mikrofon fuer genau 6 Sekunden offen. Der Timer
                # beginnt erst, wenn die GUI das Ende der vollstaendig
                # abgespielten Antwort meldet (LLM-Wartezeit zaehlt nicht).
                # Waehrend der Ausgabe erkennt ein VAD-Monitor Barge-In;
                # dann wechselt Jarvis sofort in den Aufnahmemodus.
                while self._enabled:
                    self._wait_for_answer_done(gate)
                    if not self._enabled:
                        break
                    self._wait_while_suppressed()
                    status, audio = self._capture_command(gate)
                    if status == "abort" or not self._enabled:
                        return
                    if status == "timeout":
                        break         # 6 s Stille -> Status = STANDBY
                    text = self._transcribe(audio)
                    if text and self._enabled:
                        self._last_question_text = text
                        # Timer-Reset fuer die neue Frage (siehe oben).
                        self.answer_done_event.clear()
                        self.transcript_ready.emit(text)
                        self.state_changed.emit("thinking")
                # Zurueck in den Hotword-Standby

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

                # 3) Whisper-Verifikation (alle ~1,4 s): erkennt sowohl
                #    "Jarvis stop" als auch normale Zwischenrede. Damit kann
                #    der Benutzer Jarvis mitten im Satz unterbrechen, ohne
                #    "Hey Jarvis" zu sagen.
                now_monotonic = time.monotonic()
                if now_monotonic - last_whisper_check >= BARGE_IN_WHISPER_INTERVAL:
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
                            # als einzelnes Wort) bricht ab; alles andere nur,
                            # wenn es klar Sprache ist und nicht Jarvis' eigener
                            # vorgelesener Satz.
                            strong = tail_peak >= max(base * 2.0,
                                                      noise_floor * 4.0)
                            echo_like = bool(
                                snippet and self._spoken_text
                                and speech_overlap(
                                    snippet, self._spoken_text) >= 0.8)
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
                                if (strong and not question_like
                                        and len(words) >= 2):
                                    log.info(
                                        "Barge-In: Zwischenrede erkannt: %s",
                                        snippet[:70])
                                    interrupted = True
                                    break

                # Direkt nach dem Start ist noch kein frisches Audio da:
                # ein Treffer waere hier fast immer ein Rest der Frage.
                if wake_trigger and elapsed > 0.35:
                    log.info("Barge-In: Wake-Wort waehrend Ausgabe "
                             "(peak %.2f, rms %.3f)", peak_score, rms)
                    interrupted = True
                    break
                if loud_frames >= BARGE_IN_FRAMES:
                    log.info("Barge-In: Sprach-Burst (rms %.3f > echo_max %.3f)",
                             rms, echo_max)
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
        deadline = time.monotonic() + 4.0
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

    def _run_classic(self) -> None:
        """Dauermodus: jedes Mikrofon-Ereignis wird transkribiert und geprueft."""
        log.info("Sprachsteuerung im Dauermodus (ohne Wake-Word)")
        log.info("Sprachsteuerung gestartet (Modus: %s, Wake-Word: %s)",
                 "einmalig" if self._once_mode else "dauerhaft",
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
                if self._once_mode:
                    break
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
        if self._once_mode or not wake_enabled:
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
    def _capture_command(self, gate):
        """Nimmt den Befehl auf - bevorzugt direkt aus dem Gate-Audiostream.

        Das Gate hoert bereits auf genau dem Mikrofon, das das Wake-Word
        erkannt hat. Ein zweiter Stream auf demselben Geraet (WDM-KS) liefert
        oft nur Stille, deshalb wird hier derselbe Audiostream weiterbenutzt.
        """
        if getattr(gate, "has_stream", lambda: False)():
            return self._capture_from_gate(gate, FOLLOWUP_WINDOW_SECONDS)
        gate.pause()
        try:
            return self._safe_capture(FOLLOWUP_WINDOW_SECONDS)
        finally:
            if self._enabled:
                gate.resume()

    def _capture_from_gate(self, gate, speech_window: Optional[float] = None):
        """VAD-Aufnahme auf den 16-kHz-Frames des Wake-Gates."""
        frames = []
        had_voice = False
        # Vorlauf: bereits gepufferte Frames enthalten den Befehlsbeginn.
        while len(frames) < 12:
            frame = gate.read_frame(timeout=0.02)
            if frame is None:
                break
            frames.append(frame)
            pre_rms = float(np.sqrt(np.mean(
                (frame.astype(np.float32) / 32768.0) ** 2)))
            if pre_rms > 0.002:
                had_voice = True

        self.state_changed.emit("listening")
        tolerance = self._pause_tolerance()
        # Vorher 15 s: laengere Aeusserungen (Vortrag, Gesang, Liedtexte) wurden
        # mitten im Satz abgeschnitten - Jarvis hoerte nur den Anfang. Jetzt
        # 2 Minuten; beendet wird weiterhin nach der Ruhezeit.
        max_seconds = 120.0
        started = time.monotonic()
        last_voice = started
        # Selbstregelnde Sprachschwelle. Frueher galt das MINIMUM der
        # letzten ~3 s als Grundrauschen; ein einzelnes zufaellig stilles
        # Frame zog die Schwelle unter das Raumrauschen. Dann galt jedes
        # Luefterrauschen als Sprache, die Aufnahme lief bis zum 20-s-Limit
        # und Jarvis wirkte, als wuerde er 20 s auf Stille warten.
        # Jetzt: 25%-Perzentil als Rauschen, absoluter Boden und - sobald
        # Sprache erkannt wurde - eine Schwelle relativ zum Sprachpegel.
        recent: "deque[float]" = deque(maxlen=40)
        speech_level = 0.0

        while self._enabled:
            frame = gate.read_frame(timeout=0.1)
            now = time.monotonic()
            if frame is not None:
                frames.append(frame)
                rms = float(np.sqrt(np.mean(
                    (frame.astype(np.float32) / 32768.0) ** 2)))
                recent.append(rms)
                ordered = sorted(recent)
                noise = (ordered[len(ordered) // 4]
                         if len(ordered) >= 8 else 0.0008)
                threshold = max(0.0015, noise * 2.0)
                if speech_level > 0.0:
                    # Nach dem ersten Sprachframe muss der Pegel deutlich
                    # unter das erreichte Sprachniveau fallen. Damit endet
                    # die Aufnahme auch bei gleichmaessigem Raumrauschen.
                    threshold = max(threshold, speech_level * 0.2)
                self._level = min(1.0, rms / max(threshold * 6.0, 0.0008))
                self.level_updated.emit(rms)
                if rms > threshold:
                    last_voice = now
                    had_voice = True
                    speech_level = max(speech_level, rms)
            # Erst stoppen, wenn wirklich Ruhe ist - nie mitten im Satz.
            if now - last_voice >= tolerance and now - started > 1.0:
                break
            if now - started >= max_seconds:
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
        log.info("Aufnahme (Gate): %.1f s Audio", audio.size / SAMPLE_RATE)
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
            self.level_updated.emit(level)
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
            self.level_updated.emit(level)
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
        finally:
            self.info_message.emit("")
        return text
