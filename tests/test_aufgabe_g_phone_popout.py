"""Tests fuer Aufgabe G: Pop-out-Fenster fuer Handy-Bildschirm und Handy-Kamera.

Lauf (offscreen):
  QT_QPA_PLATFORM=offscreen PYTHONPATH=. venv-linux/bin/python3 tests/test_aufgabe_g_phone_popout.py

Prueft:
- Quell-/Wiring-Pruefungen (Tauri-Fenster, Bedienleiste, Geometriedatei,
  Login-Pflicht unveraendert, unautorisierte Quelle oeffnet kein Fenster).
- GUI-Test mit echtem QtWebEngine (offscreen) gegen einen kleinen lokalen
  Testserver: Fenster-Inhalt, Bildschirm + Kamera gleichzeitig, Beenden,
  Freigabe-Ende, Verbindungsabbruch, Vollbild/Immer-im-Vordergrund, Andocken.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import threading
import time
import queue
import tempfile
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--no-sandbox --disable-gpu --disable-dev-shm-usage")
os.environ.setdefault("JARVIS_ROOT", tempfile.mkdtemp(prefix="jarvis_g_"))
sys.path.insert(0, ".")

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "jarvis" / "bridge" / "static"


def _make_jpeg(width=320, height=180, rgb=(60, 90, 220)) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QColor, QImage

    img = QImage(width, height, QImage.Format_RGB32)
    img.fill(QColor(*rgb))
    arr = QByteArray()
    buf = QBuffer(arr)
    buf.open(QIODevice.WriteOnly)
    assert img.save(buf, "JPEG", 90)
    return bytes(arr)


# ---------------------------------------------------------------------------
# 1. Quell- und Sicherheitspruefungen (ohne GUI)
# ---------------------------------------------------------------------------
def test_source_and_security_wiring():
    main_rs = (ROOT / "desktop/src-tauri/src/main.rs").read_text(encoding="utf-8")
    caps = (ROOT / "desktop/src-tauri/capabilities/default.json").read_text(encoding="utf-8")
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    plasma_js = (STATIC / "plasma.js").read_text(encoding="utf-8")
    pop_html = (STATIC / "phone-popout.html").read_text(encoding="utf-8")
    pop_js = (STATIC / "phone-popout.js").read_text(encoding="utf-8")
    host_js = (STATIC / "phone-popout-host.js").read_text(encoding="utf-8")
    style = (STATIC / "style.css").read_text(encoding="utf-8")
    bridge_src = (ROOT / "jarvis/bridge/web_bridge.py").read_text(encoding="utf-8")

    # Tauri: zwei getrennte Fenster-Labels, Kommandos registriert.
    for needle in (
        'fn open_phone_popout', 'fn close_phone_popout', 'fn popout_close',
        'fn popout_dock', 'fn popout_set_always_on_top',
        'fn popout_toggle_fullscreen',
        '"phone-popout-{kind}"', 'phone-popout-screen', 'phone-popout-camera',
        'Handy-Bildschirm', 'Handy-Kamera',
        '.min_inner_size(min_w, min_h)', '.resizable(true)',
        '.decorations(true)', 'set_always_on_top(on)', 'set_fullscreen(next)',
        'phone-popouts.cfg', 'JarvisData', 'is_wayland()',
        'WindowEvent::CloseRequested', 'app.emit("phone-popout-closed", kind)',
        'app.emit("phone-popout-dock", kind)',
    ):
        assert needle in main_rs, needle
    assert 'join("config.json")' not in main_rs
    assert "phone-popouts.cfg" in main_rs
    for cmd in ("open_phone_popout", "close_phone_popout", "popout_close",
                "popout_dock", "popout_set_always_on_top",
                "popout_toggle_fullscreen"):
        assert f"            {cmd}" in main_rs or f"            {cmd}," in main_rs, cmd
    for label in ("phone-popout-screen", "phone-popout-camera"):
        assert label in caps
    # Tauri-ACL: eigene Befehle muessen als Permission freigegeben sein, sonst
    # lehnt die geladene Web-Oberflaeche sie mit "not allowed by ACL" ab.
    assert '"phone-popout"' in caps
    assert '"app-commands"' in caps and '"widget"' in caps
    perm = (ROOT / "desktop/src-tauri/permissions/phone-popout.toml").read_text(encoding="utf-8")
    for cmd in ("open_phone_popout", "close_phone_popout", "popout_close",
                "popout_dock", "popout_set_always_on_top",
                "popout_toggle_fullscreen"):
        assert f'commands.allow = ["{cmd}"]' in perm, cmd
    # Bestehende Befehle (Startfenster/Widget) muessen ebenfalls erlaubt sein.
    perm_app = (ROOT / "desktop/src-tauri/permissions/app-commands.toml").read_text(encoding="utf-8")
    for cmd in ("backend_status", "backend_diag", "tray_widget_state",
                "tray_widget_action", "open_main_from_widget",
                "hide_tray_widget", "move_tray_widget"):
        assert f'commands.allow = ["{cmd}"]' in perm_app, cmd
    # Unter Wayland: keine Positionswiederherstellung.
    pos_fn = main_rs.index("fn open_phone_popout")
    pos_block = main_rs[pos_fn:pos_fn + 3200]
    assert "if !is_wayland()" in pos_block
    assert "set_position" in pos_block
    # X-Knopf der Pop-outs: Groesse merken, Fenster zerstoeren, Ereignis senden.
    close_pos = main_rs.index("if let Some(kind) = popout_kind_from_label(&label)")
    close_block = main_rs[close_pos:close_pos + 900]
    assert "save_popout_geometry_window" in close_block
    assert "window.destroy()" in close_block
    assert 'emit("phone-popout-closed", kind)' in close_block

    # HTML: klare Beschriftung + vier Bedienknoepfe; Host-Skript vor plasma.js.
    for needle in (
        'id="popTitle"', "Handy-Bildschirm", "Beenden",
        "Immer im Vordergrund", "Zurück ins Hauptfenster", "Vollbild",
        'id="popDock"', 'id="popFull"', 'id="popTop"', 'id="popClose"',
        'id="popCanvas"', 'id="popCam"',
        '/static/screen-receiver.js', '/static/phone-popout.js',
    ):
        assert needle in pop_html, needle
    assert index.index("/static/phone-popout-host.js") < index.index("/static/plasma.js")
    assert index.index("/static/phone-popout-host.js") < index.index("/static/app.js")

    # Pop-out-JS: gleiche Pipeline, keine Freigabe-Stopp-Route, keine Disk-Ablage.
    for needle in (
        '"/ws/phone-screen"', "LatestFramePipeline",
        "decodeFrame", "Doppelpuffer", "drawImage(backCanvas, 0, 0)",
        "pipeline.reset()", "/api/camera/stream.mjpg", "/api/camera/frame.jpg",
        'finish("popout_dock")', 'finish("popout_close")',
        "popout_set_always_on_top", "popout_toggle_fullscreen",
        "clearInterval(camTimer)", "removeAttribute(\"src\")",
    ):
        assert needle in pop_js, needle
    assert "/api/phone-screen/stop" not in pop_js
    assert "phone_screen_frame" not in pop_js
    assert "localStorage" not in pop_js and "indexedDB" not in pop_js
    assert "fetch(\"/api/camera/stop\"" not in pop_js

    # Host: oeffnet nur ueber Ereignisse/Buttons; Neu-Oeffnen-Knopf im Hauptfenster.
    for needle in (
        "open_phone_popout", "close_phone_popout", "phone-popout-closed",
        "phone-popout-dock", "als Fenster", "popoutOpenScreen",
        "popoutOpenCamera", "setButton",
    ):
        assert needle in host_js, needle
    for needle in (
        "phonePopoutHost()", "host.open(\"screen\")", "host.close(\"screen\")",
        "host.onClosed", "host.onDock", "host.onOpenRequest",
        "host.setButton(\"screen\", true)", "phoneViewerPopoutDismissed",
    ):
        assert needle in app_js, needle
    for needle in (
        "camPopoutHost", "camPopoutMode", "camPopoutHost.open(\"camera\")",
        "camPopoutHost.close(\"camera\")", "camPopoutHost.onDock",
        "camPopoutHost.onClosed", "camPopoutHost.onOpenRequest",
        "startPhoneCam()",
    ):
        assert needle in plasma_js, needle
    assert "#phonePopoutBar" in style or ".phone-popout-bar" in style

    # Sicherheit unveraendert: Anruf-Freigabe nur mit echter Login-Session,
    # Desktop-Viewer nur mit gueltigem Token; Pop-out kann keine Frames senden.
    pos_call = bridge_src.index('@self._sock.route("/ws/call")')
    call_block = bridge_src[pos_call:pos_call + 1600]
    assert "_has_login_session()" in call_block
    assert "screen_authorized=logged_in" in call_block
    # Ohne PIN (oeffentlicher Modus) darf die Freigabe ohne Sitzung laufen;
    # mit PIN bleibt _has_login_session() Pflicht.
    assert "self._has_login_session() or not self.password" in call_block
    # Ohne gesetzte PIN holt sich das Geraet eine echte Sitzung ueber
    # /api/login (leeres Passwort), damit die Freigabe nicht abgelehnt wird.
    assert '@app.route("/api/auth/status")' in bridge_src
    assert "password_required" in bridge_src and '"logged_in"' in bridge_src
    assert "ensureLoginSession" in app_js
    assert 'password: ""' in app_js
    assert app_js.index("await ensureLoginSession();") < app_js.index('\"/ws/call\"')
    pos_ws = bridge_src.index('@self._sock.route("/ws/phone-screen")')
    ws_block = bridge_src[pos_ws:pos_ws + 1200]
    assert "_valid_token" in ws_block
    # Unautorisierte Quelle: Puffer bleibt inaktiv -> kein state active:true,
    # also oeffnet die UI kein Fenster.
    from jarvis.bridge.phone_screen import PhoneScreenBuffer

    buf = PhoneScreenBuffer()
    owner = object()
    buf.bind_session(owner)
    stranger = object()
    assert buf.start(stranger) is False
    assert buf.publish(stranger, _make_jpeg()) is False
    snap = buf.snapshot(include_frame=True)
    assert snap["active"] is False and snap["frame"] is None
    q = buf.subscribe()
    assert buf.start(owner) is True
    assert q.get_nowait().get("active") is True
    buf.reset()
    print("Quell-/Sicherheitspruefung OK")


# ---------------------------------------------------------------------------
# 2. GUI-Test mit QtWebEngine offscreen und kleinem Testserver
# ---------------------------------------------------------------------------
class _TestServer:
    def __init__(self):
        self.jpeg = _make_jpeg()
        self.jpeg_alt = _make_jpeg(rgb=(220, 80, 60))
        self.state = {
            "screen_active": False,
            "screen_seq": 0,
            "screen_frame": self.jpeg,
            "screen_ws_close": False,
            "camera_active": False,
        }
        self.stop_calls = 0
        self.loop = None
        self.thread = None
        self.port = None
        self._port_q = queue.Queue()
        self._stop_event = None

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        self.port = self._port_q.get(timeout=10)

    def _run(self):
        loop = asyncio.new_event_loop()
        self.loop = loop
        asyncio.set_event_loop(loop)

        async def ws_handler(ws):
            path = ws.request.path
            if path.startswith("/ws/phone-screen"):
                try:
                    while True:
                        active = bool(self.state["screen_active"])
                        seq = int(self.state["screen_seq"])
                        await ws.send(json.dumps({
                            "type": "state", "active": active,
                            "has_frame": active,
                        }))
                        if active:
                            from jarvis.bridge.screen_stream import pack_frame
                            await ws.send(pack_frame(
                                max(1, seq), self.state["screen_frame"], 1000 + seq))
                        deadline = time.monotonic() + 0.06
                        while time.monotonic() < deadline:
                            if self.state["screen_ws_close"]:
                                await ws.close()
                                return
                            if (bool(self.state["screen_active"]) != active or
                                    int(self.state["screen_seq"]) != seq):
                                break
                            await asyncio.sleep(0.01)
                except Exception:
                    return

        async def http_handler(conn, request):
            from websockets.datastructures import Headers
            from websockets.http11 import Response

            path = request.path.split("?", 1)[0]
            if path == "/ws/phone-screen":
                return None  # WebSocket-Upgrade zulassen
            if path == "/":
                data = (STATIC / "index.html").read_bytes()
                return Response(200, "OK", Headers({
                    "Content-Type": "text/html; charset=utf-8",
                    "Cache-Control": "no-store",
                }), data)
            if path.startswith("/static/"):
                rel = path[len("/static/"):]
                target = (STATIC / rel).resolve()
                if not str(target).startswith(str(STATIC.resolve())) or not target.is_file():
                    return Response(404, "Not Found", Headers(), b"")
                data = target.read_bytes()
                ctype = "application/octet-stream"
                if rel.endswith(".html"):
                    ctype = "text/html; charset=utf-8"
                elif rel.endswith(".js"):
                    ctype = "application/javascript"
                elif rel.endswith(".css"):
                    ctype = "text/css"
                return Response(200, "OK", Headers({
                    "Content-Type": ctype,
                    "Cache-Control": "no-store",
                }), data)
            if path == "/api/camera/frame.jpg":
                if self.state["camera_active"]:
                    return Response(200, "OK", Headers({
                        "Content-Type": "image/jpeg",
                        "Cache-Control": "no-store",
                    }), b"" if request.method == "HEAD" else self.jpeg)
                return Response(204, "No Content", Headers(), b"")
            if path == "/api/camera/stream.mjpg":
                if not self.state["camera_active"]:
                    return Response(204, "No Content", Headers(), b"")
                return Response(200, "OK", Headers({
                    "Content-Type": "image/jpeg",
                    "Cache-Control": "no-store",
                }), self.jpeg)
            if path == "/api/phone-screen/stop":
                self.stop_calls += 1
                return Response(200, "OK", Headers({
                    "Content-Type": "application/json",
                }), b'{"ok":true}')
            if path.startswith("/api/"):
                payload = {
                    "ok": True, "entries": [], "events": [], "last_id": 0,
                    "enabled": False, "busy": False, "level": 0.0,
                    "voice_state": "off", "settings": {}, "confirm": False,
                    "messages": [], "history": [], "call": None,
                }
                return Response(200, "OK", Headers({
                    "Content-Type": "application/json",
                    "Cache-Control": "no-store",
                }), json.dumps(payload).encode())
            return Response(404, "Not Found", Headers(), b"")

        async def main():
            from websockets.asyncio.server import serve
            server = await serve(ws_handler, "127.0.0.1", 0,
                                 process_request=http_handler)
            self._port_q.put(server.sockets[0].getsockname()[1])
            self._stop_event = asyncio.Event()
            await self._stop_event.wait()
            server.close()
            await server.wait_closed()

        loop.run_until_complete(main())
        loop.close()

    def stop(self):
        if self.loop and self._stop_event:
            self.loop.call_soon_threadsafe(self._stop_event.set)
        if self.thread:
            self.thread.join(timeout=5)


def test_gui_popouts_offscreen():
    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEngineScript
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication

    srv = _TestServer()
    srv.start()
    app = QApplication.instance() or QApplication([])

    shim = """
      window.__testInvokes = [];
      window.__testEventHandlers = {};
      window.__testEmitTauri = function (name, payload) {
        var cb = window.__testEventHandlers[name];
        if (cb) cb({ payload: payload });
      };
      window.__TAURI__ = {
        core: {
          invoke: function (name, args) {
            window.__testInvokes.push({ name: name, args: args || {} });
            if (name === "popout_set_always_on_top") {
              return Promise.resolve(!!(args && args.on));
            }
            if (name === "popout_toggle_fullscreen") {
              window.__testFull = !window.__testFull;
              return Promise.resolve(window.__testFull);
            }
            return Promise.resolve(null);
          }
        },
        event: {
          listen: function (name, cb) {
            window.__testEventHandlers[name] = cb;
            return Promise.resolve(function () {});
          }
        }
      };
    """
    script = QWebEngineScript()
    script.setName("tauri-shim")
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setSourceCode(shim)

    views = []

    def new_view(kind):
        v = QWebEngineView()
        v.resize(640, 420)
        v.page().scripts().insert(script)
        views.append(v)
        v.show()
        v.load(QUrl(f"http://127.0.0.1:{srv.port}/static/phone-popout.html?kind={kind}"))
        return v

    def js(view, code):
        box = {}
        done = threading.Event()

        def cb(value):
            box["v"] = value
            done.set()

        view.page().runJavaScript(code, cb)
        end = time.monotonic() + 6.0
        while not done.is_set() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        assert done.is_set(), f"JS timeout: {code[:80]}"
        return box.get("v")

    def wait_until(cond, timeout=10.0, msg="Bedingung"):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            app.processEvents()
            try:
                if cond():
                    return True
            except Exception:
                pass
            time.sleep(0.02)
        app.processEvents()
        assert cond(), msg
        return True

    try:
        # --- Bildschirm + Kamera gleichzeitig offen ---
        srv.state["screen_active"] = True
        srv.state["screen_seq"] = 1
        srv.state["screen_ws_close"] = False
        srv.state["camera_active"] = True
        screen_view = new_view("screen")
        cam_view = new_view("camera")

        wait_until(lambda: js(screen_view, "window.__jarvisPopoutStats && window.__jarvisPopoutStats().kind") == "screen",
                   msg="Bildschirm-Popout geladen")
        wait_until(lambda: (js(screen_view, "window.__jarvisPopoutStats().pipeline && window.__jarvisPopoutStats().pipeline.displayed") or 0) >= 1,
                   msg="Bildschirm-Frame angezeigt")
        wait_until(lambda: js(cam_view, "window.__jarvisPopoutStats && window.__jarvisPopoutStats().kind") == "camera",
                   msg="Kamera-Popout geladen")
        wait_until(lambda: js(cam_view, "document.getElementById('popCam').classList.contains('hidden') === false"),
                   msg="Kamera-Bild sichtbar")

        # Zwei Fenster gleichzeitig aktiv.
        both = js(screen_view, """
          (function () {
            var s = window.__jarvisPopoutStats();
            var cam = window.__jarvisPopoutStats ? null : null;
            return !document.getElementById('popCanvas').classList.contains('hidden');
          })()
        """)
        assert both is True
        assert js(cam_view, "document.getElementById('popCam').classList.contains('hidden') === false") is True

        # Bildschirm: Titel, Bedienleiste, Pixelprobe.
        title = js(screen_view, "document.getElementById('popTitle').textContent")
        assert title == "Handy-Bildschirm", title
        buttons = js(screen_view, "['popClose','popTop','popDock','popFull'].map(function (id) { return document.getElementById(id).textContent; }).join('|')")
        for expected in ("Beenden", "Immer im Vordergrund", "Hauptfenster", "Vollbild"):
            assert expected in buttons, buttons
        pixel_raw = js(screen_view, """
          (function () {
            var c = document.getElementById('popCanvas');
            var d = c.getContext('2d').getImageData(160, 90, 1, 1).data;
            return JSON.stringify([d[0], d[1], d[2], d[3]]);
          })()
        """)
        pixel = json.loads(pixel_raw) if pixel_raw else None
        print("Pixelprobe:", pixel, flush=True)
        assert pixel and pixel[2] > 180 and pixel[2] > pixel[0] + 80, pixel
        css = js(screen_view, "getComputedStyle(document.getElementById('popCanvas')).objectFit")
        assert css == "contain", css

        # Immer im Vordergrund an/aus.
        js(screen_view, "document.getElementById('popTop').click()")
        wait_until(lambda: js(screen_view, "window.__testInvokes.some(function (x) { return x.name === 'popout_set_always_on_top' && x.args.on === true && x.args.kind === 'screen'; })"),
                   msg="Always-on-top invoke")
        wait_until(lambda: "an" in (js(screen_view, "document.getElementById('popTop').textContent") or ""),
                   msg="Always-on-top Text an")
        js(screen_view, "document.getElementById('popTop').click()")
        wait_until(lambda: js(screen_view, "window.__testInvokes.some(function (x) { return x.name === 'popout_set_always_on_top' && x.args.on === false; })"),
                   msg="Always-on-top aus invoke")

        # Vollbild an/aus.
        js(screen_view, "document.getElementById('popFull').click()")
        wait_until(lambda: js(screen_view, "window.__testInvokes.some(function (x) { return x.name === 'popout_toggle_fullscreen' && x.args.kind === 'screen'; })"),
                   msg="Vollbild invoke")
        wait_until(lambda: js(screen_view, "document.getElementById('popFull').textContent") == "Vollbild aus",
                   msg="Vollbild-Text")

        # Kamera: Titel + Bild geladen.
        cam_title = js(cam_view, "document.getElementById('popTitle').textContent")
        assert cam_title == "Handy-Kamera", cam_title
        cam_w = js(cam_view, "document.getElementById('popCam').naturalWidth")
        assert cam_w == 320, cam_w

        # Screenshot zur Sichtpruefung (optional, Fehler ignorieren).
        try:
            screen_view.grab().save("/tmp/jarvis-g-screen-popout.png")
            cam_view.grab().save("/tmp/jarvis-g-camera-popout.png")
        except Exception:
            pass

        # Bildschirm "Beenden": stoppt nur die Anzeige, nicht die Freigabe am Handy.
        srv.state["camera_active"] = False
        wait_until(lambda: js(cam_view, "window.__testInvokes.some(function (x) { return x.name === 'popout_close' && x.args.kind === 'camera'; })"),
                   msg="Kamera-Popout schliesst bei Kamera-Ende")
        wait_until(lambda: js(cam_view, "window.__jarvisPopoutStats().cleaned === true && document.getElementById('popCam').getAttribute('src') === null"),
                   msg="Kamera-Puffer geleert")
        # Bildschirm laeuft weiter, waehrend Kamera beendet ist.
        assert js(screen_view, "window.__jarvisPopoutStats().active === true") is True

        js(screen_view, "window.__testInvokes.length = 0; document.getElementById('popClose').click()")
        wait_until(lambda: js(screen_view, "window.__testInvokes.some(function (x) { return x.name === 'popout_close' && x.args.kind === 'screen'; })"),
                   msg="Beenden invoke")
        wait_until(lambda: js(screen_view, "window.__jarvisPopoutStats().cleaned === true && document.getElementById('popCanvas').width === 0"),
                   msg="Beenden raeumt Puffer auf")
        assert srv.stop_calls == 0, "Beenden darf die Handy-Freigabe nicht stoppen"

        # X-Knopf/Seitenschliessen raeumt ebenfalls auf (pagehide-Pfad).
        screen2 = new_view("screen")
        wait_until(lambda: (js(screen2, "window.__jarvisPopoutStats && window.__jarvisPopoutStats().pipeline && window.__jarvisPopoutStats().pipeline.displayed") or 0) >= 1,
                   msg="Zweites Bildschirm-Popout zeigt Bild")
        js(screen2, "window.dispatchEvent(new Event('pagehide'))")
        wait_until(lambda: js(screen2, "window.__jarvisPopoutStats().cleaned === true && document.getElementById('popCanvas').width === 0"),
                   msg="pagehide raeumt Puffer auf")

        # Freigabe-Ende: Fenster schliesst sich automatisch.
        screen3 = new_view("screen")
        wait_until(lambda: (js(screen3, "window.__jarvisPopoutStats && window.__jarvisPopoutStats().pipeline && window.__jarvisPopoutStats().pipeline.displayed") or 0) >= 1,
                   msg="Drittes Bildschirm-Popout zeigt Bild")
        srv.state["screen_active"] = False
        wait_until(lambda: js(screen3, "window.__testInvokes.some(function (x) { return x.name === 'popout_close' && x.args.kind === 'screen'; })"),
                   msg="Popout schliesst bei Freigabe-Ende")
        wait_until(lambda: js(screen3, "window.__jarvisPopoutStats().cleaned === true"),
                   msg="Puffer nach Freigabe-Ende geleert")

        # Verbindungsabbruch: Fenster schliesst sich automatisch.
        srv.state["screen_active"] = True
        srv.state["screen_seq"] = 10
        srv.state["screen_ws_close"] = False
        screen4 = new_view("screen")
        wait_until(lambda: (js(screen4, "window.__jarvisPopoutStats && window.__jarvisPopoutStats().pipeline && window.__jarvisPopoutStats().pipeline.displayed") or 0) >= 1,
                   msg="Viertes Bildschirm-Popout zeigt Bild")
        srv.state["screen_ws_close"] = True
        wait_until(lambda: js(screen4, "window.__testInvokes.some(function (x) { return x.name === 'popout_close' && x.args.kind === 'screen'; })"),
                   msg="Popout schliesst bei Verbindungsabbruch")

        # Andocken ("Zurueck ins Hauptfenster") bei Kamera.
        srv.state["screen_ws_close"] = False
        srv.state["screen_active"] = False
        srv.state["camera_active"] = True
        cam2 = new_view("camera")
        wait_until(lambda: js(cam2, "document.getElementById('popCam').classList.contains('hidden') === false"),
                   msg="Zweite Kamera sichtbar")
        js(cam2, "document.getElementById('popDock').click()")
        wait_until(lambda: js(cam2, "window.__testInvokes.some(function (x) { return x.name === 'popout_dock' && x.args.kind === 'camera'; })"),
                   msg="Andocken invoke")
        wait_until(lambda: js(cam2, "window.__jarvisPopoutStats().cleaned === true"),
                   msg="Andocken raeumt Popout-Puffer auf")

        print("GUI-Popouts QtWebEngine offscreen OK")
    finally:
        for v in views:
            try:
                v.close()
                v.deleteLater()
            except Exception:
                pass
        app.processEvents()
        srv.stop()


def test_gui_main_window_opens_popouts_offscreen():
    """Hauptfenster (echte index.html/app.js/plasma.js) mit Tauri-Shim:
    Pop-outs oeffnen sich bei Start der Freigabe, beide gleichzeitig,
    Beenden/X und Andocken wirken, Ende schliesst und raeumt auf.
    """
    from PySide6.QtCore import QUrl
    from PySide6.QtWebEngineCore import QWebEngineScript
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWidgets import QApplication

    srv = _TestServer()
    srv.start()
    app = QApplication.instance() or QApplication([])
    shim = """
      window.__testInvokes = [];
      window.__testEventHandlers = {};
      window.__testEmitTauri = function (name, payload) {
        var cb = window.__testEventHandlers[name];
        if (cb) cb({ payload: payload });
      };
      window.__TAURI__ = {
        core: {
          invoke: function (name, args) {
            window.__testInvokes.push({ name: name, args: args || {} });
            return Promise.resolve(null);
          }
        },
        event: {
          listen: function (name, cb) {
            window.__testEventHandlers[name] = cb;
            return Promise.resolve(function () {});
          }
        }
      };
    """
    script = QWebEngineScript()
    script.setName("tauri-shim")
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setSourceCode(shim)

    view = QWebEngineView()
    view.resize(1000, 700)
    view.page().scripts().insert(script)
    view.show()
    view.load(QUrl(f"http://127.0.0.1:{srv.port}/?ui=plasma"))

    def js(code):
        box = {}
        done = threading.Event()

        def cb(value):
            box["v"] = value
            done.set()

        view.page().runJavaScript(code, cb)
        end = time.monotonic() + 6.0
        while not done.is_set() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        assert done.is_set(), f"JS timeout: {code[:80]}"
        return box.get("v")

    def wait_until(cond, timeout=10.0, msg="Bedingung"):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            app.processEvents()
            try:
                if cond():
                    return True
            except Exception:
                pass
            time.sleep(0.02)
        app.processEvents()
        assert cond(), msg
        return True

    def open_calls(kind):
        return js(f"window.__testInvokes.filter(function (x) {{ return x.name === 'open_phone_popout' && x.args.kind === {json.dumps(kind)}; }}).length") or 0

    def close_calls(kind):
        return js(f"window.__testInvokes.filter(function (x) {{ return x.name === 'close_phone_popout' && x.args.kind === {json.dumps(kind)}; }}).length") or 0

    try:
        wait_until(lambda: js("document.getElementById('login').classList.contains('hidden')") is True,
                   timeout=12.0, msg="Hauptfenster angemeldet")
        wait_until(lambda: js("typeof window.JarvisPhonePopoutHost !== 'undefined' && window.JarvisPhonePopoutHost.available()") is True,
                   msg="Popout-Host aktiv")
        # Grundzustand: nichts geteilt -> kein Fenster.
        time.sleep(0.8)
        app.processEvents()
        assert open_calls("screen") == 0 and open_calls("camera") == 0
        assert js("(function () { var b = document.getElementById('phonePopoutBar'); return !b || b.classList.contains('hidden'); })()") is True

        # Start Bildschirm-Freigabe -> Pop-out-Fenster oeffnet automatisch.
        srv.state["screen_active"] = True
        srv.state["screen_seq"] = 30
        wait_until(lambda: open_calls("screen") == 1,
                   msg="Bildschirm-Popout oeffnet bei Start")
        assert js("document.getElementById('phoneScreenPanel').classList.contains('hidden')") is True
        assert js("document.getElementById('popoutOpenScreen').classList.contains('hidden')") is False

        # Start Kamera-Freigabe -> zweites, getrenntes Fenster gleichzeitig.
        srv.state["camera_active"] = True
        wait_until(lambda: open_calls("camera") == 1,
                   timeout=12.0, msg="Kamera-Popout oeffnet bei Start")
        assert open_calls("screen") == 1 and open_calls("camera") == 1
        # Kein wiederholtes Oeffnen durch weitere Polls.
        time.sleep(0.8)
        app.processEvents()
        assert open_calls("camera") == 1
        assert js("document.getElementById('popoutOpenCamera').classList.contains('hidden')") is False

        # X/Beenden im Pop-out (Ereignis aus Tauri): Hauptfenster zeigt Knopf,
        # oeffnet das Fenster aber nicht ungefragt neu, solange geteilt wird.
        js("window.__testEmitTauri('phone-popout-closed', 'screen')")
        time.sleep(0.6)
        app.processEvents()
        assert open_calls("screen") == 1
        assert js("document.getElementById('popoutOpenScreen').classList.contains('hidden')") is False
        assert js("document.getElementById('phoneScreenPanel').classList.contains('hidden')") is True
        # Neu oeffnen per Knopf.
        js("document.getElementById('popoutOpenScreen').click()")
        wait_until(lambda: open_calls("screen") == 2, msg="Neu-Oeffnen-Knopf")

        # Zurueck ins Hauptfenster (Andocken): Panel erscheint, Popout zu.
        js("window.__testEmitTauri('phone-popout-dock', 'screen')")
        wait_until(lambda: js("document.getElementById('phoneScreenPanel').classList.contains('hidden')") is False,
                   msg="Bildschirm im Hauptfenster angedockt")

        # Freigabe-Ende: Fenster schliessen, Knopf weg, Panel weg.
        srv.state["screen_active"] = False
        wait_until(lambda: close_calls("screen") >= 1,
                   msg="Bildschirm-Popout schliesst bei Ende")
        wait_until(lambda: js("document.getElementById('phoneScreenPanel').classList.contains('hidden')") is True,
                   msg="Panel nach Ende versteckt")
        wait_until(lambda: js("document.getElementById('popoutOpenScreen').classList.contains('hidden')") is True,
                   msg="Bildschirm-Knopf nach Ende versteckt")

        # Kamera-Ende: Kamera-Fenster schliessen, Knopf weg.
        srv.state["camera_active"] = False
        wait_until(lambda: close_calls("camera") >= 1,
                   timeout=12.0, msg="Kamera-Popout schliesst bei Ende")
        wait_until(lambda: js("document.getElementById('popoutOpenCamera').classList.contains('hidden')") is True,
                   msg="Kamera-Knopf nach Ende versteckt")
        try:
            view.grab().save("/tmp/jarvis-g-main-after.png")
        except Exception:
            pass
        print("Hauptfenster-Steuerung QtWebEngine offscreen OK")
    finally:
        try:
            view.close()
            view.deleteLater()
        except Exception:
            pass
        app.processEvents()
        srv.stop()


if __name__ == "__main__":
    test_source_and_security_wiring()
    test_gui_popouts_offscreen()
    test_gui_main_window_opens_popouts_offscreen()
    print("test_aufgabe_g_phone_popout OK")
