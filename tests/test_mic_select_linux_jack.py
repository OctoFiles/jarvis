"""Tests fuer Mikrofonauswahl unter Linux: virtuelle JACK-Knoten duerfen\nnicht als Mikrofon gewaehlt werden; PipeWire/default wird bevorzugt."""
from __future__ import annotations

import os
import sys
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

from jarvis.voice import mic_select
from jarvis.voice.wake_gate import WakeWordGate


class _FakeSD(types.SimpleNamespace):
    pass


def _fake_sounddevice(monkeypatch):
    devices = [
        {"name": "HD-Audio Generic: ALC892 Analog (hw:2,0)", "max_input_channels": 2,
         "default_samplerate": 44100.0, "hostapi": 0},
        {"name": "pipewire", "max_input_channels": 128,
         "default_samplerate": 44100.0, "hostapi": 0},
        {"name": "default", "max_input_channels": 128,
         "default_samplerate": 44100.0, "hostapi": 0},
        {"name": "Fresh 'n Rebel 3AGH301 Analog Stereo", "max_input_channels": 2,
         "default_samplerate": 48000.0, "hostapi": 1},
        {"name": "VLC media player (LibVLC 3.0.20)", "max_input_channels": 2,
         "default_samplerate": 48000.0, "hostapi": 1},
        {"name": "alsa_output.speaker.monitor", "max_input_channels": 2,
         "default_samplerate": 48000.0, "hostapi": 0},
    ]
    hostapis = [{"name": "ALSA"}, {"name": "JACK Audio Connection Kit"}]
    fake = _FakeSD(query_devices=lambda: devices, query_hostapis=lambda: hostapis)
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    return devices


def test_input_devices_skips_jack_virtual_nodes(monkeypatch):
    _fake_sounddevice(monkeypatch)
    names = [d["name"] for d in mic_select.input_devices()]
    assert "pipewire" in names and "default" in names
    assert "Fresh 'n Rebel 3AGH301 Analog Stereo" not in names
    assert "VLC media player (LibVLC 3.0.20)" not in names
    # Mit include_jack bleiben sie sichtbar (Diagnose).
    all_names = [d["name"] for d in mic_select.input_devices(include_jack=True)]
    assert "Fresh 'n Rebel 3AGH301 Analog Stereo" in all_names


def test_resolve_index_ignores_saved_jack_name(monkeypatch):
    _fake_sounddevice(monkeypatch)
    assert mic_select.resolve_index(
        "Fresh 'n Rebel 3AGH301 Analog Stereo", -1) is None
    assert mic_select.resolve_index("pipewire", -1) is not None


def test_wake_gate_candidates_prefer_pipewire_or_default(monkeypatch):
    _fake_sounddevice(monkeypatch)
    gate = object.__new__(WakeWordGate)
    gate.device = None
    gate.device_name = "Fresh 'n Rebel 3AGH301 Analog Stereo"
    candidates = gate._candidates()
    assert candidates
    first = candidates[0]["name"]
    assert first in ("pipewire", "default"), candidates[:3]
    # Loopback-Geraete stehen hinten.
    assert not candidates[0]["loopback"]
    assert all(not c["loopback"] for c in candidates[:-1])


if __name__ == "__main__":
    import pytest

    raise SystemExit(pytest.main([__file__, "-q"]))
