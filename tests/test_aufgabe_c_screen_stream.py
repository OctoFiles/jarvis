"""Aufgabe C: Protokoll/Validierung fuer den Bildschirmstream und Client-Einbindung.

Lauf:  PYTHONPATH=. python tests/test_aufgabe_c_screen_stream.py
"""
import io
import os
import struct
import sys

sys.path.insert(0, ".")

from PIL import Image

from jarvis.bridge.screen_stream import (
    FRAME_MAGIC,
    HEADER_SIZE,
    encode_jpeg,
    image_black_ratio,
    is_valid_jpeg,
    pack_frame,
    unpack_frame,
    validate_capture_image,
)

# Gueltiges JPEG erzeugen (mind. 200 Bytes).
img = Image.new("RGB", (320, 120), (40, 90, 140))
jpeg = encode_jpeg(img, 60)
assert len(jpeg) >= 200 and is_valid_jpeg(jpeg), len(jpeg)

# Frame-Kopf: Magic + Sequenz + Zeitstempel + JPEG.
pkt = pack_frame(7, jpeg, 12345)
assert pkt[:4] == FRAME_MAGIC and len(pkt) == HEADER_SIZE + len(jpeg)
magic, seq, ts = struct.unpack(">4sIQ", pkt[:HEADER_SIZE])
assert magic == FRAME_MAGIC and seq == 7 and ts == 12345
u_seq, u_ts, u_jpeg = unpack_frame(pkt)
assert (u_seq, u_ts, u_jpeg) == (7, 12345, jpeg)

# Rohe JPEGs (Polling-Fallback) bleiben akzeptiert.
assert unpack_frame(jpeg) == (-1, 0, jpeg)

# Ungueltige/abgeschnittene Daten werden verworfen.
assert unpack_frame(b"") == (-1, 0, b"")
assert unpack_frame(b"kein bild") == (-1, 0, b"")
assert unpack_frame(pkt[:HEADER_SIZE + 50]) == (-1, 0, b"")
bad = bytearray(pkt)
bad[-2:] = b"\x00\x00"
assert unpack_frame(bytes(bad)) == (-1, 0, b"")
try:
    pack_frame(1, b"nicht jpeg")
    raise AssertionError("pack_frame akzeptierte ungueltiges JPEG")
except ValueError:
    pass

# Capture-Validierung: normale/schwarze/leere Bilder.
ok, reason = validate_capture_image(img)
assert ok, reason
assert image_black_ratio(img) < 0.01
black = Image.new("RGB", (320, 120), (0, 0, 0))
ok, reason = validate_capture_image(black)
assert not ok and "schwarz" in reason.lower(), (ok, reason)
ok, reason = validate_capture_image(Image.new("RGB", (10, 10), (90, 90, 90)))
assert not ok and "groesse" in reason.lower(), (ok, reason)

# Client ist eingebunden: Empfänger-Modul vor app.js, app.js nutzt die Pipeline.
index = open("jarvis/bridge/static/index.html", encoding="utf-8").read()
pos_receiver = index.find("/static/screen-receiver.js")
pos_app = index.find("/static/app.js")
assert 0 <= pos_receiver < pos_app, (pos_receiver, pos_app)
app_js = open("jarvis/bridge/static/app.js", encoding="utf-8").read()
for needle in (
    "JarvisScreenReceiver.parseScreenPacket",
    "LatestFramePipeline",
    "handleScreenFrame(ev.data)",
    "screenBackCanvas",
    "drawImage(screenBackCanvas, 0, 0)",
    "screenPipeline.reset()",
):
    assert needle in app_js, needle
# Kein Frame-Verwerfen mehr waehrend der Dekodierung.
assert "screenBlobBusy" not in app_js
receiver = open("jarvis/bridge/static/screen-receiver.js", encoding="utf-8").read()
assert "seq <= this.lastSeq" in receiver
assert "this.pending" in receiver

# Verhalten der Client-Pipeline in Node: Seq-Drop, Pending-Ersetzen, Fehlerbild
# aendert das sichtbare Bild nicht, Reset verwirft laufende Ergebnisse.
import shutil
import subprocess

node_bin = shutil.which("node")
if node_bin:
    node_script = r'''
const assert = require("assert");
const R = require("./jarvis/bridge/static/screen-receiver.js");
const jpeg = Buffer.concat([
  Buffer.from([0xff, 0xd8]), Buffer.alloc(200), Buffer.from([0xff, 0xd9]),
]);
const parsed = R.parseScreenPacket(jpeg);
assert.strictEqual(parsed.valid, true);
assert.strictEqual(parsed.seq, -1);
assert.strictEqual(R.parseScreenPacket(Buffer.from("kaputt")).valid, false);
const tick = () => new Promise((r) => setTimeout(r, 0));
(async () => {
  const calls = [];
  const pipe = new R.LatestFramePipeline({
    decodeDraw: (item) => new Promise((resolve, reject) => {
      calls.push({ item, resolve, reject });
    }),
  });
  const mk = (seq) => ({ seq, blob: { size: 10 }, bytes: 10 });
  assert.strictEqual(pipe.push(mk(1)), true);
  assert.strictEqual(pipe.busy, true);
  assert.strictEqual(calls.length, 1);
  assert.strictEqual(pipe.push(mk(2)), true);
  assert.strictEqual(pipe.push(mk(3)), true);
  assert.strictEqual(pipe.stats.droppedStale, 1);
  assert.strictEqual(pipe.pending.seq, 3);
  calls[0].resolve(true);
  await tick();
  assert.strictEqual(pipe.stats.displayed, 1);
  assert.strictEqual(calls.length, 2);
  assert.strictEqual(calls[1].item.seq, 3);
  assert.strictEqual(pipe.stats.lastShownSeq, 1);
  calls[1].resolve(true);
  await tick();
  assert.strictEqual(pipe.stats.displayed, 2);
  assert.strictEqual(pipe.stats.lastShownSeq, 3);
  assert.strictEqual(pipe.push(mk(3)), false);
  assert.strictEqual(pipe.stats.droppedOutOfOrder, 1);
  assert.strictEqual(pipe.push({ seq: 4 }), false);
  assert.strictEqual(pipe.stats.droppedInvalid, 1);
  assert.strictEqual(pipe.push(mk(4)), true);
  calls[2].resolve(false);
  await tick();
  assert.strictEqual(pipe.stats.droppedInvalid, 2);
  assert.strictEqual(pipe.stats.lastShownSeq, 3);
  assert.strictEqual(pipe.push(mk(5)), true);
  calls[3].reject(new Error("decode"));
  await tick();
  assert.strictEqual(pipe.stats.decodeErrors, 1);
  assert.strictEqual(pipe.stats.lastShownSeq, 3);
  assert.strictEqual(pipe.push(mk(6)), true);
  assert.strictEqual(pipe.push(mk(7)), true);
  pipe.reset();
  calls[4].resolve(true);
  await tick();
  assert.strictEqual(pipe.stats.displayed, 0);
  assert.strictEqual(pipe.lastSeq, -1);
  assert.strictEqual(pipe.busy, false);
  assert.strictEqual(pipe.pending, null);
  console.log("NODE_PIPELINE_OK");
})().catch((err) => { console.error(err); process.exit(1); });
'''
    res = subprocess.run([node_bin, "-e", node_script],
                         capture_output=True, text=True, timeout=20)
    assert res.returncode == 0 and "NODE_PIPELINE_OK" in res.stdout, (
        res.returncode, res.stdout, res.stderr)
    print("Client-Pipeline Node-Test OK")
else:
    print("Node nicht verfuegbar - Client-Pipeline-Verhaltenstest uebersprungen")

# WebRTC-Producer verwirft schwarze Frames (gleiche Schwelle wie MJPEG).
try:
    import numpy as np
    from jarvis.bridge.rtc_screen import _rtc_frame_usable

    assert not _rtc_frame_usable(np.zeros((32, 32, 3), dtype=np.uint8))
    assert _rtc_frame_usable(np.full((32, 32, 3), (60, 90, 220), dtype=np.uint8))
    print("RTC-Schwarzfilter OK")
except ImportError as exc:
    print(f"RTC-Schwarzfilter uebersprungen (Import): {exc}")

print("Aufgabe C Stream-Tests OK")
