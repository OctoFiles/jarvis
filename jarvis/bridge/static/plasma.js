"use strict";

/* Desktop-Skin fuer Tauri: alte Plasma-Buehne, ohne die Handy-Weboberflaeche
   zu veraendern. Wird nur mit ?ui=plasma geladen. */
(() => {
  const params = new URLSearchParams(location.search);
  if (params.get("ui") !== "plasma") return;

  document.body.classList.add("plasma");

  const $ = (id) => document.getElementById(id);
  const app = $("app");
  const chat = $("chat");
  const send = $("send");
  if (!app || !chat || !send) return;

  /* ---------- Buehne, Kern, Menue ---------- */
  const canvas = document.createElement("canvas");
  canvas.id = "plasmaCanvas";
  app.prepend(canvas);

  const coreHit = document.createElement("button");
  coreHit.id = "plasmaHit";
  coreHit.type = "button";
  coreHit.title = "Schnellmenue";
  coreHit.setAttribute("aria-label", "Schnellmenue oeffnen");
  app.appendChild(coreHit);

  const menu = document.createElement("div");
  menu.id = "plasmaMenu";
  const menuActions = [
    ["micBtn", "\u25CF", "Sprachaufnahme"],
    ["voice", "\u25CB", "Sprachsteuerung / Wake-Word"],
    ["mode", "API", "Zwischen Local und API wechseln"],
    ["data", "\u25A4", "Systemdaten"],
    ["ttsBtn", "\u266B", "Vorlesen an/aus"],
    ["settings", "\u2699", "Einstellungen"],
    ["zen", "\u263E", "Ruhemodus"],
    ["stop", "\u25A0", "Sofort stoppen"],
    ["history", "\u2303", "Chat-Historie"],
  ];
  menuActions.forEach(([target, icon, title]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.target = target;
    button.title = title;
    button.setAttribute("aria-label", title);
    button.textContent = icon;
    menu.appendChild(button);
  });
  app.appendChild(menu);

  /* ---------- Verlauf rechts ---------- */
  const scrim = document.createElement("div");
  scrim.id = "plasmaScrim";
  app.appendChild(scrim);

  const drawer = document.createElement("aside");
  drawer.id = "historyDrawer";
  drawer.setAttribute("aria-label", "Verlauf");
  const head = document.createElement("div");
  head.id = "drawerHead";
  head.innerHTML = "<span>CHAT-HISTORIE</span>";
  const close = document.createElement("button");
  close.id = "drawerClose";
  close.type = "button";
  close.title = "Verlauf schliessen";
  close.setAttribute("aria-label", "Verlauf schliessen");
  close.innerHTML = "&times;";
  head.appendChild(close);
  drawer.appendChild(head);
  app.insertBefore(drawer, chat);
  drawer.appendChild(chat);

  /* ---------- Verlaufsknopf in der Eingabe ---------- */
  const historyBtn = document.createElement("button");
  historyBtn.id = "historyBtn";
  historyBtn.className = "history-btn";
  historyBtn.type = "button";
  historyBtn.title = "Verlauf anzeigen";
  historyBtn.setAttribute("aria-label", "Verlauf anzeigen");
  historyBtn.innerHTML = "&#8963;";
  send.insertAdjacentElement("afterend", historyBtn);

  function setDrawer(open) {
    document.body.classList.toggle("drawer-open", open);
    if (open) {
      chat.scrollTop = chat.scrollHeight;
    }
  }

  historyBtn.addEventListener("click", () => setDrawer(!document.body.classList.contains("drawer-open")));
  close.addEventListener("click", () => setDrawer(false));
  scrim.addEventListener("click", () => setDrawer(false));
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      setDrawer(false);
      closeMenu();
    }
  });

  /* ---------- Menue ---------- */
  function closeMenu() {
    document.body.classList.remove("menu-open");
  }

  coreHit.addEventListener("click", () => {
    if (document.body.classList.contains("zen")) {
      document.body.classList.remove("zen");
      return;
    }
    document.body.classList.toggle("menu-open");
  });

  menu.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-target]");
    if (!button) return;
    event.stopPropagation();
    const target = button.dataset.target;
    closeMenu();
    if (target === "history") {
      setDrawer(true);
      return;
    }
    if (target === "zen") {
      setDrawer(false);
      document.body.classList.add("zen");
      return;
    }
    if (["mode", "voice", "data", "settings", "stop"].includes(target)) {
      window.dispatchEvent(new CustomEvent(`plasma:${target}`));
      return;
    }
    const targetButton = $(target);
    if (targetButton) targetButton.click();
  });

  document.addEventListener("click", (event) => {
    if (document.body.classList.contains("zen")) {
      document.body.classList.remove("zen");
      return;
    }
    if (!document.body.classList.contains("menu-open")) return;
    if (event.target.closest("#plasmaMenu") || event.target.closest("#plasmaHit")) return;
    closeMenu();
  });

  /* ---------- Geometrie ---------- */
  let centerX = window.innerWidth / 2;
  let centerY = window.innerHeight * 0.48;
  let coreRadius = Math.min(window.innerWidth, window.innerHeight) * 0.23;

  function layout() {
    const width = window.innerWidth;
    const height = window.innerHeight;
    centerX = width / 2;
    centerY = height * 0.48;
    coreRadius = Math.min(width, height) * 0.23;
    document.documentElement.style.setProperty("--core-size", `${coreRadius * 2}px`);

    const buttons = [...menu.querySelectorAll("button")];
    const radius = Math.min(width, height) * 0.31;
    const start = (-150 * Math.PI) / 180;
    const step = (300 * Math.PI) / 180 / Math.max(1, buttons.length);
    buttons.forEach((button, index) => {
      const angle = start + step * index;
      button.style.left = `${centerX + Math.cos(angle) * radius}px`;
      button.style.top = `${centerY + Math.sin(angle) * radius}px`;
    });
    resizeCanvas();
  }

  /* ---------- Plasma-Kern ---------- */
  const context = canvas.getContext("2d");
  let dpr = 1;

  function resizeCanvas() {
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.floor(window.innerWidth * dpr);
    canvas.height = Math.floor(window.innerHeight * dpr);
    canvas.style.width = `${window.innerWidth}px`;
    canvas.style.height = `${window.innerHeight}px`;
    if (context) context.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function micLevel() {
    // Nur waehrend einer echten Aufnahme reagieren. Im Standby bleibt der
    // Kern ruhig, auch wenn ein alter Pegelwert nachkommt.
    if (!document.body.classList.contains("voice-live")) return 0;
    return Math.min(1, (window.__jarvisLevel || 0) * 4);
  }

  function tempo() {
    const live = micLevel();
    if (document.body.classList.contains("speaking")) return [3.0, 0.18];
    if (document.body.classList.contains("thinking")) return [1.6, 0.08];
    // Live-Pegel: der Kern pulsiert mit der Stimme mit.
    if (live > 0.04) return [1.2 + live * 2.4, 0.09 + live * 0.16];
    if (document.body.classList.contains("recording")) return [1.2, 0.09];
    // Standby: sehr ruhiges, langsames Atmen statt sichtbarem Pulsieren.
    return [0.35, 0.03];
  }

  const particles = Array.from({ length: 72 }, (_, index) => {
    const seed = (index * 104729) % 1000 / 1000;
    return {
      angle: seed * Math.PI * 2,
      distance: 0.58 + ((index * 37) % 100) / 100 * 0.95,
      size: 0.6 + ((index * 13) % 10) / 10 * 1.5,
      phase: seed * Math.PI * 2,
    };
  });

  function draw(time) {
    if (!context) return;
    const width = window.innerWidth;
    const height = window.innerHeight;
    const [frequency, amplitude] = tempo();
    const pulse = 1 + Math.sin((time / 1000) * Math.PI * 2 * frequency) * amplitude;
    const radius = coreRadius * pulse * (1 + micLevel() * 0.22);

    context.clearRect(0, 0, width, height);
    context.fillStyle = "#050403";
    context.fillRect(0, 0, width, height);

    // Feine Achsen wie auf der alten Buehne.
    context.save();
    context.strokeStyle = "rgba(255, 154, 46, .07)";
    context.lineWidth = 1;
    context.beginPath();
    context.moveTo(0, centerY + .5);
    context.lineTo(width, centerY + .5);
    context.moveTo(centerX + .5, 0);
    context.lineTo(centerX + .5, height);
    context.stroke();
    context.restore();

    // Aeusserer Schein.
    const glow = context.createRadialGradient(centerX, centerY, 0, centerX, centerY, radius * 3.4);
    glow.addColorStop(0, "rgba(255, 214, 160, .22)");
    glow.addColorStop(.18, "rgba(255, 154, 46, .18)");
    glow.addColorStop(.42, "rgba(232, 118, 26, .09)");
    glow.addColorStop(.72, "rgba(138, 61, 5, .025)");
    glow.addColorStop(1, "rgba(0, 0, 0, 0)");
    context.fillStyle = glow;
    context.fillRect(0, 0, width, height);

    // Ringe und Bogen.
    context.save();
    context.translate(centerX, centerY);
    context.rotate((time / 1000) * .035);
    for (let index = 0; index < 5; index += 1) {
      const ring = radius * (1.24 + index * .23);
      context.beginPath();
      context.arc(0, 0, ring, -2.55 + index * .37, 1.75 + index * .37);
      context.strokeStyle = `rgba(255, 154, 46, ${.20 - index * .025})`;
      context.lineWidth = index === 0 ? 1.2 : .8;
      context.stroke();
    }
    for (let index = 0; index < 28; index += 1) {
      const angle = (index / 28) * Math.PI * 2;
      const inner = radius * 1.62;
      const outer = radius * (index % 3 === 0 ? 1.82 : 1.71);
      context.beginPath();
      context.moveTo(Math.cos(angle) * inner, Math.sin(angle) * inner);
      context.lineTo(Math.cos(angle) * outer, Math.sin(angle) * outer);
      context.strokeStyle = `rgba(255, 154, 46, ${index % 3 === 0 ? .27 : .12})`;
      context.lineWidth = index % 3 === 0 ? 1.1 : .7;
      context.stroke();
    }
    context.restore();

    // Partikel.
    particles.forEach((particle, index) => {
      const angle = particle.angle + (time / 1000) * (index % 2 ? .02 : -.014);
      const distance = radius * particle.distance;
      const x = centerX + Math.cos(angle) * distance;
      const y = centerY + Math.sin(angle) * distance;
      const alpha = .18 + .18 * (0.5 + 0.5 * Math.sin((time / 1000) * .9 + particle.phase));
      context.beginPath();
      context.arc(x, y, particle.size, 0, Math.PI * 2);
      context.fillStyle = `rgba(255, 196, 107, ${alpha})`;
      context.fill();
    });

    // Kern.
    const core = context.createRadialGradient(centerX - radius * .15, centerY - radius * .18, 0, centerX, centerY, radius);
    core.addColorStop(0, "rgba(255, 250, 235, 1)");
    core.addColorStop(.10, "rgba(255, 233, 194, .98)");
    core.addColorStop(.24, "rgba(255, 154, 46, .9)");
    core.addColorStop(.48, "rgba(200, 90, 15, .62)");
    core.addColorStop(.74, "rgba(110, 45, 5, .25)");
    core.addColorStop(1, "rgba(40, 12, 0, 0)");
    context.beginPath();
    context.arc(centerX, centerY, radius, 0, Math.PI * 2);
    context.fillStyle = core;
    context.fill();
  }

  let lastFrame = 0;
  function animate(time) {
    if (time - lastFrame >= 33) {
      lastFrame = time;
      draw(time);
    }
    requestAnimationFrame(animate);
  }

  window.addEventListener("resize", layout);
  layout();
  requestAnimationFrame(animate);

  /* ---------- Handy-Kamera ---------- */
  // Die Web-Bridge haelt das letzte Kamerabild bereit. Im Headless-Modus
  // gibt es kein sichtbares Qt-Fenster, deshalb zeigen wir es hier.
  const phoneCam = document.createElement("img");
  phoneCam.id = "phoneCam";
  phoneCam.alt = "Handy-Kamera";
  phoneCam.hidden = true;
  app.appendChild(phoneCam);
  let phoneCamLive = false;

  function stopPhoneCam() {
    phoneCamLive = false;
    phoneCam.hidden = true;
    phoneCam.removeAttribute("src");
  }

  function startPhoneCam() {
    if (phoneCamLive) return;
    phoneCamLive = true;
    phoneCam.hidden = false;
    phoneCam.src = `/api/camera/stream.mjpg?t=${Date.now()}`;
  }
  phoneCam.addEventListener("error", stopPhoneCam);

  async function watchPhoneCam() {
    try {
      const response = await fetch(`/api/camera/frame.jpg?t=${Date.now()}`,
        { method: "HEAD", cache: "no-store" });
      if (response.status === 200) startPhoneCam();
      else stopPhoneCam();
    } catch (_) {
      stopPhoneCam();
    }
  }
  setInterval(watchPhoneCam, 1000);

  // Die alte Buehne hat den Kern als Menue-Schalter; der Verlauf startet zu.
  setDrawer(false);
})();
