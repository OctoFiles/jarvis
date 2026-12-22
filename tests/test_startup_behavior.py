"""Fokussierte Tests fuer Start-/Preload-Verhalten des Hauptfensters.

Kein QApplication, kein Port, kein Netz: nur die reinen Helfer und
Methoden, die fuer API-/Cloud-STT-Erkennung und das lokale Vorladen
zustandig sind.
"""
from __future__ import annotations

import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

from jarvis.gui import main_window as mw  # noqa: E402
from jarvis.gui.main_window import MainWindow, _cloud_stt_active  # noqa: E402


class _SilentLog:
    def __getattr__(self, _name):
        return lambda *args, **kwargs: None


class _Settings:
    def __init__(self, **overrides):
        self.llm_mode = "api"
        self.api_key = "test-key"
        self.api_base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
        self.stt_engine = "auto"
        self.stt_model = "gemini-3.5-flash-lite"
        self.wake_word_enabled = False
        self.saved = 0
        for key, value in overrides.items():
            setattr(self, key, value)

    @property
    def is_local_mode(self) -> bool:
        return self.llm_mode == "local"

    def save(self) -> None:
        self.saved += 1


@pytest.fixture(autouse=True)
def _silent_logger(monkeypatch):
    # Tests duerfen nicht in das echte Jarvis-Log schreiben.
    monkeypatch.setattr(mw, "log", _SilentLog())


def test_cloud_stt_detection_matrix():
    assert _cloud_stt_active(_Settings()) is True
    assert _cloud_stt_active(_Settings(llm_mode="local")) is False
    assert _cloud_stt_active(_Settings(api_key="")) is False
    assert _cloud_stt_active(_Settings(stt_engine="local")) is False
    assert _cloud_stt_active(_Settings(stt_engine="whisper")) is False
    assert _cloud_stt_active(_Settings(api_base_url="https://api.openai.com/v1")) is False
    assert _cloud_stt_active(_Settings(stt_engine="gemini")) is True


def test_prewarm_local_does_nothing_in_api_mode(monkeypatch):
    called = []
    monkeypatch.setattr(mw, "get_local_server", lambda s: called.append(s))
    fake = SimpleNamespace(settings=_Settings(llm_mode="api"))
    MainWindow._prewarm_local(fake, "Webseite")
    assert called == []
    assert not hasattr(fake, "_prewarm_ts")


def test_prewarm_local_stops_server_when_switching_to_api_midload(monkeypatch):
    events: list[str] = []
    settings = _Settings(llm_mode="local")
    fake = SimpleNamespace(settings=settings, _prewarm_ts=0.0)

    class _Server:
        def is_running(self):
            return False

        def ensure_ready(self):
            events.append("ensure")
            # Waehrend des Ladens schaltet der Nutzer auf API um.
            settings.llm_mode = "api"

    class _ImmediateThread:
        def __init__(self, target, daemon=True, name=""):
            self._target = target

        def start(self):
            self._target()

    monkeypatch.setattr(mw, "get_local_server", lambda s: _Server())
    monkeypatch.setattr(mw, "stop_local_server", lambda: events.append("stop"))
    monkeypatch.setattr(mw, "threading", SimpleNamespace(Thread=_ImmediateThread))

    MainWindow._prewarm_local(fake, "Wake-Word")
    assert events == ["ensure", "stop"]


def test_prewarm_local_aborts_worker_when_api_mode_is_active(monkeypatch):
    events: list[str] = []
    settings = _Settings(llm_mode="local")
    fake = SimpleNamespace(settings=settings, _prewarm_ts=0.0)

    class _Server:
        def is_running(self):
            return False

        def ensure_ready(self):
            events.append("ensure")

    class _ImmediateThread:
        def __init__(self, target, daemon=True, name=""):
            self._target = target

        def start(self):
            # Zwischen Start des Threads und dem Worker auf API wechseln.
            settings.llm_mode = "api"
            self._target()

    monkeypatch.setattr(mw, "get_local_server", lambda s: _Server())
    monkeypatch.setattr(mw, "stop_local_server", lambda: events.append("stop"))
    monkeypatch.setattr(mw, "threading", SimpleNamespace(Thread=_ImmediateThread))

    MainWindow._prewarm_local(fake, "Eingabe")
    assert events == []


def test_warmup_stt_skips_when_cloud_stt_active():
    transcriber = SimpleNamespace(ensure_loaded=lambda: (_ for _ in ()).throw(
        AssertionError("Whisper darf bei Cloud-STT nicht vorgeladen werden")))
    fake = SimpleNamespace(
        settings=_Settings(wake_word_enabled=False),
        transcriber=transcriber,
        _cloud_stt_active=lambda: True,
    )
    MainWindow._warmup_stt(fake)  # darf nicht werfen


def test_warmup_stt_still_preloads_without_cloud_stt():
    calls = []
    transcriber = SimpleNamespace(
        ensure_loaded=lambda: calls.append("load"),
        model_size="small", device="cpu",
    )
    fake = SimpleNamespace(
        settings=_Settings(llm_mode="local", wake_word_enabled=False),
        transcriber=transcriber,
        _cloud_stt_active=lambda: False,
    )
    MainWindow._warmup_stt(fake)
    assert calls == ["load"]


def test_wake_preload_guard_dynamic_and_idempotent():
    class _Voice:
        def __init__(self):
            self.calls = 0

        def _warm_verify_model(self):
            self.calls += 1

    settings = _Settings(llm_mode="api")
    fake = SimpleNamespace(settings=settings, voice=_Voice())
    fake._cloud_stt_active = lambda: _cloud_stt_active(fake.settings)

    MainWindow._install_cloud_stt_preload_guard(fake)
    MainWindow._install_cloud_stt_preload_guard(fake)  # idempotent
    fake.voice._warm_verify_model()
    assert fake.voice.calls == 0

    # Lokaler Modus / lokales Whisper: Wake-Pruefung darf wieder vorladen.
    settings.stt_engine = "local"
    fake.voice._warm_verify_model()
    assert fake.voice.calls == 1


def test_stt_cloud_config_updates_with_mode_switch():
    transcriber = SimpleNamespace(
        cloud_api_key="", cloud_base_url="", cloud_model="", stt_engine="local")
    settings = _Settings(llm_mode="local")
    fake = SimpleNamespace(settings=settings, transcriber=transcriber)
    fake._stt_cloud_kwargs = lambda: MainWindow._stt_cloud_kwargs(fake)
    MainWindow._apply_stt_cloud_config(fake)
    assert transcriber.cloud_api_key == ""
    assert transcriber.cloud_base_url == ""

    settings.llm_mode = "api"
    MainWindow._apply_stt_cloud_config(fake)
    assert transcriber.cloud_api_key == "test-key"
    assert "generativelanguage.googleapis.com" in transcriber.cloud_base_url
    assert transcriber.cloud_model == "gemini-3.5-flash-lite"
    assert transcriber.stt_engine == "auto"


def test_set_llm_mode_api_stops_server_resets_prewarm_and_updates_stt(monkeypatch):
    stopped = []
    monkeypatch.setattr(mw, "stop_local_server", lambda: stopped.append(True))
    transcriber = SimpleNamespace(
        cloud_api_key="", cloud_base_url="", cloud_model="", stt_engine="auto")
    settings = _Settings(llm_mode="local")
    fake = SimpleNamespace(
        settings=settings,
        transcriber=transcriber,
        _prewarm_ts=123.0,
    )
    fake._stt_cloud_kwargs = lambda: MainWindow._stt_cloud_kwargs(fake)
    fake._apply_new_client = lambda: None
    fake._sync_mode_actions = lambda: None
    fake.run_connection_check = lambda: None
    fake._apply_stt_cloud_config = lambda: MainWindow._apply_stt_cloud_config(fake)

    MainWindow._set_llm_mode(fake, "api", announce=False)
    assert settings.llm_mode == "api"
    assert settings.saved == 1
    assert stopped == [True]
    assert fake._prewarm_ts == 0.0
    assert transcriber.cloud_api_key == "test-key"
