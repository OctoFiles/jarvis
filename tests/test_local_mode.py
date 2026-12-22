"""Tests fuer den lokalen Modellbetrieb (Denkmodus, Gaming-Schutz)."""
from __future__ import annotations

import os
import subprocess
import time

from jarvis.ai import local_server
from jarvis.ai.agent import Agent
from jarvis.ai.lm_studio_client import LMStudioClient
from jarvis.config.settings import Settings


def test_chat_template_kwargs_only_when_requested():
    client = LMStudioClient("http://127.0.0.1:1234/v1", "modell")
    messages = [{"role": "user", "content": "hallo"}]

    plain = client._base_payload(messages)
    assert "chat_template_kwargs" not in plain

    thinking = client._base_payload(messages, enable_thinking=True)
    assert thinking["chat_template_kwargs"] == {"enable_thinking": True}

    streaming = client.stream_payload(messages, enable_thinking=False)
    assert streaming["chat_template_kwargs"] == {"enable_thinking": False}
    assert streaming["stream"] is True


def test_keepalive_ignores_errors():
    calls = []
    client = LMStudioClient("http://127.0.0.1:1234/v1", "modell",
                            keepalive=lambda: calls.append(1))
    client._touch_keepalive()
    assert calls == [1]

    def boom():
        raise RuntimeError("kaputt")

    client = LMStudioClient("http://127.0.0.1:1234/v1", "modell", keepalive=boom)
    client._touch_keepalive()  # Fehler im Keepalive darf nichts abbrechen


def test_local_tool_reminder_only_on_last_user_question():
    agent = Agent.__new__(Agent)
    agent.settings = Settings()
    history = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "alte Frage"},
        {"role": "assistant", "content": "antwort"},
        {"role": "user", "content": "Liste meine Dateien auf"},
    ]
    out = agent._with_local_tool_reminder(history)
    assert "JSON-Objekt" in out[-1]["content"]
    assert "~/Desktop" in out[-1]["content"]
    # Original-History bleibt unveraendert (kein Reminder im Chatverlauf).
    assert history[-1]["content"] == "Liste meine Dateien auf"
    assert "JSON-Objekt" not in history[-1]["content"]

    # Tool-Ergebnisse und System-Nachrichten bekommen keinen Reminder.
    tool_history = [{"role": "user", "content": "[TOOL RESULT] (list_files) ok"}]
    assert agent._with_local_tool_reminder(tool_history) == tool_history
    sys_only = [{"role": "system", "content": "sys"}]
    assert agent._with_local_tool_reminder(sys_only) == sys_only


    # Bild-Nachrichten (Liste von Teilen) bleiben unangetastet.
    vision = [{"role": "user", "content": [{"type": "text", "text": "Bild"}]}]
    assert agent._with_local_tool_reminder(vision) == vision


def test_small_talk_prompt_allows_thinking_when_requested():
    from jarvis.ai.system_prompt import build_system_prompt

    without = build_system_prompt("", user_query="", tools_enabled=False)
    allowed = build_system_prompt("", user_query="", tools_enabled=False,
                                  allow_thinking=True)
    assert "ohne <thinking>" in without
    assert "ohne <thinking>" not in allowed

    compact_without = build_system_prompt("[]", user_query="", tools_enabled=True,
                                          compact=True)
    compact_allowed = build_system_prompt("[]", user_query="", tools_enabled=True,
                                          compact=True, allow_thinking=True)
    assert "Kein <thinking>" in compact_without
    assert "Kein <thinking>" not in compact_allowed


def test_want_thinking_modes():
    settings = Settings()
    agent = Agent.__new__(Agent)
    agent.settings = settings

    # Cloud-Modelle entscheiden selbst -> nichts senden.
    assert agent._want_thinking("Warum ist der Himmel blau?", False, False) is None

    settings.llm_mode = "local"
    settings.local_thinking = "auto"
    assert agent._want_thinking("Wie geht es dir?", False, False) is False
    assert agent._want_thinking("Warum ist der Himmel blau?", False, False) is True
    assert agent._want_thinking("x" * 95, False, False) is True
    # Werkzeug-Aufrufe und Bau-Aufgaben bleiben schnell ohne Denkblock.
    assert agent._want_thinking("Warum ist der Himmel blau?", True, False) is False
    assert agent._want_thinking("Warum ist der Himmel blau?", False, True) is False

    settings.local_thinking = "on"
    assert agent._want_thinking("Hi", False, False) is True
    # "on" bedeutet immer - auch bei Werkzeug-Aufrufen und Bau-Aufgaben.
    assert agent._want_thinking("Mach Musik an", True, False) is True
    assert agent._want_thinking("Baue eine Seite", False, True) is True
    settings.local_thinking = "off"
    assert agent._want_thinking("Warum ist der Himmel blau?", False, False) is False


def test_vram_estimate_counts_model_and_projector(tmp_path):
    model = tmp_path / "modell.gguf"
    projector = tmp_path / "mmproj-f16.gguf"
    model.write_bytes(b"x" * (2 * 1024 * 1024))
    projector.write_bytes(b"x" * (1024 * 1024))
    local = local_server.LocalModel(
        path=str(model), name="modell", size=model.stat().st_size,
        mmproj=str(projector),
    )
    assert local_server.LocalModelServer._estimate_vram_mb(local) == 3 + 192


def test_gpu_other_used_ignores_own_process(monkeypatch):
    monkeypatch.setattr(
        local_server, "_nvidia_smi_lines",
        lambda args, timeout=3.0: ["100, 500 MiB", "200, 64", "300, 32",
                                   "kaputt"],
    )
    assert local_server.gpu_other_used_mb(exclude_pid=100) == 96
    assert local_server.gpu_other_used_mb(exclude_pids=[100, 200]) == 32
    assert local_server.gpu_other_used_mb() == 596


class _SilentLog:
    """Verhindert, dass Tests ins echte Jarvis-Log schreiben."""

    def __getattr__(self, _name):
        def _noop(*_args, **_kwargs):
            return None
        return _noop


def _dummy_server(monkeypatch, **setting_overrides):
    settings = Settings()
    for key, value in setting_overrides.items():
        setattr(settings, key, value)
    monkeypatch.setattr(local_server, "log", _SilentLog())
    server = local_server.LocalModelServer(settings)
    proc = subprocess.Popen(["sleep", "30"])
    server._process = proc
    server._model_path = "dummy"
    return server, proc


def test_watchdog_stops_model_when_other_gpu_program_starts(monkeypatch):
    server, proc = _dummy_server(monkeypatch, local_gaming_guard=True,
                                 local_idle_minutes=0)
    server._gpu_baseline_mb = 3000
    server._last_used = time.time() - 60
    seen = {}

    def fake_other(exclude_pid=None, exclude_pids=None):
        seen["exclude_pid"] = exclude_pid
        seen["exclude_pids"] = exclude_pids
        return 6000  # fremdes Programm nutzt 3 GB mehr als beim Start

    monkeypatch.setattr(local_server, "gpu_other_used_mb", fake_other)
    monkeypatch.setattr(local_server, "_WATCHDOG_TICK", 0.05)
    try:
        server._ensure_watchdog()
        deadline = time.time() + 3
        while time.time() < deadline and proc.poll() is None:
            time.sleep(0.05)
        assert proc.poll() is not None
        assert seen["exclude_pid"] == proc.pid
        assert os.getpid() in (seen["exclude_pids"] or [])
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_watchdog_stops_model_after_idle_time(monkeypatch):
    server, proc = _dummy_server(monkeypatch, local_gaming_guard=False,
                                 local_idle_minutes=1)
    server._last_used = 0.0
    monkeypatch.setattr(local_server, "_WATCHDOG_TICK", 0.05)
    try:
        server._ensure_watchdog()
        deadline = time.time() + 3
        while time.time() < deadline and proc.poll() is None:
            time.sleep(0.05)
        assert proc.poll() is not None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_gaming_guard_blocks_start_when_vram_is_low(tmp_path, monkeypatch):
    models_dir = tmp_path / "models"
    model_dir = models_dir / "testmodell"
    model_dir.mkdir(parents=True)
    model = model_dir / "testmodell-q4.gguf"
    model.write_bytes(b"x" * 1024)
    runtime_dir = tmp_path / "llama"
    runtime_dir.mkdir()
    exe = runtime_dir / "llama-server"
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(0o755)

    settings = Settings()
    settings.llm_mode = "local"
    settings.local_models_dir = str(models_dir)
    settings.local_model_file = "testmodell-q4.gguf"
    settings.local_runtime_dir = str(runtime_dir)
    settings.local_port = 19631
    settings.local_gaming_guard = True

    monkeypatch.setattr(local_server, "log", _SilentLog())
    monkeypatch.setattr(local_server, "gpu_memory_free_mb", lambda: 64)
    server = local_server.LocalModelServer(settings)
    assert server.start() is False
    assert server.is_running() is False
    assert server._process is None
