"""Test fuer Stream-Einstellungen (FPS/Aufloesung/Qualitaet).

Prueft die Ablage (Defaults, Grenzen, Teil-Update, Persistenz), die
Backend-Anbindung in web_bridge.py und die Android-Konfiguration.
Lauf:  QT_QPA_PLATFORM=offscreen PYTHONPATH=. python tests/test_stream_fps.py
Alle Schreibvorgaenge laufen im Temp-Root.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile

ROOT = tempfile.mkdtemp(prefix="jarvis_stream_fps_")
os.environ["JARVIS_ROOT"] = ROOT
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["JARVIS_NO_CONFIG_WRITE"] = "1"
sys.path.insert(0, ".")

from jarvis.bridge.stream_settings import DEFAULTS, SPEC, StreamSettings


def _read(path: str) -> str:
    return open(path, encoding="utf-8").read()


def test_defaults_and_clamping():
    st = StreamSettings()
    vals = st.all()
    assert vals == DEFAULTS, vals
    assert len(vals) == 9
    # Erwartete Defaults laut Vertrag.
    assert vals["screen_width"] == 1280 and vals["screen_fps"] == 15
    assert vals["screen_quality"] == 70
    assert vals["phone_cam_fps"] == 10 and vals["phone_cam_width"] == 640
    assert vals["phone_cam_quality"] == 60
    assert vals["phone_screen_fps"] == 5 and vals["phone_screen_width"] == 720
    assert vals["phone_screen_quality"] == 60

    # Clampen unten/oben, ungueltige Werte fallen auf Default.
    upd = st.update({
        "screen_fps": 999,
        "screen_width": 10,
        "screen_quality": 0,
        "phone_cam_fps": "12",
        "phone_cam_width": "viele",
        "phone_cam_quality": 200,
        "phone_screen_fps": 1,
        "phone_screen_width": 9999,
        "phone_screen_quality": 95,
        "unbekannt": 42,
    })
    assert upd["screen_fps"] == 30
    assert upd["screen_width"] == 320
    assert upd["screen_quality"] == 20
    assert upd["phone_cam_fps"] == 12
    assert upd["phone_cam_width"] == DEFAULTS["phone_cam_width"]
    assert upd["phone_cam_quality"] == 95
    assert upd["phone_screen_fps"] == 1
    assert upd["phone_screen_width"] == 1920
    assert upd["phone_screen_quality"] == 95
    assert "unbekannt" not in upd
    assert set(upd) == set(SPEC)

    # Bool darf nicht als 1/0 durchrutschen.
    assert st.update({"screen_fps": True})["screen_fps"] == DEFAULTS["screen_fps"]

    # Teil-Update mit verschachtelter "settings"-Huelle.
    assert st.update({"settings": {"screen_fps": 24}})["screen_fps"] == 24
    # Unbrauchbare Daten aendern nichts.
    assert st.update(None)["screen_fps"] == 24
    assert st.update("kaputt")["screen_fps"] == 24


def test_no_write_without_disk_when_env_set():
    path = os.path.join(ROOT, "data", "stream-settings-nodisk.json")
    st = StreamSettings(path)
    st.update({"screen_fps": 7})
    assert not os.path.exists(path)


def test_persistence_and_corrupt_file(tmp_path=None):
    folder = tempfile.mkdtemp(prefix="jarvis_stream_cfg_")
    path = os.path.join(folder, "stream-settings.json")
    old = os.environ.pop("JARVIS_NO_CONFIG_WRITE", None)
    try:
        st = StreamSettings(path)
        st.update({"screen_fps": 9, "phone_screen_fps": 8})
        assert os.path.isfile(path), "Datei muss geschrieben werden"
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        assert raw["screen_fps"] == 9 and raw["phone_screen_fps"] == 8
        # Neu laden: Werte bleiben erhalten, fehlende Werte = Default.
        raw.pop("phone_screen_fps")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(raw, fh)
        st2 = StreamSettings(path)
        assert st2.get("screen_fps") == 9
        assert st2.get("phone_screen_fps") == DEFAULTS["phone_screen_fps"]
        # Kaputte Datei: still auf Defaults zurueckfallen.
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("{kaputt")
        st3 = StreamSettings(path)
        assert st3.all() == DEFAULTS
    finally:
        if old is not None:
            os.environ["JARVIS_NO_CONFIG_WRITE"] = old


def test_default_path_uses_jarvis_root():
    path = os.path.join(ROOT, "data", "stream-settings.json")
    if os.path.exists(path):
        os.remove(path)
    st = StreamSettings()
    st.update({"screen_fps": 11})  # kein Schreiben wegen JARVIS_NO_CONFIG_WRITE
    assert not os.path.exists(path)


def test_web_bridge_wiring():
    src = _read("jarvis/bridge/web_bridge.py")
    assert '@app.route("/api/stream-settings", methods=["GET", "POST"])' in src
    pos = src.index('@app.route("/api/stream-settings"')
    block = src[pos:pos + 700]
    assert "_check_auth" in block and "401" in block
    assert "self._stream_settings.update(data)" in block
    assert "self._push_stream_settings()" in block
    assert '{"ok": True, "settings": values}' in block
    # PC-Bildschirm an Handy: Defaults aus den Einstellungen (WS + RTC + /api/screen).
    pos = src.index('@self._sock.route("/ws/screen")')
    ws_block = src[pos:pos + 1600]
    assert '_req.args.get("w", _cfg["screen_width"])' in ws_block
    assert '_req.args.get("fps", _cfg["screen_fps"])' in ws_block
    assert '_req.args.get("q", _cfg["screen_quality"])' in ws_block
    pos = src.index('@self._sock.route("/ws/rtc")')
    rtc_block = src[pos:pos + 4500]
    assert 'data.get("fps", _cfg["screen_fps"])' in rtc_block
    assert 'data.get("maxWidth", _cfg["screen_width"])' in rtc_block
    assert "rtc_fps = max(1, min(rtc_fps, 30))" in rtc_block
    pos = src.index('@app.route("/api/screen")')
    api_block = src[pos:pos + 900]
    assert 'request.args.get("w", cfg["screen_width"])' in api_block
    assert 'request.args.get("q", cfg["screen_quality"])' in api_block
    # Stream-Einstellungen werden an die laufende Anruf-Sitzung gepusht.
    assert '{"type": "stream_settings"' in src
    assert "def _push_stream_settings" in src
    assert "self._ensure_stream_watcher()" in src
    # /ws/call bleibt kompakt genug fuer die festen Testfenster.
    pos_call = src.index('@self._sock.route("/ws/call")')
    call_block = src[pos_call:pos_call + 1600]
    assert "_has_login_session()" in call_block
    assert "self._has_login_session() or not self.password" in call_block
    assert "screen_authorized=logged_in" in call_block


def test_android_stream_config():
    svc = _read("android/src/de/jarvis/app/CallForegroundService.java")
    act = _read("android/src/de/jarvis/app/MainActivity.java")
    assert "@JavascriptInterface" in act
    assert "public void setScreenShareConfig(final int fps, final int width, final int quality)" in act
    assert "CallForegroundService.applyStreamConfig(f, w, q)" in act
    assert "jarvis_stream" in act
    assert "public static void applyStreamConfig(int fps, int width, int quality)" in svc
    assert "cfgFps" in svc and "cfgWidth" in svc and "cfgQuality" in svc
    assert "1000L / clampFps(cfgFps)" in svc
    assert "clampWidth(cfgWidth)" in svc
    assert "clampQuality(cfgQuality)" in svc
    assert "loadStreamConfigFromPrefs()" in svc
    assert "restartCaptureForConfig" in svc
    # Keine festen alten Werte mehr.
    for old in ("FRAME_INTERVAL_MS", "MAX_FRAME_WIDTH", "JPEG_QUALITY = 55"):
        assert old not in svc, old
    assert "DEFAULT_FPS = 5" in svc
    assert "DEFAULT_WIDTH = 720" in svc
    assert "DEFAULT_QUALITY = 60" in svc


def test_push_sends_to_current_session():
    from types import SimpleNamespace
    from jarvis.bridge.web_bridge import WebBridge

    sent = []

    class FakeSession:
        def _send_json(self, payload):
            sent.append(payload)

    fake = SimpleNamespace(
        _call_hub=SimpleNamespace(current_session=lambda: FakeSession()),
        _stream_settings=SimpleNamespace(all=lambda: dict(DEFAULTS)),
    )
    WebBridge._push_stream_settings(fake)
    assert len(sent) == 1
    assert sent[0]["type"] == "stream_settings"
    assert sent[0]["settings"] == DEFAULTS

    # Ohne laufende Sitzung passiert nichts (kein Fehler).
    fake._call_hub = SimpleNamespace(current_session=lambda: None)
    WebBridge._push_stream_settings(fake)
    assert len(sent) == 1


if __name__ == "__main__":
    test_defaults_and_clamping()
    test_no_write_without_disk_when_env_set()
    test_persistence_and_corrupt_file()
    test_default_path_uses_jarvis_root()
    test_web_bridge_wiring()
    test_android_stream_config()
    test_push_sends_to_current_session()
    print("test_stream_fps OK")
