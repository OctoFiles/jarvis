/* Pop-out-Fenster fuer Handy-Bildschirm und Handy-Kamera (Tauri-Desktop-App).
 *
 * - Wird von Rust als eigenes Fenster mit ?kind=screen|camera geladen.
 * - Bildschirm: lauscht auf /ws/phone-screen und nutzt dieselbe
 *   LatestFramePipeline/Double-Buffer-Anzeige wie das Panel im Hauptfenster.
 * - Kamera: nutzt denselben MJPEG-Stream wie das Hauptfenster.
 * - "Beenden" schliesst nur die Anzeige (Freigabe am Handy laeuft weiter),
 *   raeumt Canvas/Pipeline auf und schliesst das Fenster; Frames bleiben im
 *   Speicher, es wird nie etwas auf die Platte geschrieben.
 * - Endet die Freigabe oder bricht die Verbindung ab, schliesst sich das
 *   Fenster selbst.
 */
(function () {
  "use strict";

  const params = new URLSearchParams(location.search);
  const kind = params.get("kind") === "camera" ? "camera" : "screen";
  const label = kind === "camera" ? "Handy-Kamera" : "Handy-Bildschirm";
  const $ = (id) => document.getElementById(id);

  const titleEl = $("popTitle");
  if (titleEl) titleEl.textContent = label;
  const titleIcon = $("popTitleIcon");
  if (titleIcon && kind === "camera") {
    // Kamera-Symbol statt Handy-Symbol (gleiche Strichstaerke wie die Leiste).
    titleIcon.innerHTML =
      '<path d="M4 8.2h2.6L8 6h8l1.4 2.2H20a1.6 1.6 0 0 1 1.6 1.6v8.4A1.6 1.6 0 0 1 20 19.8H4a1.6 1.6 0 0 1-1.6-1.6V9.8A1.6 1.6 0 0 1 4 8.2Z"/>' +
      '<circle cx="12" cy="13.8" r="3.4"/>';
  }
  document.title = label;

  const canvas = $("popCanvas");
  const camImg = $("popCam");
  const msg = $("popMsg");
  const msgText = $("popMsgText");
  const tauriCore = window.__TAURI__ && window.__TAURI__.core;
  const hostAvailable = !!(tauriCore && typeof tauriCore.invoke === "function");

  function invoke(name, args) {
    try {
      return Promise.resolve(tauriCore.invoke(name, args || {}));
    } catch (err) {
      return Promise.reject(err);
    }
  }

  let closing = false;
  let cleaned = false;
  let ws = null;
  let camTimer = null;
  let pipeline = null;
  let backCanvas = null;
  let bctxCache = null;
  let ctx = null;
  let active = false;
  let topOn = false;
  let fullOn = false;
  let msgShown = true;
  let stats = {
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

  window.__jarvisPopoutStats = () => Object.assign({
    kind: kind,
    active: active,
    closed: closing,
    cleaned: cleaned,
    pipeline: pipeline ? pipeline.snapshot() : null,
  }, stats);

  /* Overlay nur bei echtem Zustandswechsel anfassen (kein Layout-Flackern). */
  function showWaiting(text) {
    if (!msg) return;
    if (msgText) {
      const next = text || "Warte auf Bild \u2026";
      if (msgText.textContent !== next) msgText.textContent = next;
    } else if (msg.textContent !== text) {
      msg.textContent = text || "Warte auf Bild \u2026";
    }
    if (!msgShown) {
      msgShown = true;
      msg.classList.remove("hidden");
    }
  }
  function hideWaiting() {
    if (!msg || !msgShown) return;
    msgShown = false;
    msg.classList.add("hidden");
  }

  function clearDisplay() {
    cleaned = true;
    active = false;
    try {
      if (ws) {
        ws.onmessage = null;
        ws.onerror = null;
        ws.onclose = null;
        try { ws.close(); } catch (_) {}
        ws = null;
      }
    } catch (_) {}
    if (camTimer) { clearInterval(camTimer); camTimer = null; }
    if (pipeline) {
      try { pipeline.reset(); } catch (_) {}
    }
    if (ctx && canvas && canvas.width && canvas.height) {
      try { ctx.clearRect(0, 0, canvas.width, canvas.height); } catch (_) {}
    }
    if (canvas) {
      try { canvas.width = 0; canvas.height = 0; } catch (_) {}
      canvas.classList.add("hidden");
    }
    ctx = null;
    if (backCanvas) {
      try {
        const bctx = bctxCache || backCanvas.getContext("2d");
        if (bctx) bctx.clearRect(0, 0, backCanvas.width, backCanvas.height);
        backCanvas.width = 0; backCanvas.height = 0;
      } catch (_) {}
      backCanvas = null;
      bctxCache = null;
    }
    if (camImg) {
      camImg.onload = null;
      camImg.onerror = null;
      try { camImg.removeAttribute("src"); } catch (_) {}
      camImg.classList.add("hidden");
    }
    showWaiting("Warte auf Bild \u2026");
  }

  function finish(command) {
    if (closing) return;
    closing = true;
    clearDisplay();
    if (hostAvailable) {
      invoke(command || "popout_close", { kind: kind }).catch(() => {});
    } else if (command !== "popout_dock") {
      try { window.close(); } catch (_) {}
    }
  }
  window.__jarvisPopoutClose = finish;

  /* ---------- Bedienleiste ---------- */
  function setBtnLabel(btn, text) {
    if (!btn) return;
    const span = btn.querySelector(".pop-btn-label");
    if (span) span.textContent = text;
    else btn.textContent = text;
  }

  const closeBtn = $("popClose");
  if (closeBtn) closeBtn.addEventListener("click", () => finish("popout_close"));
  const dockBtn = $("popDock");
  if (dockBtn) dockBtn.addEventListener("click", () => finish("popout_dock"));
  const topBtn = $("popTop");
  if (topBtn) {
    topBtn.addEventListener("click", () => {
      if (!hostAvailable) return;
      const next = !topOn;
      invoke("popout_set_always_on_top", { kind: kind, on: next })
        .then((res) => {
          topOn = !!res;
          topBtn.setAttribute("aria-pressed", topOn ? "true" : "false");
          setBtnLabel(topBtn, "Immer im Vordergrund: " + (topOn ? "an" : "aus"));
        })
        .catch(() => {});
    });
  }
  const fullBtn = $("popFull");
  if (fullBtn) {
    fullBtn.addEventListener("click", () => {
      if (!hostAvailable) return;
      invoke("popout_toggle_fullscreen", { kind: kind })
        .then((res) => {
          fullOn = !!res;
          setBtnLabel(fullBtn, fullOn ? "Vollbild aus" : "Vollbild");
          fullBtn.setAttribute("aria-pressed", fullOn ? "true" : "false");
        })
        .catch(() => {});
    });
  }

  window.addEventListener("pagehide", clearDisplay);
  window.addEventListener("beforeunload", clearDisplay);

  /* ---------- Bildschirm: gleiche Pipeline wie das Panel ---------- */
  function decodeFrame(item) {
    return new Promise((resolve) => {
      if (!item || !item.blob || closing) {
        resolve("cancelled");
        return;
      }
      const url = URL.createObjectURL(item.blob);
      const probe = new Image();
      let finished = false;
      const finishDecode = (ok) => {
        if (finished) return;
        finished = true;
        clearTimeout(timer);
        try { URL.revokeObjectURL(url); } catch (_) {}
        if (!ok || !probe.naturalWidth || !probe.naturalHeight || closing) {
          resolve(ok ? "cancelled" : false);
          return;
        }
        try {
          const w = probe.naturalWidth || probe.width;
          const h = probe.naturalHeight || probe.height;
          if (!backCanvas) {
            backCanvas = document.createElement("canvas");
            bctxCache = null;
          }
          if (backCanvas.width !== w || backCanvas.height !== h) {
            backCanvas.width = w;
            backCanvas.height = h;
          }
          if (!bctxCache) {
            bctxCache = backCanvas.getContext("2d", { alpha: false });
          }
          const bctx = bctxCache;
          if (!bctx) { resolve(false); return; }
          bctx.drawImage(probe, 0, 0, w, h);
          if (!canvas) { resolve(false); return; }
          if (canvas.width !== w || canvas.height !== h) {
            canvas.width = w;
            canvas.height = h;
          }
          if (!ctx) ctx = canvas.getContext("2d", { alpha: false });
          if (!ctx) { resolve(false); return; }
          // Doppelpuffer: sichtbares Canvas nur komplett mit fertigem Bild tauschen.
          ctx.drawImage(backCanvas, 0, 0);
          canvas.classList.remove("hidden");
          hideWaiting();
          resolve(true);
        } catch (_) {
          resolve(false);
        }
      };
      const timer = setTimeout(() => finishDecode(false), 1800);
      probe.onload = () => finishDecode(true);
      probe.onerror = () => finishDecode(false);
      probe.src = url;
      if (probe.decode) probe.decode().then(() => finishDecode(true)).catch(() => {});
    });
  }

  function ensurePipeline() {
    if (!pipeline && window.JarvisScreenReceiver) {
      pipeline = new window.JarvisScreenReceiver.LatestFramePipeline({
        decodeDraw: decodeFrame,
        onStats: (snap) => { stats = Object.assign({}, snap); },
      });
    }
    return pipeline;
  }

  function handleScreenFrame(data) {
    if (closing || !window.JarvisScreenReceiver) return;
    const pkt = window.JarvisScreenReceiver.parseScreenPacket(data);
    if (!pkt || !pkt.valid) return;
    active = true;
    const pipe = ensurePipeline();
    if (!pipe) return;
    pipe.push({
      seq: pkt.seq,
      ts: pkt.ts,
      blob: new Blob([pkt.jpeg], { type: "image/jpeg" }),
      bytes: pkt.jpeg.byteLength,
    });
  }

  function onScreenMessage(ev) {
    if (closing) return;
    if (typeof ev.data === "string") {
      let d = null;
      try { d = JSON.parse(ev.data); } catch (_) { return; }
      if (!d || typeof d !== "object") return;
      if (d.type === "state") {
        if (d.active) {
          active = true;
          if (canvas && canvas.classList.contains("hidden")) {
            showWaiting("Warte auf Bild \u2026");
          }
        } else {
          // Freigabe ended: Fenster verschwindet automatisch.
          finish("popout_close");
        }
      }
      return;
    }
    if (ev.data instanceof ArrayBuffer ||
        (ArrayBuffer.isView && ArrayBuffer.isView(ev.data))) {
      handleScreenFrame(ev.data);
    }
  }

  function startScreen() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    let sock;
    try {
      sock = new WebSocket(proto + "//" + location.host + "/ws/phone-screen");
    } catch (_) {
      finish("popout_close");
      return;
    }
    ws = sock;
    sock.binaryType = "arraybuffer";
    sock.onopen = () => { if (!closing) showWaiting("Verbinde mit dem Handy \u2026"); };
    sock.onmessage = onScreenMessage;
    sock.onerror = () => { try { sock.close(); } catch (_) {} };
    sock.onclose = () => {
      if (ws !== sock || closing) return;
      ws = null;
      // Verbindung abgebrochen (Server weg/Trennung): Fenster schliessen.
      finish("popout_close");
    };
  }

  /* ---------- Kamera: gleicher Stream wie im Hauptfenster ---------- */
  function startCamera() {
    showWaiting("Verbinde mit der Handy-Kamera \u2026");
    let first = true;
    let pollBusy = false;
    const poll = async () => {
      if (closing || pollBusy) return;
      pollBusy = true;
      try {
        // Nur ein leichter Status-Check; die Bilddaten kommen aus dem
        // MJPEG-Stream unten, nicht aus diesem Poll.
        const res = await fetch("/api/camera/frame.jpg?t=" + Date.now(), {
          method: "HEAD", cache: "no-store",
        });
        if (closing) return;
        if (res.status === 200) {
          active = true;
          if (first && camImg) {
            first = false;
            camImg.onload = () => {
              if (closing) return;
              camImg.classList.remove("hidden");
              hideWaiting();
            };
            camImg.onerror = () => finish("popout_close");
            camImg.src = "/api/camera/stream.mjpg?t=" + Date.now();
          }
        } else {
          finish("popout_close");
        }
      } catch (_) {
        finish("popout_close");
      } finally {
        pollBusy = false;
      }
    };
    poll();
    camTimer = setInterval(poll, 500);
  }

  if (kind === "camera") {
    startCamera();
  } else {
    startScreen();
  }
})();
