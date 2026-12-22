"""Tests fuer Cloud-STT, Fallback und Ressourcen-Verhalten des Transcribers."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from jarvis.voice import cloud_stt, stt
from jarvis.voice.stt import Transcriber, TranscriberError

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/openai"


class _SilentLog:
    """Verhindert, dass Tests ins echte Jarvis-Log schreiben."""

    def __getattr__(self, _name):
        def _noop(*_args, **_kwargs):
            return None
        return _noop


class _FakeModel:
    def __init__(self, text: str = "lokal"):
        self.text = text
        self.calls: list = []

    def transcribe(self, source, **kwargs):
        self.calls.append(kwargs)
        return iter([SimpleNamespace(text=f" {self.text} ")]), SimpleNamespace(language="de")


def _tone():
    t = np.arange(stt.SAMPLE_RATE, dtype=np.float32) / stt.SAMPLE_RATE
    return (0.2 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


@pytest.fixture(autouse=True)
def _silent_logs(monkeypatch):
    monkeypatch.setattr(stt, "log", _SilentLog())
    monkeypatch.setattr(cloud_stt, "log", _SilentLog())


def test_cloud_enabled_auto_and_modes():
    assert Transcriber(cloud_api_key="key", stt_engine="auto",
                       cloud_base_url=GEMINI_BASE)._cloud_enabled() is True
    assert Transcriber(cloud_api_key="key", stt_engine="auto",
                       cloud_base_url="https://api.openai.com/v1")._cloud_enabled() is False
    assert Transcriber(cloud_api_key="", stt_engine="gemini",
                       cloud_base_url=GEMINI_BASE)._cloud_enabled() is False
    for engine in ("local", "whisper", "off"):
        assert Transcriber(cloud_api_key="key", stt_engine=engine,
                           cloud_base_url=GEMINI_BASE)._cloud_enabled() is False
    for engine in ("gemini", "cloud", "api"):
        assert Transcriber(cloud_api_key="key", stt_engine=engine)._cloud_enabled() is True


def test_cloud_timeout_is_clamped():
    assert Transcriber(cloud_timeout=7.5).cloud_timeout == 7.5
    assert Transcriber(cloud_timeout=0).cloud_timeout == 1.0
    assert Transcriber(cloud_timeout="kaputt").cloud_timeout == stt._DEFAULT_CLOUD_TIMEOUT


def test_heavy_size_detection():
    assert stt._is_heavy_whisper_size("large-v3-turbo")
    assert stt._is_heavy_whisper_size("medium")
    assert stt._is_heavy_whisper_size("Systran/faster-whisper-large-v3")
    assert not stt._is_heavy_whisper_size("small")
    assert not stt._is_heavy_whisper_size("base")


def test_silence_skips_cloud_call(monkeypatch):
    t = Transcriber(cloud_api_key="key", stt_engine="auto", cloud_base_url=GEMINI_BASE)
    monkeypatch.setattr(cloud_stt, "transcribe_wav",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("Stille darf nicht an Gemini gehen")))
    assert t.transcribe(np.zeros(stt.SAMPLE_RATE, dtype=np.float32)) == ""
    assert t.is_loaded is False


def test_cloud_transcription_preferred_and_uses_timeout(monkeypatch):
    t = Transcriber(model_size="small", device="cpu", compute_type="int8",
                    cloud_api_key="key", stt_engine="auto",
                    cloud_base_url=GEMINI_BASE, cloud_timeout=7.5)
    seen = {}
    monkeypatch.setattr(cloud_stt, "wav_bytes_from_pcm", lambda audio, sr: b"RIFF")
    monkeypatch.setattr(
        cloud_stt, "transcribe_wav",
        lambda wav, key, model="", language="de", timeout=120.0: (
            seen.update(wav=wav, key=key, model=model,
                        language=language, timeout=timeout) or "Hallo Chef"
        ),
    )

    def fail_local(*_args, **_kwargs):
        raise AssertionError("lokales Whisper darf bei Cloud-Erfolg nicht laden")

    monkeypatch.setattr(t, "_ensure_local_loaded", fail_local)
    monkeypatch.setattr(t, "_ensure_quick_loaded", fail_local)

    out = t.transcribe(_tone(), language="de")
    assert out == "Hallo Chef"
    assert seen == {
        "wav": b"RIFF", "key": "key", "model": "gemini-3.5-flash-lite",
        "language": "de", "timeout": 7.5,
    }
    assert t.is_loaded is False


def test_quick_check_uses_cached_light_model_in_cloud_mode(monkeypatch):
    t = Transcriber(model_size="large-v3-turbo", device="cuda", compute_type="float16",
                    cloud_api_key="key", stt_engine="auto", cloud_base_url=GEMINI_BASE)
    fake = _FakeModel("stop")
    loads = []

    def fake_load(size, device, compute, allow_downloads, notify):
        loads.append((size, device, compute, allow_downloads))
        return fake, device, compute

    monkeypatch.setattr(t, "_load_whisper_model", fake_load)
    monkeypatch.setattr(stt, "has_cached_whisper_model", lambda size: size == "small")
    monkeypatch.setattr(t, "_cloud_text", lambda *_a: (_ for _ in ()).throw(
        AssertionError("quick=True darf nicht in die Cloud")))

    out = t.transcribe(_tone(), quick=True)
    assert out == "stop"
    assert loads == [("small", "cpu", "int8", False)]
    assert t._model is None and t._quick_model is fake
    assert t.is_loaded is True
    assert fake.calls and fake.calls[0]["beam_size"] == 1
    assert t.unload() is True
    assert t.is_loaded is False and t._quick_model is None
    assert t.unload() is False


def test_quick_check_never_downloads_missing_model(monkeypatch):
    t = Transcriber(model_size="large-v3-turbo", device="cuda", compute_type="float16",
                    allow_downloads=True, cloud_api_key="key", stt_engine="auto",
                    cloud_base_url=GEMINI_BASE)
    monkeypatch.setattr(stt, "has_cached_whisper_model", lambda size: False)
    called = []
    monkeypatch.setattr(t, "_load_whisper_model", lambda *a, **k: called.append(1))
    with pytest.raises(TranscriberError):
        t.transcribe(_tone(), quick=True)
    assert called == []

    t_local = Transcriber(model_size="small", device="cpu", allow_downloads=True,
                          stt_engine="local")
    seen_download_flags = []

    def fake_load(size, device, compute, allow_downloads, notify):
        seen_download_flags.append(allow_downloads)
        raise TranscriberError("nicht im Cache")

    monkeypatch.setattr(t_local, "_load_whisper_model", fake_load)
    with pytest.raises(TranscriberError):
        t_local._ensure_quick_loaded()
    assert seen_download_flags == [False]


def test_ensure_loaded_skips_local_preload_in_cloud_mode(monkeypatch):
    t = Transcriber(model_size="large-v3-turbo", allow_downloads=True,
                    cloud_api_key="key", stt_engine="auto", cloud_base_url=GEMINI_BASE)
    calls = []
    monkeypatch.setattr(t, "_load_whisper_model",
                        lambda *a, **k: calls.append(a) or (object(), "cuda", "float16"))
    t.ensure_loaded()
    assert calls == []
    assert t._model is None and t.is_loaded is False

    t_local = Transcriber(model_size="small", device="cpu", compute_type="int8",
                          stt_engine="local")
    fake_model = object()
    monkeypatch.setattr(t_local, "_load_whisper_model",
                        lambda *a, **k: (fake_model, "cpu", "int8"))
    t_local.ensure_loaded()
    assert t_local._model is fake_model
    assert t_local.is_loaded is True
    assert t_local.unload() is True
    assert t_local.is_loaded is False


def test_cloud_failure_falls_back_to_local_without_download(monkeypatch):
    t = Transcriber(model_size="small", device="cpu", compute_type="int8",
                    allow_downloads=True, cloud_api_key="key", stt_engine="auto",
                    cloud_base_url=GEMINI_BASE)
    monkeypatch.setattr(cloud_stt, "wav_bytes_from_pcm", lambda audio, sr: b"RIFF")
    monkeypatch.setattr(cloud_stt, "transcribe_wav",
                        lambda *a, **k: (_ for _ in ()).throw(
                            cloud_stt.CloudSTTError("HTTP 429: quota")))
    fake = _FakeModel("lokal")
    load_calls = []

    def fake_load(size, device, compute, allow_downloads, notify):
        load_calls.append((size, device, compute, allow_downloads))
        return fake, "cpu", "int8"

    monkeypatch.setattr(t, "_load_whisper_model", fake_load)
    out = t.transcribe(_tone(), language="de")
    assert out == "lokal"
    assert load_calls == [("small", "cpu", "int8", False)]
    assert t.is_loaded is True


def test_cloud_failure_reports_both_errors_when_local_unavailable(monkeypatch):
    t = Transcriber(cloud_api_key="key", stt_engine="auto", cloud_base_url=GEMINI_BASE)
    monkeypatch.setattr(cloud_stt, "wav_bytes_from_pcm", lambda audio, sr: b"RIFF")
    monkeypatch.setattr(cloud_stt, "transcribe_wav",
                        lambda *a, **k: (_ for _ in ()).throw(
                            cloud_stt.CloudSTTError("Gemini kaputt")))
    monkeypatch.setattr(t, "_load_whisper_model",
                        lambda *a, **k: (_ for _ in ()).throw(
                            TranscriberError("nicht im Cache")))
    with pytest.raises(TranscriberError) as info:
        t.transcribe(_tone())
    assert "Gemini kaputt" in str(info.value)
    assert "nicht im Cache" in str(info.value)


def test_transcribe_file_removes_temp_wav_on_cloud_success(monkeypatch, tmp_path):
    src = tmp_path / "aufnahme.webm"
    src.write_bytes(b"fake-audio")
    temp_wav = tmp_path / "konvertiert.wav"
    temp_wav.write_bytes(b"RIFFwav")
    monkeypatch.setattr(Transcriber, "_to_wav", staticmethod(lambda path: str(temp_wav)))
    monkeypatch.setattr(cloud_stt, "read_wav_bytes", lambda path: b"RIFFwav")
    t = Transcriber(cloud_api_key="key", stt_engine="auto", cloud_base_url=GEMINI_BASE)
    t._cloud_text = lambda wav, lang: "Datei OK"
    assert t.transcribe_file(str(src)) == "Datei OK"
    assert not temp_wav.exists()
    assert src.exists()


def test_transcribe_file_removes_temp_wav_on_cloud_fallback(monkeypatch, tmp_path):
    src = tmp_path / "aufnahme.webm"
    src.write_bytes(b"fake-audio")
    temp_wav = tmp_path / "konvertiert.wav"
    temp_wav.write_bytes(b"RIFFwav")
    monkeypatch.setattr(Transcriber, "_to_wav", staticmethod(lambda path: str(temp_wav)))
    monkeypatch.setattr(cloud_stt, "read_wav_bytes", lambda path: b"RIFFwav")
    monkeypatch.setattr(cloud_stt, "transcribe_wav",
                        lambda *a, **k: (_ for _ in ()).throw(
                            cloud_stt.CloudSTTError("offline")))
    t = Transcriber(cloud_api_key="key", stt_engine="auto", cloud_base_url=GEMINI_BASE)
    fake = _FakeModel("lokal")
    monkeypatch.setattr(t, "_load_whisper_model", lambda *a, **k: (fake, "cpu", "int8"))
    assert t.transcribe_file(str(src)) == "lokal"
    assert not temp_wav.exists()
    assert src.exists()


def test_cloud_stt_uses_fast_fallbacks_and_total_deadline(monkeypatch):
    calls = []
    clock = [100.0]
    monkeypatch.setattr(cloud_stt.time, "monotonic", lambda: clock[0])

    def fake_once(wav, key, name, language, timeout):
        calls.append((name, timeout))
        clock[0] += 6.0
        raise cloud_stt.CloudSTTError("HTTP 503: high demand")

    monkeypatch.setattr(cloud_stt, "_transcribe_once", fake_once)
    with pytest.raises(cloud_stt.CloudSTTError):
        cloud_stt.transcribe_wav(b"RIFF", "key", model="gemini-3.5-flash-lite", timeout=10.0)
    assert [c[0] for c in calls] == ["gemini-3.5-flash-lite", cloud_stt.FALLBACK_MODELS[0]]
    assert calls[0][1] == pytest.approx(10.0)
    assert calls[1][1] == pytest.approx(4.0)
    assert "gemini-3.8-flash" not in cloud_stt.FALLBACK_MODELS


def test_cloud_stt_tries_next_model_on_model_error(monkeypatch):
    seen = []

    def fake_once(wav, key, name, language, timeout):
        seen.append(name)
        if len(seen) == 1:
            raise cloud_stt.CloudSTTError("HTTP 404: model not found")
        return "Text"

    monkeypatch.setattr(cloud_stt, "_transcribe_once", fake_once)
    assert cloud_stt.transcribe_wav(b"RIFF", "key", model="kaputt",
                                    language="de", timeout=10.0) == "Text"
    assert seen == ["kaputt", cloud_stt.FALLBACK_MODELS[0]]
