"""Test: Kamera-Stopp loescht das Bild sofort und blockiert Nachzuegler."""
from __future__ import annotations

import io
import os
import sys
import tempfile

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("JARVIS_ROOT", tempfile.mkdtemp(prefix="jarvis_cam_"))
sys.path.insert(0, ".")


class _FakeAgent:
    is_busy = False


class _FakeWindow:
    def __init__(self):
        self.agent = _FakeAgent()
        self.frames = 0
        self.starts = 0
        self.stops = 0

    def on_webcam_frame(self, _data):
        self.frames += 1

    def on_webcam_start(self):
        self.starts += 1

    def on_webcam_stop(self):
        self.stops += 1


def test_camera_stop_clears_immediately():
    from jarvis.bridge.web_bridge import WebBridge
    from jarvis.config.settings import Settings

    win = _FakeWindow()
    bridge = WebBridge(Settings(), win)
    bridge._register_routes()
    client = bridge._app.test_client()

    r = client.post("/api/camera/start")
    assert r.status_code == 200, r.get_data(as_text=True)
    r = client.post("/api/camframe", data={
        "frame": (io.BytesIO(b"\xff\xd8fakejpeg\xff\xd9"), "frame.jpg")
    }, content_type="multipart/form-data")
    assert r.status_code == 200, r.get_data(as_text=True)
    r = client.head("/api/camera/frame.jpg")
    assert r.status_code == 200, r.status_code
    assert win.frames >= 1

    r = client.post("/api/camera/stop")
    assert r.status_code == 200, r.get_data(as_text=True)
    assert win.stops >= 1
    r = client.head("/api/camera/frame.jpg")
    assert r.status_code == 204, r.status_code

    # Nachzuegler direkt nach dem Stopp darf die Kamera nicht wieder anschalten.
    r = client.post("/api/camframe", data={
        "frame": (io.BytesIO(b"\xff\xd8late\xff\xd9"), "frame.jpg")
    }, content_type="multipart/form-data")
    assert r.status_code == 200
    r = client.head("/api/camera/frame.jpg")
    assert r.status_code == 204, r.status_code

    # Neuer Stream sendet zuerst /api/camera/start, danach kommt das Bild an.
    r = client.post("/api/camera/start")
    assert r.status_code == 200
    r = client.post("/api/camframe", data={
        "frame": (io.BytesIO(b"\xff\xd8new\xff\xd9"), "frame.jpg")
    }, content_type="multipart/form-data")
    assert r.status_code == 200
    r = client.head("/api/camera/frame.jpg")
    assert r.status_code == 200, r.status_code


if __name__ == "__main__":
    test_camera_stop_clears_immediately()
    print("test_camera_stop OK")
