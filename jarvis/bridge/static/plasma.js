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

  /* ---------- Icons ----------
     Einheitliche 24x24-Symbole mit 1,7 px Strich und runden Enden. Sie
     erben die Knopf-Farbe (currentColor) und bleiben auf HiDPI scharf,
     weil sie als SVG in voller Aufloesung gezeichnet werden. */
  const svgIcon = (body, size = 23) =>
    `<svg viewBox="0 0 24 24" width="${size}" height="${size}" fill="none"` +
    ' stroke="currentColor" stroke-width="1.7" stroke-linecap="round"' +
    ' stroke-linejoin="round" aria-hidden="true" focusable="false">' +
    `${body}</svg>`;

  const ICONS = {
    // Mikrofon: Kapsel, Buegel, Fuss.
    mic: svgIcon(
      '<rect x="9" y="2.75" width="6" height="11.5" rx="3"/>' +
      '<path d="M5.25 11.5a6.75 6.75 0 0 0 13.5 0"/>' +
      '<path d="M12 18.25v2.75"/><path d="M8.5 21h7"/>'
    ),
    // Sprachsteuerung/Wake: Kern mit Schallwellen.
    voice: svgIcon(
      '<circle cx="12" cy="12" r="2.4" fill="currentColor" stroke="none"/>' +
      '<path d="M8.2 8a5.8 5.8 0 0 0 0 8"/>' +
      '<path d="M15.8 8a5.8 5.8 0 0 1 0 8"/>' +
      '<path d="M5.4 5.2a9.6 9.6 0 0 0 0 13.6"/>' +
      '<path d="M18.6 5.2a9.6 9.6 0 0 1 0 13.6"/>'
    ),
    // Systemdaten: Datenbank mit zwei Etagen.
    data: svgIcon(
      '<ellipse cx="12" cy="5.5" rx="7.5" ry="3"/>' +
      '<path d="M4.5 5.5V12c0 1.66 3.36 3 7.5 3s7.5-1.34 7.5-3V5.5"/>' +
      '<path d="M4.5 12v6.5c0 1.66 3.36 3 7.5 3s7.5-1.34 7.5-3V12"/>'
    ),
    // Vorlesen: Lautsprecher mit Schallwellen.
    tts: svgIcon(
      '<path d="M4 9.5h3.2L12.5 5.5v13L7.2 14.5H4z"/>' +
      '<path d="M15.8 9.2a4 4 0 0 1 0 5.6"/>' +
      '<path d="M18.3 6.6a7.8 7.8 0 0 1 0 10.8"/>'
    ),
    // Einstellungen: zwei Schieberegler.
    settings: svgIcon(
      '<path d="M4 7h7.2"/><circle cx="14" cy="7" r="2.6"/>' +
      '<path d="M16.6 7H20"/>' +
      '<path d="M20 17h-7.2"/><circle cx="10" cy="17" r="2.6"/>' +
      '<path d="M7.4 17H4"/>'
    ),
    // Ruhemodus: Mondsichel.
    zen: svgIcon(
      '<path d="M20.5 13.2A8.6 8.6 0 1 1 10.8 3.5a7 7 0 0 0 9.7 9.7z"/>'
    ),
    // Stopp: gefuelltes Quadrat mit weichen Ecken.
    stop: svgIcon(
      '<rect x="6.5" y="6.5" width="11" height="11" rx="2.4"' +
      ' fill="currentColor" stroke="none"/>'
    ),
    // Verlauf: Chevron nach oben.
    history: svgIcon('<path d="M6 14.5 12 8.5l6 6"/>'),
    // Clip: Videokamera fuer die letzten Sekunden.
    clip: svgIcon(
      '<rect x="3" y="6" width="13" height="12" rx="2.5"/>' +
      '<path d="m16 10 5-3v10l-5-3z"/>'
    ),
  };

  const menuActions = [
    ["clipAction", ICONS.clip, "Clip speichern (letzte Sekunden)"],
    ["micBtn", ICONS.mic, "Sprachaufnahme"],
    ["voice", ICONS.voice, "Sprachsteuerung / Wake-Word"],
    ["mode", "API", "Zwischen Local und API wechseln"],
    ["data", ICONS.data, "Systemdaten"],
    ["ttsBtn", ICONS.tts, "Vorlesen an/aus"],
    ["settings", ICONS.settings, "Einstellungen"],
    ["zen", ICONS.zen, "Ruhemodus"],
    ["stop", ICONS.stop, "Sofort stoppen"],
    ["history", ICONS.history, "Chat-Historie"],
  ];
  menuActions.forEach(([target, icon, title]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.target = target;
    button.title = title;
    button.setAttribute("aria-label", title);
    if (icon.startsWith("<svg")) {
      // Gezeichnetes Icon: die Button-CSS zentriert es.
      button.innerHTML = icon;
    } else {
      // "API" bleibt Schrift - das ist ein Wort, kein Symbol.
      button.textContent = icon;
    }
    menu.appendChild(button);
  });
  app.appendChild(menu);

  /* ---------- F11: Vollbild an/aus ---------- */
  const tauriWindow = window.__TAURI__ && window.__TAURI__.window;
  let fullscreenToggleAt = 0;
  function toggleFullscreen() {
    if (!tauriWindow || typeof tauriWindow.getCurrentWindow !== "function") return;
    const now = Date.now();
    if (now - fullscreenToggleAt < 400) return;
    fullscreenToggleAt = now;
    try {
      const win = tauriWindow.getCurrentWindow();
      Promise.resolve(win.isFullscreen())
        .then((full) => win.setFullscreen(!full))
        .catch(() => {});
    } catch (error) {
      /* Ohne Tauri bleibt F11 beim Browser. */
    }
  }
  document.addEventListener(
    "keydown",
    (event) => {
      if (event.key !== "F11" && event.code !== "F11") return;
      // Ohne Tauri bleibt F11 beim Browser (Vollbild nicht abfangen).
      if (!tauriWindow || typeof tauriWindow.getCurrentWindow !== "function") return;
      event.preventDefault();
      toggleFullscreen();
    },
    true
  );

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
  close.innerHTML = svgIcon('<path d="M6 6l12 12"/><path d="M18 6 6 18"/>', 18);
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
  // Gleicher Chevron wie im Menue statt des Font-Zeichens.
  historyBtn.innerHTML = svgIcon('<path d="M6 14.5 12 8.5l6 6"/>', 19);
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
    if (target === "clipAction") {
      const clipButton = $("clipBtn");
      if (clipButton) clipButton.click();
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
  let centerY = window.innerHeight * 0.45;
  let coreRadius = Math.min(window.innerWidth, window.innerHeight) * 0.29;
  let canvasSize = Math.min(window.innerWidth, window.innerHeight) * 0.94;

  function layout() {
    const width = Math.max(1, window.innerWidth);
    const height = Math.max(1, window.innerHeight);
    const short = Math.min(width, height);
    centerX = width / 2;
    centerY = Math.round(height * 0.45);
    coreRadius = short * 0.29;
    // Der Orb zeichnet nur noch in ein Quadrat um den Kern statt in das
    // ganze Fenster. Das spart in WebKitGTK (Software-Rasterung) rund drei
    // Viertel der Pixelarbeit pro Bild.
    canvasSize = Math.max(240, short * 0.94);
    canvas.style.left = `${Math.round(centerX - canvasSize / 2)}px`;
    canvas.style.top = `${Math.round(centerY - canvasSize / 2)}px`;
    canvas.style.width = `${canvasSize}px`;
    canvas.style.height = `${canvasSize}px`;
    coreHit.style.left = `${centerX}px`;
    coreHit.style.top = `${centerY}px`;
    coreHit.style.width = `${coreRadius * 2.1}px`;
    coreHit.style.height = `${coreRadius * 2.1}px`;
    document.documentElement.style.setProperty("--core-size", `${coreRadius * 2}px`);

    const buttons = [...menu.querySelectorAll("button")];
    const radius = short * 0.37;
    const start = (-150 * Math.PI) / 180;
    const step = (300 * Math.PI) / 180 / Math.max(1, buttons.length);
    buttons.forEach((button, index) => {
      const angle = start + step * index;
      button.style.left = `${centerX + Math.cos(angle) * radius}px`;
      button.style.top = `${centerY + Math.sin(angle) * radius}px`;
    });
    dprBase = Math.min(window.devicePixelRatio || 1, 2);
    resizeCanvas();
  }

  /* ---------- Plasma-Kern ---------- */
  // alpha:false: der Hintergrund im Orb-Quadrat ist immer deckend dunkel,
  // das nimmt dem Compositor einen Blend-Schritt pro Bild ab.
  const context = canvas.getContext("2d", { alpha: false });
  const bgCanvas = document.createElement("canvas");
  const bgContext = bgCanvas.getContext("2d", { alpha: false });
  let dprBase = 1;
  // Qualitaetsstufen: erst volle Aufloesung, bei anhaltend langsamen Bildern
  // wird die interne Aufloesung schrittweise gesenkt (nie wieder erhoeht).
  const QUALITY_STEPS = [1, 0.8, 0.64];
  let qualityLevel = 0;
  let renderScale = QUALITY_STEPS[0];

  function resizeCanvas() {
    const pixel = Math.max(1, Math.round(canvasSize * dprBase * renderScale));
    canvas.width = pixel;
    canvas.height = pixel;
    bgCanvas.width = pixel;
    bgCanvas.height = pixel;
    buildBackground();
  }

  // Hintergrund einmal vorrendern: dunkles Zentrum mit warmem Schein, der
  // exakt in die Seitenfarbe (#060608) auslaeuft - so gibt es keine Kante
  // am Canvas-Rand und pro Bild wird nur noch ein fertiges Bild kopiert.
  function buildBackground() {
    const size = bgCanvas.width;
    if (!size) return;
    const g = bgContext;
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.fillStyle = "#060608";
    g.fillRect(0, 0, size, size);
    const half = size / 2;
    const grad = g.createRadialGradient(half, half, 0, half, half, half * 1.04);
    grad.addColorStop(0, "#1a130c");
    grad.addColorStop(0.42, "#0e0c0c");
    grad.addColorStop(1, "#060608");
    g.fillStyle = grad;
    g.fillRect(0, 0, size, size);
    // Feine, statische Orbit-Ringe (vorgerendert, kosten pro Bild nichts).
    g.lineWidth = Math.max(1, size / 860);
    g.strokeStyle = "rgba(255, 192, 122, 0.10)";
    g.beginPath();
    g.arc(half, half, half * 0.80, 0, Math.PI * 2);
    g.stroke();
    g.strokeStyle = "rgba(255, 192, 122, 0.055)";
    g.beginPath();
    g.arc(half, half, half * 0.61, 0, Math.PI * 2);
    g.stroke();
  }

  /* ---------- Pegel: ruhig und proportional ----------
     Das Backend liefert den Pegel bereits auf 0..1 normiert (Sprachschwelle
     ist eingerechnet). Frueher wurde er hier mit x4 verstaerkt und
     ungeglaettet in Tempo, Amplitude UND Radius gesteckt: ein einziges Wort
     ergab 3,6 Hz, 25 % Amplitude und 153 % Groesse - das sah wie ein
     Rueckwaertssalto aus. Jetzt: leichte Verstaerkung, Glaettung pro Bild
     und harte Deckel fuer Tempo, Amplitude und Radius. */
  const LEVEL_GAIN = 1.6;        // 0..1 vom Backend -> 0..1 sichtbar
  const LEVEL_ATTACK = 0.22;     // pro 1/60 s: schnell hoch
  const LEVEL_RELEASE = 0.06;    // pro 1/60 s: langsam runter (kein Flackern)
  const LEVEL_IDLE_HZ = 0.35;    // Ruhe-Tempo
  const LEVEL_MAX_HZ = 1.8;      // hoechstes Tempo bei Sprache
  const LEVEL_MAX_AMP = 0.08;    // hoechste Groessenaenderung (8 %)
  const LEVEL_RADIUS = 0.06;     // zusaetzlicher Radius durch die Stimme
  let levelSmooth = 0;

  function rawLevel() {
    // Nur waehrend einer echten Aufnahme reagieren. Im Standby bleibt der
    // Kern ruhig, auch wenn ein alter Pegelwert nachkommt.
    if (!document.body.classList.contains("voice-live")) return 0;
    const raw = Number(window.__jarvisLevel || 0);
    if (!Number.isFinite(raw) || raw <= 0) return 0;
    return Math.min(1, raw * LEVEL_GAIN);
  }

  function updateLevel(dt) {
    // Glaettung an die echte Bildzeit koppeln, damit der Pegel bei 60, 120
    // oder 30 fps gleich schnell folgt.
    const target = rawLevel();
    const k = target > levelSmooth ? LEVEL_ATTACK : LEVEL_RELEASE;
    const f = 1 - Math.pow(1 - k, dt * 60);
    levelSmooth += (target - levelSmooth) * f;
    if (levelSmooth < 0.002) levelSmooth = 0;
  }

  function micLevel() {
    // Geglaetteter Pegel (wird einmal pro Bild in updateLevel() gesetzt).
    return levelSmooth;
  }

  function tempo() {
    const live = micLevel();
    if (document.body.classList.contains("speaking")) return [3.0, 0.18];
    if (document.body.classList.contains("thinking")) return [1.6, 0.08];
    // Sprache: ruhig mitatmen. Tempo und Groesse steigen nur wenig.
    if (live > 0.02) {
      const freq = LEVEL_IDLE_HZ
        + live * (LEVEL_MAX_HZ - LEVEL_IDLE_HZ) * 0.85;
      const amp = Math.min(LEVEL_MAX_AMP, 0.03 + live * 0.05);
      return [freq, amp];
    }
    if (document.body.classList.contains("recording")) return [1.2, 0.09];
    // Standby: sehr ruhiges, langsames Atmen statt sichtbarem Pulsieren.
    return [LEVEL_IDLE_HZ, 0.03];
  }

  /* ---------- Kugel aus Knoten und Fasern ----------
     Leuchtendes Netz auf einer Kugel. Die Punkte liegen auf einer
     Fibonacci-Kugel, die Fasern verbinden die zwei naechsten Nachbarn.

     Fuer 60 fps sind die Daten in flachen Typ-Arrays vorbereitet: pro Bild
     wird nichts allokiert (keine Objekte, keine Path2D, keine Strings), die
     Projektion laeuft ueber numerische Indizes und die Fasern werden nach
     Tiefe in 8 Buendel sortiert - so braucht es 8 Stroke-Aufrufe. */
  const sphereNodes = [];
  (() => {
    const golden = Math.PI * (3 - Math.sqrt(5));
    // Huelle: gleichmaessig auf der Kugel verteilt.
    const shell = 170;
    for (let index = 0; index < shell; index += 1) {
      const y = 1 - (index / (shell - 1)) * 2;
      const ring = Math.sqrt(Math.max(0, 1 - y * y));
      const theta = golden * index;
      sphereNodes.push({
        x: Math.cos(theta) * ring,
        y,
        z: Math.sin(theta) * ring,
        seed: ((index * 9301 + 49297) % 233280) / 233280,
      });
    }
    // Innen: Knoten im Volumen, damit der Ball nicht hohl wirkt.
    let seed = 20261130;
    const random = () => {
      seed = (seed * 16807) % 2147483647;
      return seed / 2147483647;
    };
    const inner = 80;
    for (let index = 0; index < inner; index += 1) {
      const up = random() * 2 - 1;
      const theta = random() * Math.PI * 2;
      const ring = Math.sqrt(Math.max(0, 1 - up * up));
      const distance = 0.15 + Math.pow(random(), 0.7) * 0.82;
      sphereNodes.push({
        x: Math.cos(theta) * ring * distance,
        y: up * distance,
        z: Math.sin(theta) * ring * distance,
        seed: random(),
      });
    }
  })();

  const NODE_COUNT = sphereNodes.length;
  const nodeX = new Float32Array(NODE_COUNT);
  const nodeY = new Float32Array(NODE_COUNT);
  const nodeZ = new Float32Array(NODE_COUNT);
  const nodeSeed = new Float32Array(NODE_COUNT);
  sphereNodes.forEach((node, index) => {
    nodeX[index] = node.x;
    nodeY[index] = node.y;
    nodeZ[index] = node.z;
    nodeSeed[index] = node.seed;
  });

  // Projektionspuffer: pro Bild ueberschrieben, nie neu angelegt.
  const projX = new Float32Array(NODE_COUNT);
  const projY = new Float32Array(NODE_COUNT);
  const projZ = new Float32Array(NODE_COUNT);
  const projDepth = new Float32Array(NODE_COUNT);

  const sphereLinks = (() => {
    const links = [];
    const seen = new Set();
    sphereNodes.forEach((node, index) => {
      const nearest = sphereNodes
        .map((other, otherIndex) => ({
          otherIndex,
          dist: (node.x - other.x) ** 2
            + (node.y - other.y) ** 2
            + (node.z - other.z) ** 2,
        }))
        .filter((entry) => entry.otherIndex !== index)
        .sort((a, b) => a.dist - b.dist)
        .slice(0, 2);
      nearest.forEach((entry) => {
        const key = index < entry.otherIndex
          ? index + "-" + entry.otherIndex
          : entry.otherIndex + "-" + index;
        if (seen.has(key)) return;
        seen.add(key);
        links.push([index, entry.otherIndex]);
      });
    });
    return links;
  })();

  const LINK_COUNT = sphereLinks.length;
  const linkA = new Int32Array(LINK_COUNT);
  const linkB = new Int32Array(LINK_COUNT);
  const linkBow = new Float32Array(LINK_COUNT);
  sphereLinks.forEach(([a, b], index) => {
    linkA[index] = a;
    linkB[index] = b;
    // Bogenstaerke nur aus den Indizes: bleibt pro Faser konstant.
    linkBow[index] = 0.14 * ((((a * 7 + b * 13) % 10) / 10) - 0.5);
  });

  // 8 Tiefenstufen fuer die Fasern: Farbe und Breite sind vorgefertigt.
  const LINK_BUCKETS = 8;
  const linkColors = [];
  const linkWidths = new Float32Array(LINK_BUCKETS);
  for (let bucket = 0; bucket < LINK_BUCKETS; bucket += 1) {
    const near = (bucket + 0.5) / LINK_BUCKETS;
    linkColors.push("rgba(255, 190, 124, " + (0.045 + 0.40 * near * near).toFixed(3) + ")");
    linkWidths[bucket] = 0.55 + near * 0.95;
  }

  // Vorgerenderte Leucht-Sprites: pro Bild nur noch drawImage.
  function makeSprite(size, stops) {
    const sprite = document.createElement("canvas");
    sprite.width = size;
    sprite.height = size;
    const ctx = sprite.getContext("2d");
    const half = size / 2;
    const grad = ctx.createRadialGradient(half, half, 0, half, half, half);
    stops.forEach(([position, color]) => grad.addColorStop(position, color));
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, size, size);
    return sprite;
  }

  // Kleine Knoten-Glut.
  const glowSprite = makeSprite(96, [
    [0, "rgba(255, 248, 232, 1)"],
    [0.22, "rgba(255, 208, 146, .82)"],
    [0.55, "rgba(255, 146, 60, .26)"],
    [1, "rgba(255, 120, 30, 0)"],
  ]);
  // Weicher aeusserer Schein.
  const haloSprite = makeSprite(256, [
    [0, "rgba(255, 186, 120, .20)"],
    [0.24, "rgba(255, 158, 68, .13)"],
    [0.58, "rgba(232, 122, 34, .05)"],
    [1, "rgba(240, 120, 30, 0)"],
  ]);
  // Warmer Dunst im Ball.
  const hazeSprite = makeSprite(128, [
    [0, "rgba(255, 202, 140, .38)"],
    [0.45, "rgba(255, 164, 88, .17)"],
    [1, "rgba(255, 130, 40, 0)"],
  ]);
  // Weissgluhender Kern in der Mitte.
  const coreSprite = makeSprite(256, [
    [0, "rgba(255, 250, 240, .95)"],
    [0.25, "rgba(255, 220, 160, .55)"],
    [0.6, "rgba(255, 150, 60, .16)"],
    [1, "rgba(255, 130, 40, 0)"],
  ]);

  const reduceMotion = !!(window.matchMedia
    && window.matchMedia("(prefers-reduced-motion: reduce)").matches);

  function draw(t, dt) {
    const size = canvasSize;
    const half = size / 2;
    const scale = canvas.width / size;
    // Pegel genau einmal pro Bild glaetten.
    updateLevel(dt);
    const [frequency, amplitude] = tempo();
    const pulse = 1 + Math.sin(t * Math.PI * 2 * frequency) * amplitude;
    const radius = coreRadius * pulse * (1 + micLevel() * LEVEL_RADIUS);

    // Fertigen Hintergrund kopieren (ein Blit statt Vollflaeche + Gradient).
    context.setTransform(1, 0, 0, 1, 0, 0);
    context.globalCompositeOperation = "source-over";
    context.globalAlpha = 1;
    context.drawImage(bgCanvas, 0, 0);
    context.setTransform(scale, 0, 0, scale, 0, 0);

    // Alles Leuchtende additiv - das summiert sich wie bei Glut.
    context.globalCompositeOperation = "lighter";

    // Aeusserer Schein und Ball-Dunst aus vorgerenderten Sprites.
    const outerSize = radius * 3.0;
    context.drawImage(haloSprite, half - outerSize / 2, half - outerSize / 2, outerSize, outerSize);
    const hazeSize = radius * 2.15;
    context.drawImage(hazeSprite, half - hazeSize / 2, half - hazeSize / 2, hazeSize, hazeSize);

    // Kugel drehen und projizieren: zeitbasiert, ohne Allokation pro Knoten.
    const yaw = t * 0.30;
    const pitch = Math.sin(t * 0.21) * 0.30;
    const cosYaw = Math.cos(yaw);
    const sinYaw = Math.sin(yaw);
    const cosPitch = Math.cos(pitch);
    const sinPitch = Math.sin(pitch);
    for (let i = 0; i < NODE_COUNT; i += 1) {
      const nx = nodeX[i];
      const nz = nodeZ[i];
      const x1 = nx * cosYaw - nz * sinYaw;
      const z1 = nx * sinYaw + nz * cosYaw;
      const ny = nodeY[i];
      const y2 = ny * cosPitch - z1 * sinPitch;
      const z2 = ny * sinPitch + z1 * cosPitch;
      const depth = 1 / (1.62 - z2 * 0.62);
      projX[i] = half + x1 * radius * depth;
      projY[i] = half + y2 * radius * depth;
      projZ[i] = z2;
      projDepth[i] = depth;
    }

    // Fasern: gebogen, nach Tiefe in 8 Buendel sortiert. Jedes Buendel wird
    // direkt auf den Context gezeichnet - keine neuen Pfad-Objekte pro Bild.
    context.lineCap = "round";
    const skipLinks = qualityLevel >= 2;
    for (let bucket = 0; bucket < LINK_BUCKETS; bucket += 1) {
      context.beginPath();
      let hasCurve = false;
      for (let i = 0; i < LINK_COUNT; i += 1) {
        if (skipLinks && (i & 3) === 3) continue;
        const a = linkA[i];
        const b = linkB[i];
        let near = (projZ[a] + projZ[b]) * 0.25 + 0.5;
        if (near < 0) near = 0;
        else if (near > 0.999) near = 0.999;
        if ((((near * LINK_BUCKETS) | 0)) !== bucket) continue;
        const ax = projX[a];
        const ay = projY[a];
        const bx = projX[b];
        const by = projY[b];
        const midX = (ax + bx) * 0.5;
        const midY = (ay + by) * 0.5;
        const dx = midX - half;
        const dy = midY - half;
        const invLen = 1 / (Math.sqrt(dx * dx + dy * dy) || 1);
        const bow = radius * linkBow[i];
        context.moveTo(ax, ay);
        context.quadraticCurveTo(
          midX + dx * invLen * bow,
          midY + dy * invLen * bow,
          bx,
          by
        );
        hasCurve = true;
      }
      if (!hasCurve) continue;
      context.strokeStyle = linkColors[bucket];
      context.lineWidth = linkWidths[bucket];
      context.stroke();
    }

    // Knoten: additives Leuchten ist reihenfolgeunabhaengig, deshalb kein
    // Sortieren pro Bild. Jeder Knoten ist ein drawImage des Sprites.
    const twinkleTime = t * 2.3;
    const skipNodes = qualityLevel >= 2;
    for (let i = 0; i < NODE_COUNT; i += 1) {
      if (skipNodes && (i % 3) === 2) continue;
      const twinkle = 0.70 + 0.30 * Math.sin(twinkleTime + nodeSeed[i] * 6.2831853);
      const nodeSize = (7 + 18 * projDepth[i]) * twinkle;
      const near = projZ[i] * 0.5 + 0.5;
      const alpha = (0.22 + 0.78 * near) * twinkle;
      context.globalAlpha = alpha > 1 ? 1 : alpha;
      context.drawImage(glowSprite, projX[i] - nodeSize / 2, projY[i] - nodeSize / 2, nodeSize, nodeSize);
    }
    context.globalAlpha = 1;

    // Warmes Zentrum.
    const coreSize = radius * 1.3 * (0.94 + 0.06 * Math.sin(t * 1.1));
    context.globalAlpha = 0.62 + micLevel() * 0.2;
    context.drawImage(coreSprite, half - coreSize / 2, half - coreSize / 2, coreSize, coreSize);
    context.globalAlpha = 1;
    context.globalCompositeOperation = "source-over";
  }

  // Bildschleife: jedes requestAnimationFrame (60 fps und mehr), zeitbasiert.
  // Pausiert, wenn das Fenster unsichtbar ist oder ein Panel/Verlauf offen
  // ist - so bleibt Scrollen in den Einstellungen fluessig, weil der Orb in
  // dieser Zeit kein einziges Bild neu rastert.
  let lastFrame = 0;
  let clock = 0;
  let perfAccum = 0;
  let perfFrames = 0;
  let warmupFrames = 20;
  function animate(time) {
    requestAnimationFrame(animate);
    if (!lastFrame) {
      lastFrame = time;
      return;
    }
    const dtRaw = (time - lastFrame) / 1000;
    lastFrame = time;
    if (document.hidden || dtRaw <= 0) return;
    if (document.body.classList.contains("panel-open")
        || document.body.classList.contains("drawer-open")) {
      perfAccum = 0;
      perfFrames = 0;
      return;
    }
    const dt = dtRaw > 0.05 ? 0.05 : dtRaw;
    clock += dt;
    if (reduceMotion && dtRaw < 0.08) return;
    draw(clock, dt);

    // Anhaltend langsame Bilder (z.B. Software-WebKit auf 4K): Aufloesung
    // schrittweise senken, damit die Bewegung fluessig bleibt.
    if (warmupFrames > 0) {
      warmupFrames -= 1;
      return;
    }
    perfAccum += dtRaw > 0.1 ? 0.1 : dtRaw;
    perfFrames += 1;
    if (perfFrames >= 40) {
      const avg = perfAccum / perfFrames;
      perfAccum = 0;
      perfFrames = 0;
      if (avg > 0.026 && qualityLevel < QUALITY_STEPS.length - 1) {
        qualityLevel += 1;
        renderScale = QUALITY_STEPS[qualityLevel];
        resizeCanvas();
      }
    }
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
  let camSharing = false;
  let camPopoutMode = "none"; // "none" | "popout" | "hidden" | "panel"
  let camPopoutDismissed = false;
  const camPopoutHost = (window.JarvisPhonePopoutHost &&
    window.JarvisPhonePopoutHost.available()) ? window.JarvisPhonePopoutHost : null;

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

  if (camPopoutHost) {
    camPopoutHost.onOpenRequest((kind) => {
      if (kind !== "camera") return;
      camPopoutDismissed = false;
      camPopoutMode = "popout";
      stopPhoneCam();
    });
    camPopoutHost.onClosed((kind) => {
      if (kind !== "camera" || !camSharing) return;
      camPopoutDismissed = true;
      camPopoutMode = "hidden";
      stopPhoneCam();
      camPopoutHost.setButton("camera", true);
    });
    camPopoutHost.onDock((kind) => {
      if (kind !== "camera" || !camSharing) return;
      camPopoutDismissed = false;
      camPopoutMode = "panel";
      camPopoutHost.setButton("camera", true);
      startPhoneCam();
    });
  }

  async function watchPhoneCam() {
    // Im Tauri-Betrieb auch bei ausgeblendetem Hauptfenster weiter pruefen,
    // damit das Kamera-Pop-out bei Kamerastopp automatisch schliesst.
    if (document.hidden && !camPopoutHost) return;
    let live = false;
    try {
      const response = await fetch(`/api/camera/frame.jpg?t=${Date.now()}`,
        { method: "HEAD", cache: "no-store" });
      live = response.status === 200;
    } catch (_) {
      live = false;
    }
    if (!live) {
      const had = camSharing || camPopoutMode !== "none";
      camSharing = false;
      camPopoutDismissed = false;
      camPopoutMode = "none";
      if (camPopoutHost && had) {
        camPopoutHost.close("camera");
        camPopoutHost.setButton("camera", false);
      }
      stopPhoneCam();
      return;
    }
    camSharing = true;
    if (!camPopoutHost) {
      startPhoneCam();
      return;
    }
    camPopoutHost.setButton("camera", true);
    if (camPopoutMode === "none") {
      if (!camPopoutDismissed) {
        camPopoutMode = "popout";
        stopPhoneCam();
        camPopoutHost.open("camera");
      } else {
        stopPhoneCam();
      }
    } else if (camPopoutMode === "panel") {
      startPhoneCam();
    } else {
      stopPhoneCam();
    }
  }
  // Auch waehrend die Kamera laeuft pruefen: nach dem Aus-Signal liefert
  // der Server sofort 204, dann wird das Bild entfernt.
  setInterval(watchPhoneCam, 500);

  // Die alte Buehne hat den Kern als Menue-Schalter; der Verlauf startet zu.
  setDrawer(false);
})();
