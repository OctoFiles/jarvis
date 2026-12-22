"""Regressionstest fuer den Cooldown zwischen Antwort und \"Hoert zu\".

Geprueft wird ohne echtes Mikrofon/TTS:
  1. Die Gespraechs-Aufnahme endet bei gleichmaessigem Hintergrundrauschen
     (~0,06 RMS) nach kurzer Stille - nicht erst am 15-s-Limit.
  2. Ein Barge-In waehrend der Ausgabe schaltet den Zustand sofort auf
     \"listening\" und liefert den Nachlauf in wenigen Frames (nicht 15 s).
  3. Wird die Antwort fertig, waehrend der Nutzer schon spricht, meldet
     der Controller \"listening\" (nicht \"Bereit\").
  4. Das TTS-Ende setzt eine bereits gemeldete \"listening\"-Anzeige nicht
     auf \"standby\" zurueck.
  5. Die TTS-Engine laesst \"spricht\" bei gestreamten Saetzen aktiv, statt
     zwischen Saetzen kurz auf \"Bereit\" zu fallen.

Lauf:  venv-linux/bin/python tests/test_cooldown_fix.py
"""
from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

from jarvis.config.settings import Settings  # noqa: E402
from jarvis.voice.controller import VoiceController  # noqa: E402


class _FakeGate:
    """Liefert vorbereitete Frames (int16, 16 kHz) und zaehlt Zugriffe."""

    def __init__(self, frames):
        self.frames = list(frames)
        self.reads = 0

    def has_stream(self):
        return True

    def clear_queue(self):
        pass

    def score_frame(self, frame):
        return 0.0

    def ambient_rms(self):
        return 0.06

    def read_frame(self, timeout=0.08):
        if self.reads >= len(self.frames):
            if self.reads > 400:
                raise RuntimeError("FakeGate erschöpft - Schleife haengt")
            self.reads += 1
            return self.frames[-1]
        frame = self.frames[self.reads]
        self.reads += 1
        return frame


def _frame(rms: float, n: int = 1280) -> np.ndarray:
    """Sinuston mit exakt diesem RMS-Wert als int16-Frame (80 ms)."""
    t = np.arange(n, dtype=np.float32) / 16000.0
    wave = np.sin(2 * np.pi * 220.0 * t)
    return np.clip(wave * (rms * 32768.0 * np.sqrt(2.0)), -32768, 32767).astype(np.int16)


class _FakeTranscriber:
    def __init__(self, text="Vielen Dank."):
        self.text = text

    def transcribe(self, audio, language="de", quick=False):
        return self.text


def _make_controller() -> VoiceController:
    ctrl = VoiceController(Settings(), _FakeTranscriber())
    ctrl._enabled = True
    ctrl._call_noise = 0.06
    ctrl._transcriber = _FakeTranscriber("Vielen Dank.")
    ctrl._quick_stt_warned = True
    return ctrl


def test_capture_ends_after_silence_with_background_noise():
    """Hintergrundrauschen 0,06 + Sprache 0,25 -> Ende nach ~1,5 s, nicht 15 s."""
    noise = _frame(0.06)
    loud = _frame(0.25)
    frames = [noise] * 6 + [loud] * 8 + [noise] * 60
    gate = _FakeGate(frames)
    ctrl = _make_controller()
    states = []
    ctrl.state_changed.connect(states.append)
    started = time.monotonic()
    status, audio = ctrl._capture_call_utterance(gate, max_wait=5.0)
    elapsed = time.monotonic() - started
    assert status == "ok", status
    assert audio is not None and audio.size > 0
    assert "listening" in states, states
    # 14 Sprach-/Vorlaufframes + ~12 Stilleframes = deutlich unter 60 Frames.
    assert gate.reads < 60, f"zu viele Frames gelesen: {gate.reads}"
    assert elapsed < 2.0, f"zu langsam: {elapsed:.2f}s"
    print(f"  OK  Aufnahme endet nach {gate.reads} Frames ({elapsed:.3f}s)")


def test_barge_in_announces_listening_and_ends_fast():
    noise = _frame(0.06)
    onset = _frame(0.25)
    loud = _frame(0.50)
    frames = [onset] * 3 + [loud] * 10 + [noise] * 60
    gate = _FakeGate(frames)
    ctrl = _make_controller()
    ctrl.output_playing = True
    ctrl.suppress_input = True
    ctrl.answer_done_event.clear()
    states = []
    interrupts = []
    ctrl.state_changed.connect(states.append)
    ctrl.interrupt_triggered.connect(lambda: interrupts.append(True))
    started = time.monotonic()
    mode, audio = ctrl._wait_answer_with_barge(gate)
    elapsed = time.monotonic() - started
    assert interrupts, "Barge-In wurde nicht erkannt"
    assert mode == "interrupted", mode
    assert audio is not None and audio.size > 0
    assert states and states[0] == "listening", states
    assert gate.reads < 60, f"zu viele Frames gelesen: {gate.reads}"
    assert elapsed < 2.0, f"zu langsam: {elapsed:.2f}s"
    print(f"  OK  Barge-In endet nach {gate.reads} Frames ({elapsed:.3f}s), Zustand={states}")


def test_answer_done_during_followup_announces_listening():
    noise = _frame(0.06)
    onset = _frame(0.25)
    loud = _frame(0.50)
    frames = [onset] * 3 + [loud] * 10 + [noise] * 60
    gate = _FakeGate(frames)
    ctrl = _make_controller()
    ctrl.output_playing = True
    ctrl.suppress_input = True
    ctrl.answer_done_event.clear()
    states = []
    ctrl.state_changed.connect(states.append)
    # Nach 5 Frames (waehrend der Nutzer spricht) ist TTS/Antwort fertig.
    gate_orig = gate.read_frame
    counter = {"n": 0}

    def read_frame(timeout=0.08):
        counter["n"] += 1
        if counter["n"] >= 5:
            ctrl.output_playing = False
            ctrl.suppress_input = False
            ctrl.answer_done_event.set()
        return gate_orig(timeout)

    gate.read_frame = read_frame
    started = time.monotonic()
    mode, audio = ctrl._wait_answer_with_barge(gate)
    elapsed = time.monotonic() - started
    assert mode == "utterance", mode
    assert audio is not None and audio.size > 0
    assert "listening" in states, states
    assert elapsed < 2.0, f"zu langsam: {elapsed:.2f}s"
    print(f"  OK  Nachfrage nach Antwort: Zustand={states}, {elapsed:.3f}s")


def test_speaking_false_does_not_overwrite_listening():
    from jarvis.gui.main_window import MainWindow

    class _FakeVoice:
        output_playing = True
        suppress_input = True

        def clear_spoken_text(self):
            pass

        def is_listening(self):
            return True

    class _Win:
        _voice_state = "listening"
        _base_status = "Standby"
        _orb_flags = {"listening": True, "thinking": False, "speaking": True}
        voice = _FakeVoice()

        def __init__(self):
            self.signalled = 0

        def _voice_active(self):
            return self.voice.is_listening() or self.voice.output_playing

        def _set_status(self, text):
            pass

        def _update_orb_state(self):
            pass

        def _signal_answer_done(self):
            self.signalled += 1

    win = _Win()
    MainWindow._on_speaking_changed(win, False)
    assert win._voice_state == "listening", win._voice_state
    assert win.voice.suppress_input is False
    assert win.signalled == 1
    print("  OK  TTS-Ende ueberschreibt listening nicht mit standby")


def test_tts_keeps_speaking_across_queued_sentences():
    from jarvis.tts.engine import TTSEngine

    calls = []
    engine = TTSEngine(engine="piper", piper=object())
    engine._speaking.clear()

    def fake_synth(text):
        calls.append(text)
        time.sleep(0.15)

    engine._synthesize_and_play = fake_synth
    assert engine.speak("Erster Satz.") is True
    assert engine.speak("Zweiter Satz.") is True
    # Warten bis fertig
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if len(calls) >= 2 and not engine.is_speaking():
            break
        time.sleep(0.005)
    assert calls == ["Erster Satz.", "Zweiter Satz."], calls
    # Zwischen den Saetzen darf is_speaking nicht aus gehen: pruefen mit
    # einem zweiten Lauf, der den Zustand engmaschig abtastet.
    calls.clear()
    engine._speaking.clear()
    engine._synthesize_and_play = lambda text: (calls.append(text), time.sleep(0.15))
    engine.speak("A.")
    engine.speak("B.")
    seen_on = False
    went_off_early = False
    deadline = time.monotonic() + 3.0
    last = time.monotonic()
    while time.monotonic() < deadline:
        state = engine.is_speaking()
        if state:
            seen_on = True
        elif seen_on and len(calls) < 2:
            went_off_early = True
        if len(calls) >= 2 and not state:
            break
        last = time.monotonic()
        time.sleep(0.005)
    engine.shutdown()
    assert seen_on, "TTS wurde nie aktiv"
    assert not went_off_early, "spricht-Status fiel zwischen Saetzen kurz aus"
    print("  OK  TTS bleibt zwischen gestreamten Saetzen aktiv")


if __name__ == "__main__":
    print("Cooldown-Fix-Tests:")
    test_capture_ends_after_silence_with_background_noise()
    test_barge_in_announces_listening_and_ends_fast()
    test_answer_done_during_followup_announces_listening()
    test_speaking_false_does_not_overwrite_listening()
    test_tts_keeps_speaking_across_queued_sentences()
    print("ALL COOLDOWN FIX TESTS OK")
