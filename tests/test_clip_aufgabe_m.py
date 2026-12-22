"""Tests fuer Aufgabe M: Clip-Funktion ueber den vorhandenen GPU Screen
Recorder. Alle Recorder-/Signal-/gsr-cli-Aufrufe sind Attrappen; es wird
keine echte Bildschirmaufnahme ausgeloest.
"""
from __future__ import annotations

import asyncio
import os
import stat
import sys
import tempfile
import time
import types
from collections import deque

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_ROOT", tempfile.mkdtemp(prefix="jarvis_clip_test_"))
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, ".")

import pytest
from PySide6.QtCore import QCoreApplication

app = QCoreApplication.instance() or QCoreApplication([])

import jarvis.ai.agent as agent_mod
from jarvis.ai.command_fallback import detect_clip_command, detect_command, detect_fast_command
from jarvis.config.settings import Settings, data_dir
from jarvis.tools import clip_tool
from jarvis.tools.registry import (
    TIER_MODIFY,
    TIER_READ,
    ToolRegistry,
)


class SilentLog:
    def __getattr__(self, _name):
        def _noop(*_args, **_kwargs):
            return None
        return _noop


# ---------------------------------------------------------------------------
# Sprachvarianten / Negativfaelle
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("text,expected_seconds", [
    ("Hey Jarvis, clip that", None),
    ("clip it", None),
    ("clip das", None),
    ("clippe das", None),
    ("clipp das", None),
    ("klipp dat", None),
    ("clipped", None),
    ("mach einen Clip", None),
    ("Hey Jarvis, mach mal einen Clip bitte", None),
    ("speicher das", None),
    ("speichere die letzten 30 Sekunden", 30),
    ("speicher die letzten 15 Sekunden", 15),
    ("clip die letzten 10 Sekunden", 10),
    ("clippe die letzten 20 sekunden als Clip", 20),
    ("die letzten 12 Sekunden als Clip", 12),
])
def test_clip_voice_variants(text, expected_seconds):
    expected = {"action": "save"}
    if expected_seconds is not None:
        expected["seconds"] = expected_seconds
    assert detect_clip_command(text) == ("clip", expected)
    assert detect_command(text) == ("clip", expected)
    assert detect_fast_command(text) == ("clip", expected)


@pytest.mark.parametrize("text", [
    "Was ist ein Clip?",
    "Wie speichere ich einen Clip?",
    "Kannst du einen Clip machen?",
    "Soll ich einen Clip speichern?",
    "clip das nicht",
    "speichere die letzten 30 Sekunden nicht",
    "Clip loeschen",
    "clip",
    "",
    "Ich habe einen Clip gesehen und fand ihn lustig",
    "Oeffne den letzten Clip",
])
def test_clip_negative_cases_not_hijacked(text):
    assert detect_clip_command(text) is None


def test_question_or_negation_with_clip_that_does_not_trigger_clip():
    # Verneinung/Frage darf auch ueber detect_command kein Clip-Save werden.
    for text in ("clip das nicht", "Willst du clip that?"):
        cmd = detect_command(text)
        assert cmd is None or cmd[0] != "clip" or cmd[1].get("action") != "save"


# ---------------------------------------------------------------------------
# Kommandozeilen-Parser des Recorders
# ---------------------------------------------------------------------------
def test_parse_recorder_args_replay_and_ipc():
    info = clip_tool.parse_recorder_args([
        "-w", "HDMI-A-1", "-f", "60", "-r", "120", "-c", "mp4",
        "-a", "default_output|default_input", "-o", "/tmp/clips",
    ])
    assert info["replay_seconds"] == 120
    assert info["output"] == os.path.abspath("/tmp/clips")
    assert info["ipc"] == ""
    assert info["window"] == "HDMI-A-1"
    assert info["fps"] == "60"

    info2 = clip_tool.parse_recorder_args([
        "-r", "60", "-o", "/tmp/clips", "-ipc", "/run/user/1000/gsr.sock",
    ])
    assert info2["replay_seconds"] == 60
    assert info2["ipc"] == "/run/user/1000/gsr.sock"


# ---------------------------------------------------------------------------
# Attrappen: Signal-Weg (b), gsr-cli-Weg (a), Fehlerfaelle
# ---------------------------------------------------------------------------
@pytest.fixture
def clip_env(tmp_path, monkeypatch):
    monkeypatch.setattr(clip_tool, "STABLE_SECONDS", 0.02)
    monkeypatch.setattr(clip_tool, "POLL_INTERVAL", 0.01)
    monkeypatch.setattr(clip_tool, "SAVE_TIMEOUT", 0.6)
    out = tmp_path / "clips"
    out.mkdir()
    return out


def _recorder(out_dir, *, pid=4242, replay=120, ipc=""):
    return {
        "pid": pid,
        "replay_seconds": replay,
        "output": str(out_dir),
        "ipc": ipc,
        "cmdline": ["gpu-screen-recorder", "-r", str(replay or ""),
                    "-o", str(out_dir)],
    }


def test_signal_path_saves_clip_and_reports_filename(clip_env, monkeypatch):
    out = clip_env
    monkeypatch.setattr(clip_tool, "find_recorder", lambda: _recorder(out))
    sent = []

    def fake_signal(pid, sig):
        sent.append((pid, sig))
        (out / "Vice_Clip_42_Minecraft.mp4").write_bytes(b"\x00" * 120000)
        return True, ""

    monkeypatch.setattr(clip_tool, "_send_signal", fake_signal)
    ok, text = clip_tool.clip_save()
    assert ok is True
    assert "Clip gespeichert" in text
    assert "Vice_Clip_42_Minecraft.mp4" in text
    assert sent and sent[0][0] == 4242

    # Mit Sekundenangabe: ehrlicher Hinweis auf ganzen Puffer ohne -ipc.
    (out / "Vice_Clip_42_Minecraft.mp4").unlink()
    ok2, text2 = clip_tool.clip_save(15)
    assert ok2 is True
    assert "ganze Puffer" in text2 and "15" in text2


def test_signal_path_timeout_is_reported(clip_env, monkeypatch):
    out = clip_env
    monkeypatch.setattr(clip_tool, "find_recorder", lambda: _recorder(out))
    monkeypatch.setattr(clip_tool, "_send_signal", lambda pid, sig: (True, ""))
    monkeypatch.setattr(clip_tool, "SAVE_TIMEOUT", 0.08)
    ok, text = clip_tool.clip_save()
    assert ok is False
    assert "Zeitueberschreitung" in text


def test_signal_error_is_reported(clip_env, monkeypatch):
    out = clip_env
    monkeypatch.setattr(clip_tool, "find_recorder", lambda: _recorder(out))
    monkeypatch.setattr(
        clip_tool, "_send_signal",
        lambda pid, sig: (False, "Keine Berechtigung, den Recorder zu benachrichtigen."),
    )
    ok, text = clip_tool.clip_save()
    assert ok is False
    assert "Clip nicht gespeichert" in text
    assert "Berechtigung" in text


def test_gsr_cli_path_success_and_seconds(clip_env, monkeypatch):
    out = clip_env
    rec = _recorder(out, ipc="/tmp/gsr.sock")
    monkeypatch.setattr(clip_tool, "find_recorder", lambda: rec)
    monkeypatch.setattr(clip_tool, "gsr_cli_command", lambda ipc, rec=None: ["gsr-cli"])
    captured = {}

    def fake_run(cmd, timeout=90.0):
        captured["cmd"] = list(cmd)
        return True, str(out / "Replay_2026-12-21_12-00-00.mp4")

    monkeypatch.setattr(clip_tool, "_run_gsr_cli", fake_run)
    ok, text = clip_tool.clip_save(15)
    assert ok is True
    assert "Clip gespeichert" in text
    assert "Replay_2026-12-21_12-00-00.mp4" in text
    assert captured["cmd"][-2:] == ["save-replay", "15"]
    assert "-ipc" in captured["cmd"] and "/tmp/gsr.sock" in captured["cmd"]


def test_gsr_cli_error_is_reported(clip_env, monkeypatch):
    out = clip_env
    rec = _recorder(out, ipc="/tmp/gsr.sock")
    monkeypatch.setattr(clip_tool, "find_recorder", lambda: rec)
    monkeypatch.setattr(clip_tool, "gsr_cli_command", lambda ipc, rec=None: ["gsr-cli"])
    monkeypatch.setattr(
        clip_tool, "_run_gsr_cli",
        lambda cmd, timeout=90.0: (False, "gsr-cli fehlgeschlagen: Fehlercode 1"),
    )
    ok, text = clip_tool.clip_save()
    assert ok is False
    assert "Clip nicht gespeichert" in text and "Fehlercode 1" in text


def test_recorder_not_running_and_buffer_inactive(clip_env, monkeypatch):
    monkeypatch.setattr(clip_tool, "find_recorder", lambda: None)
    ok, text = clip_tool.clip_save()
    assert ok is False and "laeuft nicht" in text

    monkeypatch.setattr(
        clip_tool, "find_recorder",
        lambda: _recorder(clip_env, replay=None),
    )
    ok2, text2 = clip_tool.clip_save()
    assert ok2 is False and "Puffer nicht aktiv" in text2


def test_invalid_seconds_rejected(clip_env, monkeypatch):
    monkeypatch.setattr(clip_tool, "find_recorder", lambda: _recorder(clip_env))
    ok, text = clip_tool.clip_save("abc")
    assert ok is False and "Ungueltige Sekundenangabe" in text
    ok2, text2 = clip_tool.clip_save(99999)
    assert ok2 is False and "zwischen 1" in text2


def test_status_last_list_open(clip_env, monkeypatch):
    out = clip_env
    (out / "Vice_Clip_1.mp4").write_bytes(b"a" * 10)
    old = time.time() - 100
    os.utime(out / "Vice_Clip_1.mp4", (old, old))
    (out / "Vice_Clip_2.mp4").write_bytes(b"b" * 20)
    monkeypatch.setattr(clip_tool, "find_recorder", lambda: None)
    ok, text = clip_tool.clip_status()
    assert ok is True and "laeuft nicht" in text

    rec = _recorder(out)
    monkeypatch.setattr(clip_tool, "find_recorder", lambda: rec)
    ok, text = clip_tool.clip_status()
    assert ok and "PID 4242" in text and "120 s" in text and "SIGUSR1" in text

    # Ausgabeordner merken, damit last/list auch ohne Recorder funktionieren.
    clip_tool._save_state(output_dir=str(out))
    ok, text = clip_tool.clip_last()
    assert ok and "Vice_Clip_2.mp4" in text

    ok, text = clip_tool.clip_list(limit=5)
    assert ok and "Vice_Clip_2.mp4" in text and "Vice_Clip_1.mp4" in text

    opened = []
    import jarvis.utils.platform_compat as pc
    monkeypatch.setattr(pc, "open_path", lambda p: opened.append(p) or True)
    ok, text = clip_tool.clip_open()
    assert ok and opened and opened[0].endswith("Vice_Clip_2.mp4")


# ---------------------------------------------------------------------------
# Tool-Gruppe, Alias-Layer, Rechte, "nur lesen", Audit
# ---------------------------------------------------------------------------
def test_clip_group_actions_tiers_and_aliases():
    registry = ToolRegistry(Settings())
    wrapper = registry.get("clip")
    assert wrapper is not None and wrapper.is_group_wrapper
    enum = set(wrapper.parameters["action"]["enum"])
    assert enum == {"save", "status", "last", "open", "list"}
    assert registry.tier_of("clip", {"action": "save"}) == TIER_MODIFY
    assert registry.tier_of("clip", {"action": "open"}) == TIER_MODIFY
    for action in ("status", "last", "list"):
        assert registry.tier_of("clip", {"action": action}) == TIER_READ
    # Alias-Layer: alte Namen loesen auf Gruppe/Action auf.
    assert registry.resolve_alias("clip_save") == ("clip", "save")
    assert registry.resolve_alias("clip_status") == ("clip", "status")
    assert registry.resolve_alias("clip_last") == ("clip", "last")
    assert registry.resolve_alias("clip_open") == ("clip", "open")
    assert registry.resolve_alias("clip_list") == ("clip", "list")
    ok, _msg = registry.validate("clip", {"action": "save", "seconds": 20})
    assert ok is True


def test_clip_save_denied_in_read_only_mode_and_audited(monkeypatch):
    monkeypatch.setattr(agent_mod, "log", SilentLog())
    monkeypatch.setattr(clip_tool, "clip_save", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("clip_save darf bei 'nur lesen' nicht laufen")))
    settings = Settings()
    settings.permission_max_tier = 1
    registry = ToolRegistry(settings)
    ok, text = registry.execute(
        "clip", {"action": "save", "seconds": 20}, source="gui")
    assert ok is False
    assert "gesperrt" in text and "Stufe 1" in text and "Lesen" in text
    # Audit enthaelt einen denied-Eintrag fuer clip_save.
    audit_path = os.path.join(data_dir(), "actions.log")
    data = open(audit_path, "r", encoding="utf-8").read() if os.path.isfile(audit_path) else ""
    assert '"tool": "clip_save"' in data
    assert '"action": "denied"' in data
    assert '"action": "ok"' not in "\n".join(
        line for line in data.splitlines() if '"clip_save"' in line)


def test_clip_save_audited_and_never_stores_content(monkeypatch):
    calls = []

    def fake_save(seconds=None):
        calls.append(seconds)
        return True, "Clip gespeichert: Vice_Clip_99.mp4"

    monkeypatch.setattr(clip_tool, "clip_save", fake_save)
    settings = Settings()
    settings.permission_max_tier = 3
    settings.require_confirmation = False
    registry = ToolRegistry(settings)
    ok, text = registry.execute(
        "clip", {"action": "save", "seconds": 30}, source="gui")
    assert ok is True and "Vice_Clip_99.mp4" in text
    assert calls == [30]
    audit_path = os.path.join(data_dir(), "actions.log")
    lines = open(audit_path, "r", encoding="utf-8").read().splitlines()
    hits = [ln for ln in lines if '"clip_save"' in ln and '"ok"' in ln]
    assert hits
    assert "seconds" in hits[-1] and "30" in hits[-1]


# ---------------------------------------------------------------------------
# Agent-Schnellpfad: sofortige Rueckmeldung (Status + Ton) und Antwort
# ---------------------------------------------------------------------------
class _FakeClient:
    api_key = ""

    def set_cancel_event(self, event):
        return None

    def warmup(self):
        return None


def test_agent_clip_fastpath_immediate_feedback_and_reply(monkeypatch):
    monkeypatch.setattr(agent_mod, "log", SilentLog())
    acks = []
    monkeypatch.setattr(agent_mod, "_play_clip_ack", lambda: acks.append(True))
    saved = []
    monkeypatch.setattr(
        clip_tool, "clip_save",
        lambda seconds=None: (saved.append(seconds) or True,
                              "Clip gespeichert: Vice_Clip_99.mp4"),
    )
    monkeypatch.setattr(agent_mod, "detect_timer_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_file_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_instant_safe", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_explicit_command", lambda _text: None)
    settings = Settings()
    settings.permission_max_tier = 3
    settings.require_confirmation = False
    settings.max_tool_steps = 4
    settings.history_limit = 8
    registry = ToolRegistry(settings)
    agent = agent_mod.Agent(_FakeClient(), registry, settings)
    replies, statuses = [], []
    agent.reply_ready.connect(replies.append)
    agent.status_message.connect(statuses.append)
    agent._process("Hey Jarvis, speichere die letzten 15 Sekunden")
    assert saved == [15]
    assert acks, "sofortiger kurzer Ton fehlt"
    assert any("Clip wird gespeichert" in s for s in statuses), statuses
    assert replies and "Clip gespeichert: Vice_Clip_99.mp4" in replies[-1]


def test_agent_clip_fastpath_read_only_gives_clear_error(monkeypatch):
    monkeypatch.setattr(agent_mod, "log", SilentLog())
    monkeypatch.setattr(agent_mod, "_play_clip_ack", lambda: None)
    monkeypatch.setattr(
        clip_tool, "clip_save",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("darf nicht laufen")),
    )
    monkeypatch.setattr(agent_mod, "detect_timer_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_file_command", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_instant_safe", lambda _text: None)
    monkeypatch.setattr(agent_mod, "detect_explicit_command", lambda _text: None)
    settings = Settings()
    settings.permission_max_tier = 1
    settings.require_confirmation = False
    registry = ToolRegistry(settings)
    agent = agent_mod.Agent(_FakeClient(), registry, settings)
    replies = []
    agent.reply_ready.connect(replies.append)
    agent._process("clip that")
    assert replies and "gesperrt" in replies[-1]


# ---------------------------------------------------------------------------
# Web-Knopf /api/clip: nur angemeldete Sitzung
# ---------------------------------------------------------------------------
class _FakeWebAgent:
    is_busy = False

    def __init__(self):
        self.submitted = []

    def submit(self, text, source="", origin=""):
        self.submitted.append((text, source, origin))


class _FakeWebWindow:
    def __init__(self):
        self.agent = _FakeWebAgent()


def test_web_clip_button_requires_login_session(monkeypatch):
    from jarvis.bridge.web_bridge import WebBridge

    monkeypatch.setattr(WebBridge, "_log_web_message", staticmethod(lambda *a, **k: None))
    window = _FakeWebWindow()
    bridge = WebBridge(Settings(), window)
    bridge.settings.web_password = "pw123456"
    bridge.password = "pw123456"
    bridge._register_routes()
    client = bridge._app.test_client()
    r = client.post("/api/clip", json={})
    assert r.status_code == 401
    r = client.post("/api/login", json={"password": "pw123456"})
    assert r.status_code == 200
    r = client.post("/api/clip", json={})
    assert r.status_code == 200 and r.get_json().get("ok") is True
    assert window.agent.submitted[-1] == ("clip that", "web", "web")
    r = client.post("/api/clip", json={"seconds": 20})
    assert r.status_code == 200
    assert window.agent.submitted[-1][0] == "speichere die letzten 20 Sekunden"


# ---------------------------------------------------------------------------
# Telegram /clip: nur erlaubte Nutzer
# ---------------------------------------------------------------------------
def test_telegram_clip_command_authorized_and_unauthorized(monkeypatch):
    import threading

    from jarvis.bridge.telegram_bot import TelegramBridge

    bridge = object.__new__(TelegramBridge)
    bridge._allowed = [123]
    bridge._last_chat_id = None
    bridge._last_sender_id = None
    bridge._chat_queue = deque()
    bridge._chat_lock = threading.Lock()
    bridge.agent = _FakeWebAgent()

    class _Msg:
        def __init__(self, box):
            self.box = box

        async def reply_text(self, text):
            self.box.append(text)

    class _User:
        def __init__(self, uid):
            self.id = uid

    class _Chat:
        def __init__(self, cid):
            self.id = cid

    class _Update:
        def __init__(self, uid, cid, box):
            self.effective_user = _User(uid)
            self.effective_chat = _Chat(cid)
            self.message = _Msg(box)

    box_ok = []
    asyncio.run(bridge._cmd_clip(_Update(123, 123, box_ok), None))
    assert box_ok == ["Clip wird gespeichert ..."]
    assert bridge.agent.submitted[-1] == ("clip that", "telegram", "telegram")

    box_bad = []
    before = len(bridge.agent.submitted)
    asyncio.run(bridge._cmd_clip(_Update(999, 999, box_bad), None))
    assert box_bad == []
    assert len(bridge.agent.submitted) == before


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))


def test_cli_main_clip_success_and_failure(monkeypatch, capsys):
    called = []
    monkeypatch.setattr(
        clip_tool, "clip_save",
        lambda seconds=None: (called.append(seconds) or True,
                              f"Clip gespeichert: Test.mp4 ({seconds}s)"),
    )
    monkeypatch.setattr("jarvis.audio.cues.CuePlayer.ack", lambda self: None)
    rc = clip_tool.cli_main(["--clip", "15"])
    out = capsys.readouterr().out
    assert rc == 0 and called == [15]
    assert "Clip wird gespeichert" in out and "Clip gespeichert: Test.mp4" in out

    monkeypatch.setattr(
        clip_tool, "clip_save",
        lambda seconds=None: (False, "Clip nicht gespeichert: Recorder laeuft nicht."),
    )
    rc2 = clip_tool.cli_main(["--clip"])
    out2 = capsys.readouterr().out
    assert rc2 == 1 and "Clip nicht gespeichert" in out2
