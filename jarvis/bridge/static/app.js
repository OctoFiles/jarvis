"use strict";

const $ = (id) => document.getElementById(id);

/* ---------- Fehler sichtbar machen ---------- */
window.addEventListener("error", (e) => {
  try {
    addBubble("tool", "JS-Fehler: " + (e.message || e.error) +
      (e.filename ? " @ " + e.filename + ":" + e.lineno : ""));
  } catch (_) {}
});
window.addEventListener("unhandledrejection", (e) => {
  try {
    const r = e.reason;
    addBubble("tool", "JS-Promise-Fehler: " + (r && r.message ? r.message : r));
  } catch (_) {}
});

let lastId = -1;
let pendingConfirmKeys = new Set();
let connected = false;
let pollStarted = false;
let sending = false;
let pendingVoice = null;

/* ---------- Statuszeile oben (live) ----------
   Der Sprachzustand kommt im 120-ms-Takt aus desktop-controls.js (Tauri-Ansicht
   mit ui=plasma). Dadurch steht "HOERT ZU" schon beim Wake-Word da und nicht
   erst beim naechsten 3-s-Poll; ohne diesen Hook bleibt es beim Busy-Polling. */
let voiceState = "off";
let busyState = false;
let taskPercent = 0;
let taskStep = "";

function renderHero() {
  const hero = $("heroStatus");
  if (!hero) return;
  let text = "STATUS \u00b7 BEREIT";
  if (!connected) text = "STATUS \u00b7 OFFLINE";
  else if (busyState && taskPercent > 0) {
    // Bau-Modus: grosse Aufgabe laeuft - Fortschritt statt "denkt nach".
    text = "STATUS \u00b7 ARBEITET " + taskPercent + " %";
  } else if (voiceState === "listening") text = "STATUS \u00b7 H\u00d6RT ZU";
  else if (voiceState === "transcribing") text = "STATUS \u00b7 VERSTEHE ...";
  else if (voiceState === "speaking") text = "STATUS \u00b7 SPRICHT ...";
  else if (voiceState === "thinking") text = "STATUS \u00b7 DENKE NACH ...";
  else if (busyState) text = "STATUS \u00b7 DENKT NACH";
  hero.textContent = text;
  hero.title = taskStep || "";
}

window.jarvisVoiceState = (state, busy, progress, step) => {
  voiceState = state || "off";
  busyState = Boolean(busy);
  taskPercent = Number(progress) || 0;
  taskStep = step || "";
  renderHero();
};

async function api(path, options) {
  const resp = await fetch(path, options);
  if (resp.status === 401) {
    showLogin();
    throw new Error("unauthorized");
  }
  const data = await resp.json().catch(() => ({ ok: false }));
  if (!data.ok) throw new Error(data.error || "Fehler");
  return data;
}

/* ---------- Login ---------- */
async function ensureAuth() {
  try {
    await api("/api/events?since=-1");
    enterApp();
  } catch (_) {
    showLogin();
  }
}

function showLogin() {
  $("login").classList.remove("hidden");
  $("app").classList.add("hidden");
}

async function enterApp() {
  $("login").classList.add("hidden");
  $("app").classList.remove("hidden");
  // Der Verlauf wird zuerst geladen. Erst danach wird der Event-Zeiger auf
  // den aktuellen Stand gesetzt: sonst erscheinen die letzten Nachrichten
  // einmal aus dem Verlauf und noch einmal als Events.
  lastId = -1;
  $("chat").innerHTML = "";
  loadHello();
  await loadHistory();
  await primeEvents();
  loadTtsState();
  if (!pollStarted) {
    pollStarted = true;
    poll();
  }
}

async function primeEvents() {
  try {
    const d = await api("/api/events?since=-1");
    lastId = Number(d.last_id) || 0;
  } catch (_) { /* poll() versucht es erneut */ }
}

$("loginBtn").addEventListener("click", async () => {
  const pw = $("pw").value;
  $("loginErr").textContent = "";
  try {
    await api("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: pw }),
    });
    enterApp();
  } catch (e) {
    $("loginErr").textContent = e.message || "Login fehlgeschlagen";
  }
});
$("pw").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("loginBtn").click();
});

/* ---------- Chat ---------- */
function addBubble(kind, text, photo) {
  const el = document.createElement("div");
  el.className = "bubble " + kind;
  if (kind === "user" || kind === "jarvis") {
    // Wie am PC: Rolle und Uhrzeit als leise Kopfzeile ueber dem Text.
    const head = document.createElement("div");
    head.className = "bubble-head";
    const name = document.createElement("span");
    name.textContent = kind === "user" ? "DU" : "JARVIS";
    const time = document.createElement("span");
    time.className = "bubble-time";
    time.textContent = new Date().toLocaleTimeString("de-DE", {
      hour: "2-digit", minute: "2-digit",
    });
    head.appendChild(name);
    head.appendChild(time);
    el.appendChild(head);
    const body = document.createElement("div");
    body.className = "bubble-body";
    if (text) body.textContent = text;
    el.appendChild(body);
    if (photo) {
      const img = document.createElement("img");
      img.className = "bubble-img";
      img.src = photo;
      img.alt = "Foto";
      img.loading = "lazy";
      body.appendChild(img);
    }
  } else {
    if (text) el.textContent = text;
  }
  $("chat").appendChild(el);
  $("chat").scrollTop = $("chat").scrollHeight;
  return el;
}

function loadHello() {
  if (new URLSearchParams(location.search).get("ui") === "plasma") {
    addBubble("jarvis", "Jarvis ist bereit. Tippe eine Nachricht oder sprich mit mir.");
    return;
  }
  const h = new Date().getHours();
  const greeting = h < 5 ? "Gute Nacht" : h < 11 ? "Guten Morgen" : h < 18 ? "Hallo" : "Guten Abend";
  addBubble("jarvis", greeting + ", ich bin von deinem Handy aus erreichbar.");
}

async function loadHistory() {
  try {
    const d = await api("/api/history");
    let lastKey = "";
    (d.entries || []).forEach((line) => {
      const m = line.match(/^\[[^\]]+\]\s+(DU|JARVIS|SYSTEM)[:\s](.*)$/);
      if (!m) return;
      const kind = m[1] === "DU" ? "user" : m[1] === "SYSTEM" ? "sys" : "jarvis";
      if (kind === "sys" && /\[Telegram\]|\[Web\]|\^[sz]\./.test(m[2])) return;
      // Alte Verlaufsdateien koennen denselben Eintrag mehrfach enthalten.
      const key = kind + "\u0000" + m[2];
      if (key === lastKey) return;
      lastKey = key;
      addBubble(kind, m[2]);
    });
  } catch (_) { /* egal */ }
}

/* ---------- Polling ---------- */
async function poll() {
  while (true) {
    try {
      const d = await api("/api/events?since=" + lastId);
      (d.events || []).forEach((ev) => {
        // Auch bei einem doppelten Poller wird jedes Event nur einmal gezeigt.
        if (typeof ev.id === "number" && ev.id <= lastId) return;
        handleEvent(ev);
        if (typeof ev.id === "number") lastId = ev.id;
      });
      lastId = Math.max(lastId, Number(d.last_id) || 0);
      connected = true;
      $("statusDot").className = "status-dot online";
      $("statusText").textContent = "Verbunden";
      renderHero();
      refreshNeed();
    } catch (e) {
      connected = false;
      $("statusDot").className = "status-dot";
      $("statusText").textContent = "Offline";
      renderHero();
      await sleep(2000);
    }
    await sleep(900);
  }
}

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

function handleEvent(ev) {
  if (pendingVoice && (ev.type === "user" || ev.type === "error")) {
    pendingVoice.remove();
    pendingVoice = null;
  }
  switch (ev.type) {
    case "user": startThinking(); addBubble("user", ev.text, ev.photo); break;
    case "thought": showThought(ev.text); break;
    case "question":
      finishThinking();
      addBubble("jarvis", "\u2753 " + ev.text + (ev.options ? " (" + ev.options + ")" : ""));
      break;
    case "reply": finishThinking(); addBubble("jarvis", ev.text); break;
    case "error": finishThinking(); addBubble("tool", "Fehler: " + ev.text); break;
    case "tool":
      if (ev.detail) {
        addBubble("tool", "[" + ev.tool + "] " + (ev.ok ? "OK" : "FEHLER") + (ev.ok ? "" : " - " + ev.detail));
      }
      break;
    case "confirm":
      showConfirm(ev);
      break;
    case "audio":
      if (ev.url) playJarvisAudio(ev.url);
      break;
    case "audio_stop":
      // Barge-In/Stopp: laufende Sprachausgabe sofort abbrechen.
      stopJarvisAudio();
      break;
    case "system":
      if (ev.text) addBubble("sys", ev.text);
      break;
  }
}

/* ---------- Zugang anfordern (request_secret) ----------
   Jarvis kann fehlende Zugaenge anfordern (API-Key, Token). Der Server
   meldet die offene Anfrage im Level-Poll; hier wird daraus ein Eingabefeld.
   Wichtig: der Wert geht direkt in den lokalen Tresor und wird NIE an das
   Modell geschickt oder im Chat angezeigt. */
let needName = "";

async function refreshNeed() {
  let need = null;
  try {
    const d = await api("/api/desktop/level");
    need = d.need || null;
  } catch (_) {
    return;
  }
  const card = $("secretCard");
  if (!card) return;
  if (!need || !need.name) {
    if (needName) {
      needName = "";
      card.classList.add("hidden");
    }
    return;
  }
  if (need.name === needName) return;
  needName = need.name;
  $("secretTitle").textContent = "Zugang: " + need.name;
  $("secretHint").textContent = need.hint || need.label || "";
  const link = $("secretLink");
  if (need.url) {
    link.href = need.url;
    link.classList.remove("hidden");
  } else {
    link.classList.add("hidden");
  }
  $("secretValue").value = "";
  card.classList.remove("hidden");
}

async function saveSecret() {
  const name = needName;
  const value = $("secretValue").value.trim();
  if (!name) return;
  if (!value) { $("secretValue").focus(); return; }
  try {
    await api("/api/secret", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name, value: value }),
    });
    addBubble("sys", "Zugang gespeichert: " + name);
    $("secretValue").value = "";
    needName = "";
    $("secretCard").classList.add("hidden");
  } catch (e) {
    addBubble("tool", "Speichern fehlgeschlagen: " + (e.message || e));
  }
}

async function skipSecret() {
  const name = needName;
  needName = "";
  $("secretCard").classList.add("hidden");
  if (!name) return;
  try {
    await api("/api/secret", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name, cancel: true }),
    });
  } catch (_) { /* egal */ }
}

/* ---------- Sprachausgabe im Browser ---------- */
// Mobile Browser blockieren Audio ohne vorherige Beruehrung. Ein einziges
// Audio-Element wird beim ersten Tippen freigeschaltet und danach fuer alle
// Antworten wiederverwendet.
const SILENT_WAV = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQAAAAA=";
const jarvisAudio = new Audio();
jarvisAudio.preload = "auto";
let pendingAudioUrl = null;
let audioUnlocked = false;

function showAudioHint() {
  const hint = $("audioHint");
  if (hint) hint.classList.remove("hidden");
}

function hideAudioHint() {
  const hint = $("audioHint");
  if (hint) hint.classList.add("hidden");
}

function playJarvisAudio(url) {
  pendingAudioUrl = url;
  try {
    jarvisAudio.pause();
    jarvisAudio.src = url;
    jarvisAudio.volume = 1;
    const p = jarvisAudio.play();
    if (p && p.then) {
      p.then(() => { pendingAudioUrl = null; hideAudioHint(); })
        .catch(() => showAudioHint());
    }
  } catch (_) {
    showAudioHint();
  }
}

function stopJarvisAudio() {
  pendingAudioUrl = null;
  try {
    jarvisAudio.pause();
    jarvisAudio.currentTime = 0;
  } catch (_) { /* egal */ }
  document.body.classList.remove("speaking");
}

function unlockJarvisAudio() {
  if (audioUnlocked) return;
  audioUnlocked = true;
  if (pendingAudioUrl) {
    playJarvisAudio(pendingAudioUrl);
    return;
  }
  try {
    // Leeres WAV im selben Element freischalten; danach darf es auch
    // spaeter ohne erneuten Tippen abspielen (iOS/Android).
    jarvisAudio.src = SILENT_WAV;
    jarvisAudio.volume = 0;
    const p = jarvisAudio.play();
    if (p && p.then) {
      p.then(() => {
        jarvisAudio.pause();
        jarvisAudio.currentTime = 0;
        jarvisAudio.volume = 1;
      }).catch(() => {});
    }
  } catch (_) { /* naechster Tipp versucht es erneut */ }
}

document.addEventListener("pointerdown", unlockJarvisAudio, { once: true, capture: true });
document.addEventListener("touchstart", unlockJarvisAudio, { once: true, capture: true });
$("audioHint").addEventListener("click", () => {
  unlockJarvisAudio();
  if (pendingAudioUrl) playJarvisAudio(pendingAudioUrl);
});
jarvisAudio.addEventListener("playing", () => {
  document.body.classList.add("speaking");
});
["ended", "pause", "error"].forEach((name) => {
  jarvisAudio.addEventListener(name, () => {
    document.body.classList.remove("speaking");
  });
});
jarvisAudio.addEventListener("ended", () => { pendingAudioUrl = null; });

/* ---------- Denkprozess (oben unter der Kopfzeile) ---------- */
let thoughtHideTimer = null;
let thoughtPinned = false;

function startThinking() {
  document.body.classList.add("thinking");
  busyState = true;
  renderHero();
  const bar = $("thoughtBar");
  if (!bar) return;
  clearTimeout(thoughtHideTimer);
  thoughtPinned = false;
  bar.classList.remove("hidden", "pinned");
  bar.classList.add("pending");
  $("thoughtText").textContent = "";
  $("thoughtHint").textContent = "denkt nach ...";
}

function showThought(text) {
  const bar = $("thoughtBar");
  if (!bar || !text) return;
  clearTimeout(thoughtHideTimer);
  bar.classList.remove("hidden", "pending");
  $("thoughtText").textContent = text;
  $("thoughtHint").textContent = "tippen = anheften";
  thoughtHideTimer = setTimeout(() => {
    if (!thoughtPinned) bar.classList.add("hidden");
  }, 20000);
}

function finishThinking() {
  document.body.classList.remove("thinking");
  busyState = false;
  renderHero();
  const bar = $("thoughtBar");
  if (!bar) return;
  bar.classList.remove("pending");
  if (bar.classList.contains("hidden")) return;
  if (!$("thoughtText").textContent) { bar.classList.add("hidden"); return; }
  clearTimeout(thoughtHideTimer);
  thoughtHideTimer = setTimeout(() => {
    if (!thoughtPinned) bar.classList.add("hidden");
  }, 6000);
}

(function bindThoughtTap() {
  const bar = $("thoughtBar");
  if (!bar) return;
  bar.addEventListener("click", () => {
    thoughtPinned = !thoughtPinned;
    bar.classList.toggle("pinned", thoughtPinned);
    $("thoughtHint").textContent = thoughtPinned ? "angeheftet" : "tippen = anheften";
    clearTimeout(thoughtHideTimer);
    if (!thoughtPinned) {
      thoughtHideTimer = setTimeout(() => bar.classList.add("hidden"), 3000);
    }
  });
})();

/* ---------- Bestaetigung ---------- */
function showConfirm(ev) {
  pendingConfirmKeys.add(ev.key);
  $("confirmMsg").textContent = "Jarvis moechte: " + ev.message;
  $("confirmCard").classList.remove("hidden");
}
$("confirmYes").addEventListener("click", () => answerConfirm(true));
$("confirmNo").addEventListener("click", () => answerConfirm(false));
$("secretSave").addEventListener("click", saveSecret);
$("secretCancel").addEventListener("click", skipSecret);
$("secretValue").addEventListener("keydown", (e) => {
  if (e.key === "Enter") saveSecret();
});
async function answerConfirm(approve) {
  if (pendingConfirmKeys.size === 0) return;
  const key = [...pendingConfirmKeys][0];
  pendingConfirmKeys.delete(key);
  try {
    await api("/api/confirm", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, approve }),
    });
  } catch (_) { /* ignorieren */ }
  $("confirmCard").classList.add("hidden");
}

/* ---------- Senden ---------- */
async function doSend() {
  const text = $("input").value.trim();
  if (!text || sending) return;
  sending = true;
  $("input").value = "";
  try {
    await api("/api/send", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
  } catch (e) {
    addBubble("tool", "Fehler beim Senden: " + e.message);
  } finally {
    sending = false;
  }
}
$("send").addEventListener("click", doSend);
$("input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") doSend();
});

/* ---------- Werkzeugleiste aus-/einklappen ---------- */
function closeTools() {
  $("toolsPanel").classList.add("hidden");
  $("toolsBtn").classList.remove("active");
}
$("toolsBtn").addEventListener("click", () => {
  const p = $("toolsPanel");
  const open = p.classList.toggle("hidden") === false;
  $("toolsBtn").classList.toggle("active", open);
});
$("toolsPanel").addEventListener("click", closeTools);
$("photoInput").addEventListener("change", closeTools);
$("audioInput").addEventListener("change", closeTools);

/* ---------- Wake on LAN ---------- */
$("wolBtn").addEventListener("click", async () => {
  closeTools();
  try {
    const resp = await fetch("/api/wol", { method: "POST" });
    const data = await resp.json().catch(() => ({}));
    if (!data.ok) throw new Error(data.error || "Wake-on-Lan fehlgeschlagen");
    const names = data.hosts
      .map((h) => h.name + (h.sent ? "" : " (fehlgeschlagen)"))
      .join(", ");
    addBubble("tool", "Weck-Signal gesendet an: " + names);
  } catch (e) {
    addBubble("tool", "Wake-on-Lan-Fehler: " + e.message);
  }
});

/* ---------- Foto ---------- */
$("photoInput").addEventListener("change", async () => {
  const f = $("photoInput").files[0];
  if (!f) return;
  $("photoInput").value = "";
  const fd = new FormData();
  fd.append("photo", f);
  try {
    const resp = await fetch("/api/photo", { method: "POST", body: fd });
    const data = await resp.json().catch(() => ({ ok: false }));
    if (!data.ok) throw new Error(data.error || "Foto-Fehler");
  } catch (e) {
    addBubble("tool", "Foto-Fehler: " + e.message);
  }
});

/* ---------- Sprachnachricht ---------- */
let mediaRec = null;
let recStream = null;
let recChunks = [];
let recActive = false;
let recStarting = false;
let recTimer = null;

function recState(active) {
  recActive = active;
  document.body.classList.toggle("recording", active);
  $("micBtn").classList.toggle("recording", active);
}

function stopRecTracks() {
  if (recStream) {
    recStream.getTracks().forEach((t) => t.stop());
    recStream = null;
  }
  if (recTimer) { clearTimeout(recTimer); recTimer = null; }
}

async function toggleRec() {
  if (recActive) {
    if (mediaRec && mediaRec.state !== "inactive") mediaRec.stop();
    return;
  }
  if (recStarting) return;
  if (!window.MediaRecorder || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    addBubble("tool", "Dieser Browser kann keine Sprache aufnehmen. " +
      "Nutze das Buegelklammer-Symbol und waehle eine Audiodatei.");
    return;
  }
  if (!window.isSecureContext) {
    addBubble("tool", "Das Mikrofon braucht eine sichere HTTPS-Verbindung. " +
      "Nutze die Tailscale-Adresse (gueltiges Zertifikat), nicht die lokale IP.");
    return;
  }
  recStarting = true;
  try {
    // Jede Aufnahme bekommt einen frischen Stream und Recorder. Einmal
    // gestoppte Tracks lassen sich nicht wiederverwenden - genau daran
    // scheiterte die zweite Sprachaufnahme auf dem Handy.
    recStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true },
    });
    const types = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4", "audio/ogg"];
    const mime = types.find((t) => {
      try { return MediaRecorder.isTypeSupported(t); } catch (_) { return false; }
    });
    const rec = new MediaRecorder(recStream, mime ? { mimeType: mime } : undefined);
    mediaRec = rec;
    recChunks = [];
    rec.ondataavailable = (e) => { if (e.data && e.data.size) recChunks.push(e.data); };
    rec.onstop = () => {
      const type = rec.mimeType || "audio/webm";
      const blob = new Blob(recChunks, { type });
      recChunks = [];
      stopRecTracks();
      mediaRec = null;
      recState(false);
      if (blob.size) uploadVoice(blob, voiceFilename(type));
    };
    rec.onerror = () => {
      stopRecTracks();
      mediaRec = null;
      recState(false);
      addBubble("tool", "Aufnahme-Fehler");
    };
    rec.start();
    recState(true);
    // Notbremse: nie laenger als 5 Minuten am Stueck aufnehmen (laengere
    // Sprache/Gesang passt sonst nicht durch die Erkennung).
    recTimer = setTimeout(() => {
      if (mediaRec && mediaRec.state === "recording") mediaRec.stop();
    }, 300000);
  } catch (e) {
    stopRecTracks();
    mediaRec = null;
    recState(false);
    addBubble("tool", "Mikrofon nicht erreichbar: " + (e.message || e.name || e));
  } finally {
    recStarting = false;
  }
}

function voiceFilename(type) {
  const t = String(type || "").toLowerCase();
  if (t.includes("mp4")) return "voice.m4a";
  if (t.includes("ogg")) return "voice.ogg";
  return "voice.webm";
}

async function uploadVoice(blob, filename) {
  if (pendingVoice) pendingVoice.remove();
  pendingVoice = addBubble("sys", "Sprachnachricht wird erkannt ...");
  pendingVoice.classList.add("pending");
  const fd = new FormData();
  fd.append("audio", blob, filename || voiceFilename(blob.type));
  try {
    const resp = await fetch("/api/voice", { method: "POST", body: fd });
    if (!resp.ok) {
      if (pendingVoice) { pendingVoice.remove(); pendingVoice = null; }
      addBubble("tool", "Sprach-Fehler: " + (resp.statusText || resp.status));
    }
  } catch (e) {
    if (pendingVoice) { pendingVoice.remove(); pendingVoice = null; }
    addBubble("tool", "Sprach-Fehler: " + e.message);
  }
}

/* ---------- Audio-Datei anhängen (funktioniert ohne HTTPS) ---------- */
$("audioBtn").addEventListener("click", () => $("audioInput").click());
$("audioInput").addEventListener("change", () => {
  const f = $("audioInput").files[0];
  if (!f) return;
  $("audioInput").value = "";
  uploadVoice(f, f.name || "voice.webm");
});

$("micBtn").addEventListener("click", toggleRec);

/* ---------- Sprachausgabe an/aus ---------- */
let webTts = true;
function updateTtsButton() {
  $("ttsBtn").classList.toggle("muted", !webTts);
  $("ttsBtn").title = webTts ? "Sprachausgabe an" : "Sprachausgabe aus";
}

async function loadTtsState() {
  try {
    const v = await api("/api/tts/voice");
    webTts = v.enabled !== false;
    updateTtsButton();
  } catch (_) { /* egal */ }
}

$("ttsBtn").addEventListener("click", async () => {
  webTts = !webTts;
  updateTtsButton();
  try {
    await api("/api/set_tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: webTts }),
    });
  } catch (_) { /* egal */ }
});

/* ---------- Health/Status ---------- */
setInterval(async () => {
  try {
    const h = await api("/api/health");
    connected = true;
    $("statusDot").className = h.busy ? "status-dot busy" : "status-dot online";
    $("statusText").textContent = h.busy ? "Denkt nach ..." : "Verbunden";
    busyState = Boolean(h.busy);
    renderHero();
    if (h.model) $("modelName").textContent = h.model;
  } catch (_) { /* egal */ }
}, 3000);

/* ---------- PC-Bildschirm ansehen (PC -> Handy) ---------- */
/* Primaer: WebRTC (Echtzeit, H.264/VP8). Fallback: MJPEG-WebSocket. */
let screenTimer = null;
let screenUrl = null;
let screenWs = null;
let screenPanelOpen = false;
let rtcPc = null;
let rtcWs = null;
let rtcWatchdog = null;
let rtcVideoSeen = false; // Video-Frames sind angekommen -> nicht mehr auf MJPG wechseln

/* Aufloesung und FPS des PC-Streams (gilt fuer WebRTC und MJPEG-Fallback). */
const STREAM_KEY = "jarvis.screenStream";
let streamCfg = { width: 1280, fps: 15 };
function loadStreamCfg() {
  try {
    const o = JSON.parse(localStorage.getItem(STREAM_KEY) || "{}");
    if (o && Number(o.width)) streamCfg.width = Number(o.width);
    if (o && Number(o.fps)) streamCfg.fps = Number(o.fps);
  } catch (_) {}
  const res = $("screenRes");
  const fps = $("screenFps");
  if (res) res.value = String(streamCfg.width);
  if (fps) fps.value = String(streamCfg.fps);
  const info = $("screenCfgInfo");
  if (info) info.textContent = streamCfg.width + " px \u00b7 " + streamCfg.fps + " FPS";
}
function applyStreamCfg() {
  try { localStorage.setItem(STREAM_KEY, JSON.stringify(streamCfg)); } catch (_) {}
  const info = $("screenCfgInfo");
  if (info) info.textContent = streamCfg.width + " px \u00b7 " + streamCfg.fps + " FPS";
  restartScreenStream();
}
let streamRestartTimer = null;
function restartScreenStream() {
  if (!screenPanelOpen) return;
  // Aufloesung und FPS kurz nacheinander geaendert? Nur EINMAL neu
  // verbinden, sonst entstehen zwei parallele WebRTC-Verbindungen.
  if (streamRestartTimer) clearTimeout(streamRestartTimer);
  streamRestartTimer = setTimeout(() => {
    streamRestartTimer = null;
    if (!screenPanelOpen) return;
    if (screenWs) { const old = screenWs; screenWs = null; try { old.close(); } catch (_) {} }
    stopRtc();
    if (screenTimer) { clearInterval(screenTimer); screenTimer = null; }
    openScreenWs();
  }, 250);
}
function showScreenVideo() {
  const v = $("screenVideo");
  const i = $("screenImg");
  if (v) v.classList.remove("hidden");
  if (i) i.classList.add("hidden");
  rtcVideoSeen = true;
}
function showScreenImg() {
  const v = $("screenVideo");
  const i = $("screenImg");
  if (v) {
    v.pause();
    v.srcObject = null;
    v.classList.add("hidden");
  }
  if (i) i.classList.remove("hidden");
}
function screenEl() {
  const v = $("screenVideo");
  if (v && !v.classList.contains("hidden") && v.videoWidth) return v;
  return $("screenImg");
}

/* ---------- Groesse des Bildschirms (Zoom) ---------- */
/* Griff ueber dem Bild nach oben ziehen = groesser, nach unten = kleiner.
   Kurz antippen wechselt zwischen 1x und 2x. Wert bleibt gespeichert.
   Bei Zoom > 1 laesst sich der Ausschnitt mit zwei Fingern verschieben. */
const ZOOM_KEY = "jarvis.screenZoom";
const ZOOM_MIN = 1;
const ZOOM_MAX = 3;
const ZOOM_DRAG_PX = 110; // so viele Pixel ziehen = 1x mehr
let screenZoom = 1;
function applyScreenZoom(zoom, persist) {
  let v = Number.isFinite(zoom) ? zoom : 1;
  v = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, Math.round(v * 100) / 100));
  screenZoom = v;
  document.documentElement.style.setProperty("--screen-zoom", v.toFixed(2));
  const label = $("screenGripLabel");
  if (label) {
    label.textContent = "Zoom " + v.toFixed(1) + "x - " +
      (v > 1.02 ? "2 Finger = verschieben" : "nach oben ziehen = groesser");
  }
  if (persist) {
    try { localStorage.setItem(ZOOM_KEY, v.toFixed(2)); } catch (_) {}
  }
}
(function initScreenZoom() {
  let saved = NaN;
  try { saved = parseFloat(localStorage.getItem(ZOOM_KEY)); } catch (_) {}
  applyScreenZoom(saved, false);
})();
(function bindScreenGrip() {
  const grip = $("screenGrip");
  if (!grip) return;
  let startY = 0, startZoom = 1, dragging = false, moved = false, downAt = 0;
  grip.addEventListener("pointerdown", (ev) => {
    dragging = true; moved = false; downAt = Date.now();
    startY = ev.clientY; startZoom = screenZoom;
    grip.classList.add("dragging");
    try { grip.setPointerCapture(ev.pointerId); } catch (_) {}
    ev.preventDefault();
  });
  grip.addEventListener("pointermove", (ev) => {
    if (!dragging) return;
    const delta = (startY - ev.clientY) / ZOOM_DRAG_PX;
    if (Math.abs(delta) > 0.02) moved = true;
    applyScreenZoom(startZoom + delta, false);
    ev.preventDefault();
  });
  const finish = (ev) => {
    if (!dragging) return;
    dragging = false;
    grip.classList.remove("dragging");
    if (moved) applyScreenZoom(screenZoom, true);
    else if (Date.now() - downAt < 350) applyScreenZoom(screenZoom > 1.5 ? 1 : 2, true);
    if (ev && ev.pointerId != null) {
      try { grip.releasePointerCapture(ev.pointerId); } catch (_) {}
    }
  };
  grip.addEventListener("pointerup", finish);
  grip.addEventListener("pointercancel", finish);
})();
function waitIceComplete(pc, ms) {
  return new Promise((res) => {
    if (pc.iceGatheringState === "complete") return res();
    pc.onicegatheringstatechange = () => {
      if (pc.iceGatheringState === "complete") res();
    };
    setTimeout(res, ms);
  });
}
async function openRtcScreen() {
  if (rtcPc || rtcWs) return;
  try {
    if (!window.RTCPeerConnection) throw new Error("kein WebRTC");
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(proto + "//" + location.host + "/ws/rtc");
    await new Promise((res, rej) => {
      ws.onopen = res;
      ws.onerror = () => rej(new Error("rtc ws"));
    });
    const pc = new RTCPeerConnection();
    rtcPc = pc; rtcWs = ws;
    rtcVideoSeen = false;
    const dc = pc.createDataChannel("input");
    window._rtcDc = dc;
    dc.onclose = () => { if (window._rtcDc === dc) window._rtcDc = null; };
    dc.onerror = () => { if (window._rtcDc === dc) window._rtcDc = null; };
    const tr = pc.addTransceiver("video", { direction: "recvonly" });
    // H.264 erzwingen: Handys dekodieren H.264 in Hardware (VP8 = Software = Stottern)
    try {
      const caps = (window.RTCRtpReceiver && RTCRtpReceiver.getCapabilities)
        ? RTCRtpReceiver.getCapabilities("video")
        : null;
      if (caps && caps.codecs) {
        const h264 = caps.codecs.filter(
          (c) => /^video\/H264/i.test(c.mimeType)
        );
        if (h264.length) tr.setCodecPreferences(h264);
      }
    } catch (_) {}
    pc.ontrack = (ev) => {
      if (pc !== rtcPc) return;
      const stream = (ev.streams && ev.streams[0]) || new MediaStream([ev.track]);
      const video = $("screenVideo");
      if (screenUrl) { URL.revokeObjectURL(screenUrl); screenUrl = null; }
      video.srcObject = null;
      video.srcObject = stream;
      showScreenVideo();
      video.play().catch(() => {});
    };
    ws.onmessage = async (ev) => {
      try {
        const d = JSON.parse(ev.data);
        if (d.type === "answer" && pc) {
          await pc.setRemoteDescription({ type: "answer", sdp: d.sdp });
        } else if (d.type === "error") {
          rtcFallback();
        }
      } catch (_) { /* egal */ }
    };
    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    await waitIceComplete(pc, 4000);
    ws.send(JSON.stringify({
      type: "offer",
      sdp: pc.localDescription.sdp,
      fps: streamCfg.fps,
      maxWidth: streamCfg.width,
    }));
    screenWs = ws;
    if (screenTimer) { clearInterval(screenTimer); screenTimer = null; }
    if (rtcWatchdog) clearTimeout(rtcWatchdog);
    rtcWatchdog = setTimeout(() => {
      if (!rtcVideoSeen && pc.connectionState !== "connected") rtcFallback();
    }, 6000);
    pc.onconnectionstatechange = () => {
      if (pc.connectionState === "connected" && rtcWatchdog) clearTimeout(rtcWatchdog);
      if (pc !== rtcPc) return;
      if (pc.connectionState === "failed" && !rtcVideoSeen) rtcFallback();
    };
  } catch (e) {
    rtcFallback();
  }
}
function stopRtc() {
  window._rtcDc = null;
  try { if (rtcPc) { rtcPc.close(); rtcPc = null; } } catch (_) {}
  try { if (rtcWs) { rtcWs.close(); rtcWs = null; } } catch (_) {}
  if (rtcWatchdog) { clearTimeout(rtcWatchdog); rtcWatchdog = null; }
  rtcVideoSeen = false;
  const v = $("screenVideo");
  if (v.srcObject) { v.pause(); v.srcObject = null; }
  v.classList.add("hidden");
  $("screenImg").classList.remove("hidden");
}
function rtcFallback() {
  stopRtc();
  if (screenPanelOpen) startMjpegScreen();
}
function startMjpegScreen() {
  try {
    if (screenWs && screenWs.readyState <= 1) return;
    showScreenImg();
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(proto + "//" + location.host + "/ws/screen?w=" +
      encodeURIComponent(streamCfg.width) + "&fps=" + encodeURIComponent(streamCfg.fps));
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      screenWs = ws;
      if (screenTimer) { clearInterval(screenTimer); screenTimer = null; }
    };
    ws.onmessage = (ev) => {
      if (rtcVideoSeen) return; // RTC laeuft -> kein Wechsel mehr auf JPEG
      const blob = new Blob([ev.data], { type: "image/jpeg" });
      if (screenUrl) URL.revokeObjectURL(screenUrl);
      screenUrl = URL.createObjectURL(blob);
      $("screenImg").src = screenUrl;
      $("screenImg").alt = "PC-Bildschirm";
      showScreenImg();
    };
    ws.onerror = () => { try { ws.close(); } catch (_) {} };
    ws.onclose = () => {
      if (screenWs !== ws) return;
      screenWs = null;
      if (!screenPanelOpen) return;
      if (!screenTimer) {
        screenTimer = setInterval(refreshScreen, 600);
        refreshScreen();
      }
      setTimeout(openScreenWs, 1500);
    };
    screenWs = ws;
  } catch (_) { screenWs = null; }
}
function openScreenWs() {
  if (screenWs && screenWs.readyState <= 1) return;
  if (rtcPc || rtcWs) return;
  if (!window.RTCPeerConnection) { startMjpegScreen(); return; }
  openRtcScreen();
}
function stopScreen() {
  screenPanelOpen = false;
  disableRemote();
  stopRtc();
  if (screenWs) { try { screenWs.close(); } catch (_) {} screenWs = null; }
  if (screenTimer) { clearInterval(screenTimer); screenTimer = null; }
  if (screenUrl) { URL.revokeObjectURL(screenUrl); screenUrl = null; }
  $("screenImg").removeAttribute("src");
  const panel = $("screenPanel");
  if (panel) panel.classList.remove("screen-big");
  if (document.fullscreenElement) {
    const fn = document.exitFullscreen || document.webkitExitFullscreen;
    if (fn) fn.call(document).catch(() => {});
  }
}
$("screenBtn").addEventListener("click", () => {
  const p = $("screenPanel");
  if (p.classList.contains("hidden")) {
    p.classList.remove("hidden");
    screenPanelOpen = true;
    screenTimer = setInterval(refreshScreen, 600);
    refreshScreen();
    openScreenWs();
  } else {
    p.classList.add("hidden");
    stopScreen();
  }
});
$("screenClose").addEventListener("click", () => {
  $("screenPanel").classList.add("hidden");
  stopScreen();
});
// Wisch-Gesten im Bildschirm-Panel komplett abfangen.
// Ohne das deutet Chrome ein Ziehen nach unten als "Seite neu laden" -
// genau das hat die Steuerung mitten im Benutzen beendet.
$("screenPanel").addEventListener("touchmove", (ev) => {
  ev.preventDefault();
}, { passive: false });
document.addEventListener("touchmove", (ev) => {
  if (screenPanelOpen) ev.preventDefault();
}, { passive: false });
// Fullscreen auf das ganze Panel legen (nicht nur das Bild), damit die
// Klick-Leiste unten sichtbar bleibt.
$("screenBig").addEventListener("click", () => {
  const panel = $("screenPanel");
  if (document.fullscreenElement) {
    const fn = document.exitFullscreen || document.webkitExitFullscreen;
    if (fn) fn.call(document).catch(() => {});
    return;
  }
  if (panel.classList.contains("screen-big")) {
    panel.classList.remove("screen-big");
    return;
  }
  if (panel.requestFullscreen) {
    // Manche Browser (bzw. eingebettete Ansichten) beantworten den
    // Fullscreen-Wunsch gar nicht: dann wenigstens die eingebaute
    // Vollbild-Ansicht zeigen, damit die Klick-Leiste sichtbar bleibt.
    const fallback = () => {
      if (document.fullscreenElement !== panel) panel.classList.add("screen-big");
    };
    try {
      const req = panel.requestFullscreen();
      if (req && req.then) {
        req.then(() => setTimeout(fallback, 350)).catch(fallback);
      }
      setTimeout(fallback, 700);
    } catch (_) {
      fallback();
    }
  } else if (panel.webkitRequestFullscreen) {
    panel.webkitRequestFullscreen();
  } else {
    panel.classList.add("screen-big");
  }
});
document.addEventListener("fullscreenchange", () => {
  const panel = $("screenPanel");
  if (panel) panel.classList.remove("screen-big");
});
async function refreshScreen() {
  if (screenWs && screenWs.readyState === 1) return;
  try {
    const r = await fetch("/api/screen?t=" + Date.now() + "&w=" +
      encodeURIComponent(streamCfg.width));
    const ct = r.headers.get("content-type") || "";
    if (ct.startsWith("image/")) {
      const blob = await r.blob();
      if (screenUrl) URL.revokeObjectURL(screenUrl);
      screenUrl = URL.createObjectURL(blob);
      $("screenImg").src = screenUrl;
      $("screenImg").alt = "PC-Bildschirm";
    } else {
      const j = await r.json().catch(() => ({}));
      $("screenImg").alt = j.error || "Bildschirm nicht verfuegbar";
    }
  } catch (e) {
    $("screenImg").alt = "Fehler: " + e.message;
  }
}

/* ---------- Live-Steuerung (Handy -> PC) ---------- */
let remoteOn = false;
let remoteMeta = null;
let remoteMode = "mouse"; // "mouse" | "scroll"
function remoteBox() {
  const el = screenEl();
  const r = el.getBoundingClientRect();
  const mr = remoteMeta.width / remoteMeta.height;
  const vr = r.width / r.height;
  let dw, dh, ox = 0, oy = 0;
  if (vr > mr) {
    dh = r.height; dw = r.height * mr; ox = (r.width - dw) / 2;
  } else {
    dw = r.width; dh = r.width / mr; oy = (r.height - dh) / 2;
  }
  return { dx: r.left + ox, dy: r.top + oy, dw, dh };
}
function toScreen(px, py) {
  const b = remoteBox();
  const x = (px - b.dx) / b.dw * remoteMeta.width;
  const y = (py - b.dy) / b.dh * remoteMeta.height;
  return {
    x: Math.round(Math.max(0, Math.min(x, remoteMeta.width - 1))),
    y: Math.round(Math.max(0, Math.min(y, remoteMeta.height - 1))),
  };
}
let remoteWs = null;
let remoteQueue = [];
let remoteRetry = null;
let remotePing = null;

function ensureRemoteWs() {
  if (remoteWs && (remoteWs.readyState === 0 || remoteWs.readyState === 1)) return remoteWs;
  if (!remoteOn) return null;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  let ws = null;
  try { ws = new WebSocket(proto + "//" + location.host + "/ws/remote"); } catch (_) { return null; }
  remoteWs = ws;
  ws.onopen = () => {
    if (remoteWs !== ws) return;
    if (remoteRetry) { clearTimeout(remoteRetry); remoteRetry = null; }
    const q = remoteQueue;
    remoteQueue = [];
    q.forEach((m) => { try { ws.send(m); } catch (_) { /* egal */ } });
  };
  ws.onerror = () => { try { ws.close(); } catch (_) { /* egal */ } };
  ws.onclose = () => {
    if (remoteWs !== ws) return;
    remoteWs = null;
    // Solange gesteuert wird, immer wieder verbinden. Vorher blieb die
    // Leitung nach einem Abbruch tot und die Steuerung reagierte nicht mehr.
    if (!remoteOn || remoteRetry) return;
    remoteRetry = setTimeout(() => { remoteRetry = null; ensureRemoteWs(); }, 700);
  };
  return ws;
}
function closeRemoteWs() {
  if (remoteRetry) { clearTimeout(remoteRetry); remoteRetry = null; }
  remoteQueue = [];
  if (remoteWs) { try { remoteWs.close(); } catch (_) {} remoteWs = null; }
}
async function postRemote(body) {
  await api("/api/remote", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body,
  });
}
async function remote(action, payload) {
  if (!remoteOn) return;
  const body = JSON.stringify(Object.assign({ action: action }, payload || {}));
  // Eingaben laufen bewusst NUR ueber den WebSocket: der Datenkanal von
  // WebRTC blieb nach einem Netzwerkwechsel manchmal scheinbar offen und
  // verschluckte dann jede Eingabe, ohne dass es auffiel.
  const ws = ensureRemoteWs();
  if (ws) {
    if (ws.readyState === 1) {
      try { ws.send(body); return; } catch (_) { /* weiter unten */ }
    } else {
      remoteQueue.push(body);
      if (remoteQueue.length > 24) remoteQueue = remoteQueue.slice(-24);
      return;
    }
  }
  try {
    await postRemote(body);
  } catch (e) {
    addBubble("tool", "Steuerung: " + e.message);
  }
}
function disableRemote() {
  remoteOn = false;
  remoteMeta = null;
  closeRemoteWs();
  if (remotePing) { clearInterval(remotePing); remotePing = null; }
  $("remoteBtn").classList.remove("recording");
  $("remoteBar").classList.add("hidden");
  $("remoteKeys").classList.add("hidden");
}
$("remoteBtn").addEventListener("click", async () => {
  if (remoteOn) { disableRemote(); return; }
  try {
    const m = await api("/api/remote/meta");
    remoteMeta = { width: m.width, height: m.height };
  } catch (e) {
    addBubble("tool", "Steuerung nicht verfuegbar: " + e.message);
    return;
  }
  remoteOn = true;
  $("remoteBtn").classList.add("recording");
  $("remoteBar").classList.remove("hidden");
  // WICHTIG: Altesten Maus-Start-Zustand löschen, damit die Cursor-Bewegung
  // nicht aus einer vorherigen Sitzung "nachhallt".
  window._remStart = null;
  ensureRemoteWs();
  // Lebenszeichen: verhindert, dass eine stille Leitung (WLAN -> Mobilfunk)
  // unbemerkt einschläft.
  if (!remotePing) {
    remotePing = setInterval(() => { if (remoteOn) remote("ping", {}); }, 20000);
  }
  addBubble("tool", "Live-Steuerung aktiv: Ziehen = Maus bewegen, Tippen = Klick an der Cursorposition.");
});
function bindRemoteTarget(el) {
  el.addEventListener("touchstart", (ev) => {
    // Zwei Finger = Bildausschnitt verschieben (nur bei Zoom > 1 sinnvoll).
    if (ev.touches.length >= 2 && screenPanelOpen) {
      window._panLast = { x: ev.touches[0].clientX, y: ev.touches[0].clientY };
      window._remStart = null;
      ev.preventDefault();
      return;
    }
    if (!remoteOn) { ev.preventDefault(); return; }
    const t = ev.touches[0];
    window._remStart = { x: t.clientX, y: t.clientY, moved: false, acc: 0, t: 0 };
    window._lastTouchPoint = { x: t.clientX, y: t.clientY };
    ev.preventDefault();
  }, { passive: false });
  el.addEventListener("touchmove", (ev) => {
    if (ev.touches.length >= 2 && window._panLast) {
      const t0 = ev.touches[0];
      const wrap = $("screenWrap");
      wrap.scrollLeft -= t0.clientX - window._panLast.x;
      wrap.scrollTop -= t0.clientY - window._panLast.y;
      window._panLast = { x: t0.clientX, y: t0.clientY };
      ev.preventDefault();
      return;
    }
    const s = window._remStart;
    if (!remoteOn || !s) { ev.preventDefault(); return; }
    const t = ev.touches[0];
    const now = Date.now();
    const dx = t.clientX - s.x, dy = t.clientY - s.y;
    if (Math.abs(dx) + Math.abs(dy) > 14) s.moved = true;
    if (remoteMode === "scroll") {
      s.acc += dy;
    } else if (now - s.t > 40) {
      s.t = now;
      // Relative Bewegung seit dem letzten gesendeten Touch-Punkt
      const last = window._lastTouchPoint;
      if (last) {
        const d = toDelta(t.clientX - last.x, t.clientY - last.y);
        remote("moveDelta", { dx: Math.round(d.dx), dy: Math.round(d.dy) });
      }
      window._lastTouchPoint = { x: t.clientX, y: t.clientY };
    }
    ev.preventDefault();
  }, { passive: false });
  el.addEventListener("touchend", (ev) => {
    window._panLast = null;
    const s = window._remStart;
    window._remStart = null;
    if (!remoteOn || !s) return;
    if (remoteMode === "scroll") {
      const units = Math.max(-1200, Math.min(1200, Math.round(-s.acc / 8)));
      if (units) remote("scroll", { amount: units });
      return;
    }
    // Klick NICHT an den Tipp-Punkt springen lassen: der Finger hat den
    // Cursor vorher per Ziehen positioniert, dort soll der Klick landen.
    if (!s.moved) remote("click", { button: "left", clicks: 1 });
  });
  el.addEventListener("mousedown", (ev) => {
    if (!remoteOn || ev.button !== 0) return;
    window._remStart = { x: ev.clientX, y: ev.clientY, moved: false, acc: 0, t: 0 };
    window._lastMovePoint = { x: ev.clientX, y: ev.clientY };
  });
}
function toDelta(pdx, pdy) {
  const b = remoteBox();
  return {
    dx: pdx / b.dw * remoteMeta.width,
    dy: pdy / b.dh * remoteMeta.height,
  };
}
["screenImg", "screenVideo"].forEach((id) => bindRemoteTarget($(id)));
window._lastMoveT = 0;
window._lastMovePoint = null;
window.addEventListener("mousemove", (ev) => {
  const s = window._remStart;
  if (!remoteOn || !s || remoteMode === "scroll") return;
  const now = Date.now();
  if (Math.abs(ev.clientX - s.x) + Math.abs(ev.clientY - s.y) > 8) s.moved = true;
  if (s.moved && now - s.t > 40) {
    s.t = now;
    // Relative Bewegung (Delta) seit dem letzten gesendeten Punkt,
    // skaliert vom Browser-Pixel auf virtuelle Bildschirm-Pixel.
    const last = window._lastMovePoint;
    if (last) {
      const d = toDelta(ev.clientX - last.x, ev.clientY - last.y);
      remote("moveDelta", { dx: Math.round(d.dx), dy: Math.round(d.dy) });
    }
    window._lastMovePoint = { x: ev.clientX, y: ev.clientY };
  }
});
window.addEventListener("mouseup", (ev) => {
  const s = window._remStart;
  window._remStart = null;
  if (!remoteOn || !s) return;
  if (remoteMode === "scroll") {
    const units = Math.max(-600, Math.min(600, Math.round((s.y - ev.clientY) / 6)));
    if (units) remote("scroll", { amount: units });
    return;
  }
  if (!s.moved) remote("click", { button: "left", clicks: 1 });
});
$("rbLeft").addEventListener("click", () => remote("click", { button: "left", clicks: 1 }));
$("rbMid").addEventListener("click", () => remote("click", { button: "middle", clicks: 1 }));
$("rbRight").addEventListener("click", () => remote("click", { button: "right", clicks: 1 }));
$("rbDbl").addEventListener("click", () => remote("click", { button: "left", clicks: 2 }));
$("rbMode").addEventListener("click", () => {
  remoteMode = remoteMode === "mouse" ? "scroll" : "mouse";
  $("rbMode").textContent = remoteMode === "mouse" ? "Maus" : "Scroll";
});
$("rbKeys").addEventListener("click", () => $("remoteKeys").classList.toggle("hidden"));
$("rbType").addEventListener("click", () => {
  const inp = $("remoteInput");
  const txt = inp.value;
  if (!txt.trim()) return;
  remote("type", { text: txt });
  inp.value = "";
  $("remoteKeys").classList.add("hidden");
});
$("remoteInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("rbType").click();
  else if (e.key === "Escape") $("remoteKeys").classList.add("hidden");
});
document.querySelectorAll(".remote-quick button").forEach((b) => {
  b.addEventListener("click", () => remote("key", { combo: b.dataset.combo }));
});

/* ---------- Handy-Kamera an PC senden (Handy -> PC) ---------- */
let camStream = null, camTimer = null, camInflight = 0, camWs = null;
const CAM_MAX_INFLIGHT = 1;
function camToken() {
  const m = document.cookie.split("; ").find((c) => c.startsWith("jarvis_web="));
  return m ? decodeURIComponent(m.split("=")[1]) : "";
}
function openCamWs() {
  try {
    if (camWs && camWs.readyState <= 1) return;
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(proto + "//" + location.host + "/ws/cam");
    ws.binaryType = "arraybuffer";
    ws.onerror = () => { try { ws.close(); } catch (_) {} };
    ws.onclose = () => {
      camWs = null;
      if (camStream) setTimeout(openCamWs, 1500);
    };
    camWs = ws;
  } catch (_) { camWs = null; }
}
const camVideo = $("camPreview");
const camCanvas = document.createElement("canvas");
function stopCam() {
  if (camTimer) { clearInterval(camTimer); camTimer = null; }
  if (camWs) { try { camWs.close(); } catch (_) {} camWs = null; }
  if (camStream) { camStream.getTracks().forEach((t) => t.stop()); camStream = null; }
  if (camVideo) camVideo.srcObject = null;
  $("camBtn").classList.remove("recording");
  $("camPanel").classList.add("hidden");
}
$("camClose").addEventListener("click", stopCam);
$("camBtn").addEventListener("click", async () => {
  if (camStream) { stopCam(); return; }
  try {
    camStream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: "environment", width: { ideal: 1280 }, height: { ideal: 720 } }, audio: false,
    });
  } catch (e) {
    addBubble("tool", "Kamera nicht verfuegbar: " + e.message);
    return;
  }
  camVideo.srcObject = camStream;
  await camVideo.play();
  $("camPanel").classList.remove("hidden");
  $("camBtn").classList.add("recording");
  openCamWs();
  camTimer = setInterval(uploadCamFrame, 100);
});
async function uploadCamFrame() {
  if (camInflight >= CAM_MAX_INFLIGHT) return;
  camInflight++;
  try {
    if (!camVideo.videoWidth) return;
    const w = 640, h = Math.round(camVideo.videoHeight * (w / camVideo.videoWidth));
    camCanvas.width = w; camCanvas.height = h;
    camCanvas.getContext("2d").drawImage(camVideo, 0, 0, w, h);
    const blob = await new Promise((res) => camCanvas.toBlob(res, "image/jpeg", 0.6));
    if (!blob) return;
    if (camWs && camWs.readyState === 1) {
      camWs.send(await blob.arrayBuffer());
      return;
    }
    const fd = new FormData();
    fd.append("frame", blob, "frame.jpg");
    await fetch("/api/camframe", { method: "POST", body: fd });
  } catch (_) { /* Frame verworfen */ }
  finally { camInflight--; }
}

/* ---------- Stimme (TTS) aendern ---------- */
let vEdgeVoices = [], vPiperVoices = [];
async function fetchVoices() {
  try {
    const v = await api("/api/tts/voice");
    $("vEngine").value = v.engine || "edge";
    webTts = v.enabled !== false;
    updateTtsButton();
    vEdgeVoices = v.edge_voices || [];
    vPiperVoices = v.piper_voices || [];
    const e = $("vEdge");
    e.innerHTML = "";
    vEdgeVoices.forEach((vv) => {
      const o = document.createElement("option");
      o.value = vv.id; o.textContent = vv.id + " - " + vv.label;
      if (vv.id === v.edge_voice) o.selected = true;
      e.appendChild(o);
    });
    const p = $("vPiper");
    p.innerHTML = "";
    vPiperVoices.forEach((vv) => {
      const o = document.createElement("option");
      o.value = vv; o.textContent = vv;
      if (vv === v.piper_voice) o.selected = true;
      p.appendChild(o);
    });
    $("vPitch").value = Number(v.pitch || 0);
    $("vRate").value = Number(v.rate || 185);
    $("vWarmth").value = Number(v.warmth || 0);
    $("vVolume").value = Math.round(Number(v.volume != null ? v.volume : 0.9) * 100);
    updateVSliders();
    updateVMode();
    if ((v.engine || "") === "piper" && !vPiperVoices.length) {
      $("vInfo").textContent =
        "Piper ist nicht installiert - es spricht die Windows-Stimme. " +
        "Nimm Edge TTS fuer die natuerliche Stimme.";
    }
  } catch (e) {
    $("vInfo").textContent = e.message;
  }
}

function updateVSliders() {
  $("vPitchVal").textContent = $("vPitch").value;
  $("vRateVal").textContent = $("vRate").value;
  $("vWarmthVal").textContent = $("vWarmth").value;
  $("vVolumeVal").textContent = $("vVolume").value;
}
function updateVMode() {
  const eng = $("vEngine").value;
  const piperOnly = eng === "piper" || eng === "sapi";
  $("vEdgeLabel").style.display = piperOnly ? "none" : "";
  $("vEdge").style.display = piperOnly ? "none" : "";
  const edgeOnly = eng === "edge" || eng === "sapi";
  $("vPiperLabel").style.display = edgeOnly ? "none" : "";
  $("vPiper").style.display = edgeOnly ? "none" : "";
  if (eng === "sapi" && !$("vPiper").selectedOptions.length) {
    $("vPiper").innerHTML = "";
    const o = document.createElement("option");
    o.value = ""; o.textContent = "(Windows-Standard)";
    $("vPiper").appendChild(o);
  }
}
async function saveV() {
  const body = { engine: $("vEngine").value };
  const eSel = $("vEdge").selectedOptions;
  const pSel = $("vPiper").selectedOptions;
  if (eSel.length) body.edge_voice = eSel[0].value;
  if (pSel.length) body.piper_voice = pSel[0].value;
  body.pitch = Number($("vPitch").value);
  body.rate = Number($("vRate").value);
  body.warmth = Number($("vWarmth").value);
  body.volume = Number($("vVolume").value) / 100;
  try {
    await api("/api/tts/voice", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    $("vInfo").textContent = "Gespeichert - wirkt bei der naechsten Antwort.";
  } catch (e) {
    $("vInfo").textContent = e.message;
  }
}
$("voiceBtn").addEventListener("click", () => {
  $("vInfo").textContent = "";
  $("voicePanel").classList.remove("hidden");
  fetchVoices();
});
$("vClose").addEventListener("click", () => $("voicePanel").classList.add("hidden"));
$("vEngine").addEventListener("change", () => { updateVMode(); saveV(); });
$("vEdge").addEventListener("change", saveV);
$("vPiper").addEventListener("change", saveV);
let vSaveTimer = null;
function saveVSoon() {
  updateVSliders();
  clearTimeout(vSaveTimer);
  vSaveTimer = setTimeout(saveV, 350);
}
["vPitch", "vRate", "vWarmth", "vVolume"].forEach((id) => {
  $(id).addEventListener("input", saveVSoon);
});
$("vTest").addEventListener("click", async () => {
  await saveV();
  $("vInfo").textContent = "";
  try {
    const r = await api("/api/tts/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: "Hallo, so klingt meine neue Stimme." }),
    });
    playJarvisAudio(r.url);
  } catch (e) {
    $("vInfo").textContent = e.message;
  }
});

/* ---------- Stream-Einstellungen ---------- */
loadStreamCfg();
$("screenCfg").addEventListener("click", () => {
  $("screenSettings").classList.toggle("hidden");
});
$("screenRes").addEventListener("change", () => {
  streamCfg.width = Number($("screenRes").value) || 1280;
  applyStreamCfg();
});
$("screenFps").addEventListener("change", () => {
  streamCfg.fps = Number($("screenFps").value) || 15;
  applyStreamCfg();
});

/* ---------- Start ---------- */
ensureAuth();