"""Prueft, wann eine Sprachaeusserung als beendet gilt.

Hintergrund: Mit 1,2 s Pause wurde mitten im Satz abgeschnitten ("ich
moechte ... aeh ... die Datei oeffnen" -> nur der erste Teil kam an).
Der Mitschnitt darf eine kurze Pause ueberbruecken und erst nach der
eingestellten Ruhezeit enden.

Zusaetzlich: Whisper darf auf Stille keinen Stop-Befehl halluzinieren und
damit Jarvis' Antwort grundlos abschalten.

    venv\\Scripts\\python.exe tests/test_voice_pause.py
"""
from __future__ import annotations

import os
import sys
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np

from jarvis.voice import controller as ctrl
from jarvis.voice.recorder import BLOCK_SIZE, SAMPLE_RATE


def _settings(**overrides):
    class S:
        silence_after_speech = 2.6
        mic_device_index = -1
        stt_language = "de"
        wake_word = "jarvis"
        wake_word_enabled = True

    for key, value in overrides.items():
        setattr(S, key, value)
    return S()


def _controller(settings):
    return ctrl.VoiceController(settings, transcriber=None)


class FakeRecorder:
    """Spielt ein Pegel-Skript ab: (Pegel, Anzahl Bloecke)."""

    def __init__(self, script):
        self._levels = []
        for level, count in script:
            self._levels.extend([level] * count)
        self._index = 0
        self.stopped = False
        self.aborted = False

    def start(self):
        pass

    @property
    def level_count(self):
        return self._index

    def read_level(self):
        level = self._levels[min(self._index, len(self._levels) - 1)]
        self._index += 1
        return level

    def noise_floor(self):
        return 0.002

    def stop(self):
        self.stopped = True
        return np.full(self._index * BLOCK_SIZE, 0.05, dtype=np.float32)

    def abort(self):
        self.aborted = True


SPEECH = 0.12
QUIET = 0.001
CALIB = (QUIET, 15)          # ~1 s Kalibrierung


def test_short_pause_is_bridged():
    """1,8 s Pause (< Grenze 2,6 s) darf die Aufnahme NICHT beenden."""
    recorder = FakeRecorder([
        CALIB,
        (SPEECH, 20),            # 1,3 s sprechen
        (QUIET, 36),             # 1,8 s Pause mitten im Satz
        (SPEECH, 20),            # weiterreden
        (QUIET, 60),             # 3,0 s Pause -> jetzt ist Schluss
    ])
    voice = _controller(_settings())
    voice._enabled = True
    with mock.patch.object(ctrl, "AudioRecorder", lambda device=None: recorder), \
            mock.patch.object(ctrl.time, "sleep", lambda _s: None):
        status, audio = voice._capture()
    assert status == "ok", status
    seconds = audio.size / SAMPLE_RATE
    # Bis einschliesslich des zweiten Sprachblocks muss alles drin sein.
    assert seconds > 3.0, f"Aufnahme zu kurz: {seconds:.1f} s"


def test_long_pause_ends_capture():
    """Nach der eingestellten Ruhezeit endet die Aufnahme."""
    recorder = FakeRecorder([
        CALIB,
        (SPEECH, 20),
        (QUIET, 80),
    ])
    voice = _controller(_settings(silence_after_speech=1.0))
    voice._enabled = True
    with mock.patch.object(ctrl, "AudioRecorder", lambda device=None: recorder), \
            mock.patch.object(ctrl.time, "sleep", lambda _s: None):
        status, audio = voice._capture()
    assert status == "ok", status
    # Die Aufnahme endet nach ~1 s Pause, nicht erst nach allen 80 Bloecken.
    gelesen = recorder.level_count
    assert 18 <= gelesen - 35 <= 24, f"{gelesen - 35} Stille-Bloecke"
    assert 3.0 < audio.size / SAMPLE_RATE < 4.2, audio.size / SAMPLE_RATE


class FakeStreamGate:
    """Gate-Stream mit festen Pegeln fuer die VAD-Aufnahme."""

    def __init__(self, levels):
        self.frames = [
            np.full(1280, int(level * 32768), dtype=np.int16)
            for level in levels
        ]

    def read_frame(self, timeout=0.1):
        return self.frames.pop(0) if self.frames else None


class FakeGate:
    """Minimaler Ersatz fuer das Hotword-Gate (nur die Barge-In-Schnittstelle)."""

    def __init__(self, on_read=None):
        self.frames = [np.zeros(1280, dtype=np.int16) for _ in range(5)]
        self.cleared = False
        self.cleared_before_read = None
        self._on_read = on_read

    def score_frame(self, frame):
        return 0.0

    def clear_queue(self):
        self.cleared = True
        self.frames = []

    def read_frame(self, timeout=0.05):
        if self.cleared_before_read is None:
            self.cleared_before_read = self.cleared
        if self._on_read is not None:
            self._on_read()
        return self.frames.pop(0) if self.frames else None


def test_barge_in_starts_with_empty_queue():
    """Alte Frames der gerade gesprochenen Frage duerfen keinen Barge-In ausloesen.

    Sonst bewertet openWakeWord beim Start des Antwort-Fensters sofort die
    gepufferten Frames, meldet ein Wake-Wort und die GUI bricht die eben
    gestartete Anfrage ab - Jarvis antwortet dann nie.
    """
    voice = _controller(_settings())
    voice._enabled = True
    gate = FakeGate(on_read=voice.answer_done_event.set)
    interrupts = []
    voice.interrupt_triggered.connect(lambda: interrupts.append(1))
    with mock.patch.object(ctrl.time, "sleep", lambda _s: None):
        interrupted = voice._wait_for_answer_done(gate)
    assert gate.cleared_before_read is True, "Queue wurde nicht vor dem Lesen geleert"
    assert not interrupted, "ohne frisches Audio darf nicht unterbrochen werden"
    assert not interrupts


def _fake_clock():
    clock = [0.0]

    def tick():
        clock[0] += 0.1
        return clock[0]

    return tick


def test_gate_capture_ends_after_speech():
    """Die Gate-Aufnahme endet nach der Sprache, nicht erst beim Limit."""
    levels = [0.0005] * 24 + [0.08] * 20 + [0.0005] * 40
    voice = _controller(_settings(silence_after_speech=1.0))
    voice._enabled = True
    with mock.patch.object(ctrl.time, "monotonic", side_effect=_fake_clock()):
        status, audio = voice._capture_from_gate(FakeStreamGate(levels))
    assert status == "ok", status
    assert voice.last_capture_end_reason in ("Ruhe", "Sprachspitze"), \
        voice.last_capture_end_reason
    seconds = audio.size / SAMPLE_RATE
    assert 3.0 < seconds < 8.5, f"Aufnahme zu lang/zu kurz: {seconds:.1f} s"


def test_gate_short_pause_is_bridged():
    """Eine kurze Pause unter der Ruhezeit beendet die Gate-Aufnahme nicht."""
    levels = ([0.0005] * 24 + [0.08] * 20 + [0.0005] * 10
              + [0.08] * 20 + [0.0005] * 40)
    voice = _controller(_settings(silence_after_speech=2.6))
    voice._enabled = True
    with mock.patch.object(ctrl.time, "monotonic", side_effect=_fake_clock()):
        status, audio = voice._capture_from_gate(FakeStreamGate(levels))
    assert status == "ok", status
    seconds = audio.size / SAMPLE_RATE
    # Beide Sprachbloecke muessen enthalten sein (sonst wurde mitten im
    # Satz abgeschnitten).
    assert 5.5 < seconds < 9.5, f"Aufnahme zu kurz: {seconds:.1f} s"


def test_gate_capture_respects_hard_limit():
    """Eine Einzelaufnahme endet auch bei Dauer-Sprache nach dem harten Limit."""
    levels = [0.0005] * 24 + [0.08] * 200
    voice = _controller(_settings(silence_after_speech=2.6))
    voice._enabled = True
    with mock.patch.object(ctrl.time, "monotonic", side_effect=_fake_clock()):
        status, audio = voice._capture_from_gate(
            FakeStreamGate(levels), hard_limit=12.0)
    assert status == "ok", status
    assert voice.last_capture_end_reason == "Limit", \
        voice.last_capture_end_reason
    seconds = audio.size / SAMPLE_RATE
    assert seconds < 20.0, f"Einzelaufnahme lief zu lange: {seconds:.1f} s"


def test_hey_job_is_only_wake_word():
    """'Hey, Job.' ist eine Wake-Variante und kein Befehl ans Modell."""
    assert ctrl.contains_wake_word("Hey, Job.")
    assert ctrl.strip_wake_word("Hey, Job.") == ""
    assert ctrl.strip_wake_word("Hey, Job. Wie spaet ist es?") == \
        "Wie spaet ist es?"


def test_quiet_stop_is_ignored():
    """Ein leises, halluziniertes 'Stop' darf die Antwort nicht killen."""
    assert ctrl._is_quiet_stop("Stop.", np.zeros(16000, dtype=np.float32))
    assert not ctrl._is_quiet_stop(
        "Stop.", np.full(16000, 0.05, dtype=np.float32))
    assert not ctrl._is_quiet_stop(
        "das ist kein stopp", np.zeros(16000, dtype=np.float32))


def test_pause_tolerance_from_settings():
    assert _controller(_settings(silence_after_speech=3.4))._pause_tolerance() == 3.4
    # Unsinnige Werte fallen auf den Standard zurueck statt zu blockieren.
    assert _controller(_settings(silence_after_speech=0))._pause_tolerance() == 2.6
    assert _controller(_settings(silence_after_speech="abc"))._pause_tolerance() == 2.6
    assert _controller(_settings(silence_after_speech=99))._pause_tolerance() == 6.0
    assert _controller(_settings(silence_after_speech=0.1))._pause_tolerance() == 0.8
    # Nachlauf nach Barge-In bleibt kuerzer als eine normale Pause.
    assert _controller(_settings(silence_after_speech=4.0))._interrupt_tail() == 1.6


def test_whisper_barge_in_needs_real_speech():
    # Stille / nur Echo -> nie an Whisper geben.
    assert not ctrl.barge_in_whisper_ok(0.001, 0.001)
    assert not ctrl.barge_in_whisper_ok(0.02, 0.019)
    # Deutlich lauter als das Echo -> pruefen lassen.
    assert ctrl.barge_in_whisper_ok(0.08, 0.02)
    # Ohne Echo (Kopfhoerer) reicht normale Sprachlautstaerke.
    assert ctrl.barge_in_whisper_ok(0.05, 0.0)


def test_single_word_hallucination_is_ignored():
    # Genau die Faelle aus dem Log: auf Stille erfundene Ein-Wort-Befehle.
    assert not ctrl.looks_like_spoken_stop("Stop.")
    assert not ctrl.looks_like_spoken_stop("Verstöpft.")
    assert not ctrl.looks_like_spoken_stop("")
    # Echte Unterbrechungen bleiben erlaubt.
    assert ctrl.looks_like_spoken_stop("Jarvis, stopp")
    assert ctrl.looks_like_spoken_stop("hey jarvis hör auf")
    # Kein Stop-Befehl, wenn das Wort nicht am Anfang steht.
    assert not ctrl.looks_like_spoken_stop("das ist kein stopp")
    assert not ctrl.looks_like_spoken_stop("stopp")


def main() -> int:
    tests = [
        test_short_pause_is_bridged,
        test_long_pause_ends_capture,
        test_barge_in_starts_with_empty_queue,
        test_gate_capture_ends_after_speech,
        test_gate_short_pause_is_bridged,
        test_gate_capture_respects_hard_limit,
        test_hey_job_is_only_wake_word,
        test_quiet_stop_is_ignored,
        test_pause_tolerance_from_settings,
        test_whisper_barge_in_needs_real_speech,
        test_single_word_hallucination_is_ignored,
    ]
    fehler = 0
    for test in tests:
        try:
            test()
            print(f"  OK    {test.__name__}")
        except AssertionError as exc:
            fehler += 1
            print(f"  FEHLER {test.__name__}: {exc}")
    print("alle Tests bestanden" if not fehler else f"{fehler} Test(s) fehlgeschlagen")
    return 1 if fehler else 0


if __name__ == "__main__":
    raise SystemExit(main())
