/* Steuerung der Pop-out-Fenster aus dem Hauptfenster (Tauri-Desktop-App).
 *
 * Nur aktiv, wenn die Seite in der Tauri-Huelle mit __TAURI__ laeuft. Im
 * normalen Browser/am Handy bleiben Panel und Kamera-Bild wie bisher.
 */
(function () {
  "use strict";

  const core = window.__TAURI__ && window.__TAURI__.core;
  const eventApi = window.__TAURI__ && window.__TAURI__.event;
  const invokeFn = core && typeof core.invoke === "function" ? core.invoke : null;
  const labels = { screen: "Handy-Bildschirm", camera: "Handy-Kamera" };
  const callbacks = { closed: [], dock: [], open: [] };
  let bar = null;
  let barVisible = false;
  let attachQueued = false;
  const buttons = {};
  const visible = { screen: false, camera: false };

  const ICONS = {
    screen:
      '<svg class="pop-host-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<rect x="6" y="2.75" width="12" height="18.5" rx="2.6"/><path d="M10.5 18.5h3"/></svg>',
    camera:
      '<svg class="pop-host-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M4 8.2h2.6L8 6h8l1.4 2.2H20a1.6 1.6 0 0 1 1.6 1.6v8.4A1.6 1.6 0 0 1 20 19.8H4a1.6 1.6 0 0 1-1.6-1.6V9.8A1.6 1.6 0 0 1 4 8.2Z"/><circle cx="12" cy="13.8" r="3.4"/></svg>',
    popout:
      '<svg class="pop-host-ico pop-host-ico-end" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M13 5h6v14h-6"/><path d="M5 12h9"/><path d="m10.5 8.5 3.5 3.5-3.5 3.5"/></svg>',
  };

  function available() {
    return typeof invokeFn === "function";
  }

  function invoke(name, args) {
    try {
      return Promise.resolve(invokeFn(name, args || {}));
    } catch (err) {
      return Promise.reject(err);
    }
  }

  function emit(type, kind) {
    for (const cb of callbacks[type]) {
      try { cb(kind); } catch (_) {}
    }
  }

  function applyBar() {
    if (!bar) return;
    const any = visible.screen || visible.camera;
    if (any === barVisible) return;
    barVisible = any;
    bar.classList.toggle("hidden", !any);
  }

  function updateBar() {
    // Der Stilwechsel ist billig und nur bei echtem Zustandswechsel aktiv;
    // direkt anwenden, damit die Leiste nie einen Frame hinterherhaengt.
    applyBar();
  }

  function ensureBar() {
    if (bar) return bar;
    if (!document.body) return null;
    if (attachQueued) return null;
    bar = document.createElement("div");
    bar.id = "phonePopoutBar";
    bar.className = "phone-popout-bar hidden";
    bar.setAttribute("role", "region");
    bar.setAttribute("aria-label", "Handy-Anzeige als Fenster");
    for (const kind of ["screen", "camera"]) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.id = kind === "screen" ? "popoutOpenScreen" : "popoutOpenCamera";
      btn.dataset.kind = kind;
      btn.innerHTML = ICONS[kind] +
        '<span class="pop-host-label">' + labels[kind] + " als Fenster \u00f6ffnen</span>" +
        ICONS.popout;
      btn.title = labels[kind] + " als eigenes Fenster \u00f6ffnen";
      btn.addEventListener("click", () => {
        emit("open", kind);
        invoke("open_phone_popout", { kind: kind }).catch(() => {});
      });
      if (!visible[kind]) btn.classList.add("hidden");
      bar.appendChild(btn);
      buttons[kind] = btn;
    }
    document.body.appendChild(bar);
    return bar;
  }

  // Falls das Skript vor dem Body-Ende laeuft: Leiste nachziehen, sobald da.
  if (!document.body) {
    attachQueued = true;
    const start = () => {
      attachQueued = false;
      if (document.body) ensureBar();
    };
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", start, { once: true });
    } else {
      Promise.resolve().then(start);
    }
  }

  function setButton(kind, show) {
    if (!(kind in labels)) return;
    const next = Boolean(show);
    if (visible[kind] === next && buttons[kind]) return;
    visible[kind] = next;
    const container = ensureBar();
    const btn = container ? buttons[kind] : null;
    if (!btn) return;
    btn.classList.toggle("hidden", !next);
    updateBar();
  }

  function onClosed(cb) { callbacks.closed.push(cb); }
  function onDock(cb) { callbacks.dock.push(cb); }
  function onOpenRequest(cb) { callbacks.open.push(cb); }

  if (available() && eventApi && typeof eventApi.listen === "function") {
    const payloadKind = (ev) => (ev && ev.payload ? ev.payload : ev);
    eventApi.listen("phone-popout-closed", (ev) => emit("closed", payloadKind(ev)))
      .catch(() => {});
    eventApi.listen("phone-popout-dock", (ev) => emit("dock", payloadKind(ev)))
      .catch(() => {});
  }

  window.JarvisPhonePopoutHost = {
    available: available,
    labels: labels,
    open: (kind) => invoke("open_phone_popout", { kind: kind }),
    close: (kind) => invoke("close_phone_popout", { kind: kind }),
    setButton: setButton,
    onClosed: onClosed,
    onDock: onDock,
    onOpenRequest: onOpenRequest,
  };
})();
