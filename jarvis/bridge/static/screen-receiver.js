/* Empfänger-Logik fuer den PC-Bildschirmstream (MJPEG-WebSocket + Canvas).
 *
 * - parseScreenPacket(): liest das Binaerformat "JFRM" + seq + ts + JPEG
 *   (und akzeptiert weiterhin rohe JPEGs vom /api/screen-Fallback).
 * - LatestFramePipeline: genau ein Frame wird dekodiert/gezeichnet; waehrend
 *   der Dekodierung wird hoechstens EIN neuer Frame vorgemerkt (der jeweils
 *   neueste). Aeltere Frames werden verworfen, statt sie spaeter (veraltet)
 *   abzuspielen. Fehlerhafte Frames aendern das sichtbare Bild nicht.
 */
(function (root) {
  "use strict";

  const MAGIC = [0x4a, 0x46, 0x52, 0x4d]; // "JFRM"
  const HEADER_SIZE = 16;
  const MIN_JPEG = 200;

  function toUint8(data) {
    if (data instanceof Uint8Array) return data;
    if (data instanceof ArrayBuffer) return new Uint8Array(data);
    if (data && ArrayBuffer.isView(data)) {
      return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
    }
    return null;
  }

  function parseScreenPacket(data) {
    const u8 = toUint8(data);
    if (!u8 || u8.length < 4) return { valid: false, reason: "kurz" };
    const hasMagic = u8[0] === MAGIC[0] && u8[1] === MAGIC[1] &&
      u8[2] === MAGIC[2] && u8[3] === MAGIC[3];
    if (hasMagic) {
      if (u8.length < HEADER_SIZE + MIN_JPEG) {
        return { valid: false, reason: "kopf" };
      }
      const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
      const seq = dv.getUint32(4, false);
      const hi = dv.getUint32(8, false);
      const lo = dv.getUint32(12, false);
      const ts = hi * 4294967296 + lo;
      const jpeg = u8.subarray(HEADER_SIZE);
      if (!isJpeg(jpeg)) return { valid: false, reason: "jpeg" };
      return { valid: true, seq: seq, ts: ts, jpeg: jpeg, legacy: false };
    }
    if (u8[0] === 0xff && u8[1] === 0xd8 && u8.length >= MIN_JPEG) {
      return { valid: true, seq: -1, ts: 0, jpeg: u8, legacy: true };
    }
    return { valid: false, reason: "format" };
  }

  function isJpeg(u8) {
    if (!u8 || u8.length < MIN_JPEG) return false;
    if (u8[0] !== 0xff || u8[1] !== 0xd8) return false;
    const n = u8.length;
    return u8[n - 2] === 0xff && u8[n - 1] === 0xd9;
  }

  class LatestFramePipeline {
    constructor(opts) {
      opts = opts || {};
      this.decodeDraw = opts.decodeDraw;
      this.onStats = opts.onStats || null;
      this.generation = 0;
      this.reset();
    }

    reset() {
      this.generation = (this.generation || 0) + 1;
      this.busy = false;
      this.pending = null;
      this.lastSeq = -1;
      this.stats = {
        received: 0,
        displayed: 0,
        droppedStale: 0,
        droppedOutOfOrder: 0,
        droppedInvalid: 0,
        decodeErrors: 0,
        cancelled: 0,
        lastSeq: -1,
        lastShownSeq: -1,
        lastPayloadBytes: 0,
      };
      this._changed();
    }

    snapshot() {
      return Object.assign({}, this.stats, {
        busy: this.busy,
        hasPending: Boolean(this.pending),
      });
    }

    _changed() {
      if (this.onStats) {
        try { this.onStats(this.snapshot()); } catch (_) { /* egal */ }
      }
    }

    push(item) {
      this.stats.received++;
      if (!item || !item.blob) {
        this.stats.droppedInvalid++;
        this._changed();
        return false;
      }
      const seq = typeof item.seq === "number" ? item.seq : -1;
      if (seq >= 0) {
        if (seq <= this.lastSeq) {
          this.stats.droppedOutOfOrder++;
          this._changed();
          return false;
        }
      }
      if (this.busy) {
        // Nur EIN vorgemerkter Frame; ein neuerer ersetzt den alten.
        // So wird nie eine Reihe veralteter Frames nacheinander abgespielt.
        if (this.pending) this.stats.droppedStale++;
        this.pending = item;
        this._changed();
        return true;
      }
      this._start(item);
      return true;
    }

    async _start(item) {
      const gen = this.generation;
      this.busy = true;
      this.stats.lastSeq = (typeof item.seq === "number" ? item.seq : -1);
      this._changed();
      let result = false;
      try {
        result = await this.decodeDraw(item);
      } catch (_) {
        this.stats.decodeErrors++;
        result = false;
      }
      if (gen !== this.generation) return;
      if (result === true) {
        this.stats.displayed++;
        if (typeof item.seq === "number" && item.seq >= 0) {
          this.lastSeq = item.seq;
          this.stats.lastShownSeq = item.seq;
        }
        this.stats.lastPayloadBytes = Number(item.bytes) ||
          (item.blob && item.blob.size) || 0;
      } else if (result === "cancelled") {
        this.stats.cancelled++;
      } else {
        this.stats.droppedInvalid++;
      }
      this.busy = false;
      const next = this.pending;
      this.pending = null;
      if (next) {
        if (typeof next.seq === "number" && next.seq >= 0 &&
            next.seq <= this.lastSeq) {
          this.stats.droppedOutOfOrder++;
          this._changed();
          return;
        }
        this._start(next);
      } else {
        this._changed();
      }
    }
  }

  root.JarvisScreenReceiver = {
    parseScreenPacket: parseScreenPacket,
    LatestFramePipeline: LatestFramePipeline,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = root.JarvisScreenReceiver;
  }
})(typeof window !== "undefined" ? window : globalThis);
