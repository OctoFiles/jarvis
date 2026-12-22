"""Fokussierte Tests fuer Settings-Defaults, Validierung und Config-Robustheit.

Keine GUI, keine echten Jarvis-Daten: config_path() wird auf tmp_path umgebogen.
"""
from __future__ import annotations

import json

import pytest

from jarvis.config import settings as settings_mod
from jarvis.config.settings import (
    GOOGLE_DEFAULT_MODEL,
    Settings,
    normalize_api_base,
)


def _use_tmp_config(monkeypatch, tmp_path):
    cfg = tmp_path / "config.json"
    monkeypatch.setattr(settings_mod, "config_path", lambda: str(cfg))
    monkeypatch.delenv("JARVIS_NO_CONFIG_WRITE", raising=False)
    return cfg


def test_api_first_defaults_and_model_resolution():
    s = Settings()
    assert s.llm_mode == "api"
    assert s.is_local_mode is False
    assert s.base_url == "http://localhost:1234/v1"
    assert s.effective_model == ""

    # Gemini-URL (nativ oder OpenAI-kompatibel) + leeres Modell -> Default.
    for url in (
        "https://generativelanguage.googleapis.com/v1beta",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-helium:generateContent",
    ):
        g = Settings(api_base_url=url, model_name="   ")
        assert g.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
        assert g.effective_model == GOOGLE_DEFAULT_MODEL

    # Eingetragenes Modell wird getrimmt und gewinnt gegen den Default.
    g = Settings(api_base_url="https://generativelanguage.googleapis.com/v1beta",
                 model_name="  gemini-4-helium  ")
    assert g.effective_model == "gemini-4-helium"
    assert g.base_url.endswith("/v1beta/openai")


def test_normalize_api_base_edge_cases():
    assert normalize_api_base("") == ""
    assert normalize_api_base("   ") == ""
    assert normalize_api_base("https://api.openai.com/v1/") == "https://api.openai.com/v1"
    assert normalize_api_base("https://api.openai.com/v1/chat/completions") == "https://api.openai.com/v1"
    assert (
        normalize_api_base("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
        == "https://generativelanguage.googleapis.com/v1beta/openai"
    )
    assert (
        normalize_api_base(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-helium:generateContent"
        )
        == "https://generativelanguage.googleapis.com/v1beta/openai"
    )
    # Unbekannter Host wird nicht verbogen.
    assert normalize_api_base("  https://openrouter.ai/api/v1/  ") == "https://openrouter.ai/api/v1"


def test_local_mode_base_url_and_coercion():
    s = Settings(llm_mode=" LOCAL ", local_port="8080", max_tokens="4096")
    assert s.llm_mode == "local"
    assert s.is_local_mode is True
    assert s.base_url == "http://127.0.0.1:8080/v1"
    assert s.max_tokens == 4096

    bad = Settings(local_port="kein-port", max_tokens="0", temperature=float("nan"))
    assert bad.local_port == 1234
    assert bad.max_tokens == 1
    assert bad.temperature == pytest.approx(0.35)


def test_load_coerces_dirty_values(monkeypatch, tmp_path):
    cfg = _use_tmp_config(monkeypatch, tmp_path)
    cfg.write_text(json.dumps({
        "llm_mode": " LOCAL ",
        "model_name": "  gemini-4-helium  ",
        "api_base_url": "https://generativelanguage.googleapis.com/v1beta/",
        "api_key": "  test-key  ",
        "stt_engine": "WHISPER",
        "whisper_device": "vulkan",
        "whisper_compute": "float16",
        "whisper_model": "  ",
        "local_port": "8080",
        "local_idle_minutes": "-5",
        "local_threads": "viele",
        "local_ctx": "100",
        "local_gpu_layers": 5000,
        "local_thinking": "manchmal",
        "local_reasoning_budget": "-1",
        "temperature": "1.5",
        "max_tokens": "4096",
        "model_fallbacks": ["gemini-3.5-flash-lite", " gemini-3.5-flash-lite ",
                            "gemini-flash-lite-latest"],
        "server_port": "kein-port",
        "web_port": 99999,
        "reasoning_effort": "LOW",
        "unbekannter_key": 123,
        "api_key_unused": None,
    }), encoding="utf-8")

    loaded = Settings.load()
    assert loaded.llm_mode == "local"
    assert loaded.is_local_mode is True
    assert loaded.model_name == "gemini-4-helium"
    assert loaded.api_key == "test-key"
    assert loaded.api_base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert loaded.stt_engine == "local"       # Whisper-Alias
    assert loaded.whisper_device == "auto"    # unbekannt -> Default
    assert loaded.whisper_compute == "float16"
    assert loaded.whisper_model == "small"    # leer -> Default
    assert loaded.local_port == 8080
    assert loaded.local_idle_minutes == 0
    assert loaded.local_threads == Settings().local_threads  # Default, kein Crash
    assert loaded.local_ctx == 256            # Minimum
    assert loaded.local_gpu_layers == 999     # Maximum
    assert loaded.local_thinking == "auto"
    assert loaded.local_reasoning_budget == 0
    assert loaded.temperature == pytest.approx(1.5)
    assert loaded.max_tokens == 4096
    assert loaded.model_fallbacks == "gemini-3.5-flash-lite,gemini-flash-lite-latest"
    assert loaded.fallback_models == ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"]
    assert loaded.server_port == 1234
    assert loaded.web_port == 65535
    assert loaded.reasoning_effort == "low"
    assert loaded.base_url == "http://127.0.0.1:8080/v1"


def test_fallback_models_cleans_and_skips_primary():
    s = Settings(model_name="main-model",
                 model_fallbacks=" main-model , backup; backup , third,,")
    assert s.fallback_models == ["backup", "third"]
    assert Settings(model_fallbacks="   ").fallback_models == []


def test_load_bool_and_garbage_values_do_not_crash(monkeypatch, tmp_path):
    cfg = _use_tmp_config(monkeypatch, tmp_path)
    cfg.write_text(json.dumps({
        "require_confirmation": "false",
        "wake_word_enabled": 0,
        "allow_downloads": "yes",
        "local_gaming_guard": "off",
        "temperature": {"bad": 1},
        "max_tokens": [1, 2],
        "llm_mode": ["local"],
        "stt_engine": 123,
        "whisper_device": None,
        "model_fallbacks": None,
    }), encoding="utf-8")

    loaded = Settings.load()
    assert loaded.require_confirmation is False
    assert loaded.wake_word_enabled is False
    assert loaded.allow_downloads is True
    assert loaded.local_gaming_guard is False
    assert loaded.temperature == pytest.approx(0.35)
    assert loaded.max_tokens == Settings().max_tokens
    assert loaded.llm_mode == "api"            # ungueltig -> sicherer Default
    assert loaded.stt_engine == "auto"
    assert loaded.whisper_device == "auto"
    assert loaded.model_fallbacks == ""


def test_save_normalizes_and_roundtrips(monkeypatch, tmp_path):
    cfg = _use_tmp_config(monkeypatch, tmp_path)
    s = Settings()
    s.llm_mode = "API"
    s.api_base_url = "https://api.openai.com/v1/chat/completions"
    s.api_key = "  k  "
    s.max_tokens = "2048"  # type: ignore[assignment]
    s.model_fallbacks = ["a", " a ", "b"]
    s.save()

    raw = json.loads(cfg.read_text(encoding="utf-8"))
    assert raw["llm_mode"] == "api"
    assert raw["api_base_url"] == "https://api.openai.com/v1"
    assert raw["api_key"] == "k"
    assert raw["max_tokens"] == 2048
    assert raw["model_fallbacks"] == "a,b"

    again = Settings.load()
    assert again.llm_mode == "api"
    assert again.base_url == "https://api.openai.com/v1"
    assert again.api_key == "k"
    assert again.max_tokens == 2048
    assert again.model_fallbacks == "a,b"


def test_update_validates_values():
    s = Settings()
    s.update(server_port=8080, max_tokens="abc", llm_mode="unfug")
    assert s.server_port == 8080
    assert s.max_tokens == Settings().max_tokens
    assert s.llm_mode == "api"
    s.update(server_port=99999)
    assert s.server_port == 65535


def test_corrupt_config_creates_backup_and_returns_defaults(monkeypatch, tmp_path):
    cfg = _use_tmp_config(monkeypatch, tmp_path)
    cfg.write_text("{ kaputt", encoding="utf-8")
    loaded = Settings.load()
    assert loaded.llm_mode == "api"
    assert (tmp_path / "config.json.corrupt").is_file()


def test_save_respects_no_write_env(monkeypatch, tmp_path):
    cfg = _use_tmp_config(monkeypatch, tmp_path)
    monkeypatch.setenv("JARVIS_NO_CONFIG_WRITE", "1")
    Settings(llm_mode="local", max_tokens="77").save()
    assert not cfg.exists()
