/* Tray-Widget: kompakte Live-Uebersicht, fragt den Rust-Befehl tray_widget_state. */
(function () {
  const invoke = window.__TAURI__ && window.__TAURI__.core && window.__TAURI__.core.invoke;
  const $ = (id) => document.getElementById(id);
  let busy = false;
  let confirmKey = "";
  // Letzten Stand merken: unveraenderte 600-ms-Abfragen loesen dann kein
  // DOM-Update und keinen Neuaufbau des Nachrichtenfelds aus.
  let lastKey = "";

  function text(v) {
    return v == null ? "" : String(v);
  }

  function render(payload) {
    const state = (payload && payload.state) || {};
    const act = (payload && payload.activity) || {};
    const peak = Math.max(0, Math.min(32768, Number(act.mic_peak || state.mic?.peak || 0)));
    // Pegel-Balken laeuft bei jeder Abfrage mit, der Rest nur bei Aenderung.
    $("micBar").style.width = Math.min(100, Math.round(peak / 32768 * 100)) + "%";
    const key = JSON.stringify([
      act.status_label, act.status, act.detail, act.last_reply, act.last_user,
      act.confirm, act.confirm_key, act.confirm_message,
    ]);
    if (key === lastKey) return;
    lastKey = key;
    const dot = $("dot");
    const status = text(act.status_label || "Bereit");
    $("status").textContent = status;
    dot.className = "dot " + (act.status === "confirm" ? "confirm" :
      act.status === "working" || act.status === "thinking" ? "working" :
      act.status === "speaking" ? "speaking" : "");
    $("detail").textContent = text(act.detail || "");
    const msg = $("msg");
    const whoText = act.last_reply ? "Jarvis" : (act.last_user ? "Du" : "");
    const bodyText = text(act.last_reply || act.last_user || "");
    if (whoText) {
      // Nur neu aufbauen, wenn sich Absender oder Text geaendert haben.
      if (msg.dataset.who !== whoText || msg.dataset.body !== bodyText) {
        msg.dataset.who = whoText;
        msg.dataset.body = bodyText;
        msg.textContent = "";
        const who = document.createElement("span");
        who.className = "who";
        who.textContent = whoText;
        msg.appendChild(who);
        msg.appendChild(document.createTextNode(bodyText));
      }
    } else {
      msg.dataset.who = "";
      msg.dataset.body = "";
      msg.textContent = "Noch keine Nachricht.";
    }
    const confirm = $("confirm");
    const isConfirm = Boolean(act.confirm);
    confirmKey = text(act.confirm_key || "");
    confirm.classList.toggle("hidden", !isConfirm);
    if (isConfirm) {
      $("confirmMsg").textContent = text(act.confirm_message || "Aktion bestätigen?");
    }
  }

  async function refresh() {
    if (busy || !invoke) return;
    busy = true;
    try {
      const raw = await invoke("tray_widget_state");
      const payload = typeof raw === "string" ? JSON.parse(raw) : raw;
      if (payload && payload.ok === false) {
        lastKey = "";
        $("status").textContent = "Backend startet …";
        $("detail").textContent = text(payload.error || "");
        return;
      }
      render(payload || {});
    } catch (err) {
      lastKey = "";
      $("status").textContent = "Nicht verbunden";
      $("detail").textContent = "Backend antwortet nicht.";
    } finally {
      busy = false;
    }
  }

  async function action(name, extra) {
    if (!invoke) return;
    try {
      await invoke("tray_widget_action", Object.assign({ action: name }, extra || {}));
      setTimeout(refresh, 120);
    } catch (_) { /* Anzeige aktualisiert beim naechsten Poll */ }
  }

  $("confirmYes").addEventListener("click", () => action("confirm_yes", { key: confirmKey }));
  $("confirmNo").addEventListener("click", () => action("confirm_no", { key: confirmKey }));
  $("listen").addEventListener("click", () => action("listen"));
  $("stop").addEventListener("click", () => action("stop"));
  $("open").addEventListener("click", () => {
    if (invoke) invoke("open_main_from_widget").catch(() => {});
  });
  function hide() {
    if (invoke) invoke("hide_tray_widget").catch(() => {});
  }
  $("close").addEventListener("click", hide);
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") hide();
  });

  // Kopfzeile ziehen: verschiebt das Layer-Shell-Widget per Rust-Befehl.
  const header = document.querySelector("header");
  let drag = null;
  let dragAcc = { dx: 0, dy: 0 };
  let dragScheduled = false;
  function flushDrag() {
    dragScheduled = false;
    if (!invoke || (!dragAcc.dx && !dragAcc.dy)) return;
    const delta = { dx: dragAcc.dx, dy: dragAcc.dy };
    dragAcc = { dx: 0, dy: 0 };
    invoke("move_tray_widget", delta).catch(() => {});
  }
  if (header) {
    header.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0) return;
      if (ev.target && ev.target.closest && ev.target.closest("button")) return;
      const hasScreen = ev.screenX !== 0 || ev.screenY !== 0;
      drag = { hasScreen: hasScreen, sx: ev.screenX, sy: ev.screenY, id: ev.pointerId };
      try { header.setPointerCapture(ev.pointerId); } catch (_) {}
      header.style.cursor = "grabbing";
      ev.preventDefault();
    });
    header.addEventListener("pointermove", (ev) => {
      if (!drag) return;
      let dx = 0;
      let dy = 0;
      if (drag.hasScreen) {
        dx = ev.screenX - drag.sx;
        dy = ev.screenY - drag.sy;
        drag.sx = ev.screenX;
        drag.sy = ev.screenY;
      } else {
        dx = ev.movementX || 0;
        dy = ev.movementY || 0;
      }
      if (!dx && !dy) return;
      dragAcc.dx += dx;
      dragAcc.dy += dy;
      if (!dragScheduled) {
        dragScheduled = true;
        requestAnimationFrame(flushDrag);
      }
    });
    const endDrag = () => {
      if (!drag) return;
      drag = null;
      header.style.cursor = "";
      flushDrag();
    };
    header.addEventListener("pointerup", endDrag);
    header.addEventListener("pointercancel", endDrag);
    header.addEventListener("lostpointercapture", endDrag);
  }

  window.__jarvisRefresh = refresh;
  refresh();
  setInterval(refresh, 600);
})();
