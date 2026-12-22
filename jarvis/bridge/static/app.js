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
// Zeitpunkt der letzten Zustandsmeldung vom Server. Bleibt sie aus
// (Server-Neustart, Netzfehler), darf die Anzeige nicht dauerhaft auf
// "H\u00d6RT ZU" stehen bleiben - genau das war der haengende Zuhoer-Zustand.
let voiceStateAt = 0;
const VOICE_STATE_MAX_AGE = 2500;
let busyState = false;
let taskPercent = 0;
let taskStep = "";

function currentVoiceState() {
  if (!voiceStateAt || Date.now() - voiceStateAt > VOICE_STATE_MAX_AGE) return "off";
  return voiceState || "off";
}

function renderHero() {
  const hero = $("heroStatus");
  if (!hero) return;
  const state = currentVoiceState();
  let text = "STATUS \u00b7 BEREIT";
  if (!connected) text = "STATUS \u00b7 OFFLINE";
  else if (busyState && taskPercent > 0) {
    // Bau-Modus: grosse Aufgabe laeuft - Fortschritt statt "denkt nach".
    text = "STATUS \u00b7 ARBEITET " + taskPercent + " %";
  } else if (state === "listening") text = "STATUS \u00b7 H\u00d6RT ZU";
  else if (state === "transcribing") text = "STATUS \u00b7 VERSTEHE ...";
  else if (state === "speaking") text = "STATUS \u00b7 SPRICHT ...";
  else if (state === "thinking") text = "STATUS \u00b7 DENKE NACH ...";
  else if (busyState) text = "STATUS \u00b7 DENKT NACH";
  // Nur schreiben, wenn sich etwas aendert: spart Layoutarbeit im Polling.
  if (hero.textContent !== text) hero.textContent = text;
  const title = taskStep || "";
  if (hero.title !== title) hero.title = title;
}

window.jarvisVoiceState = (state, busy, progress, step) => {
  voiceState = state || "off";
  voiceStateAt = Date.now();
  busyState = Boolean(busy);
  taskPercent = Number(progress) || 0;
  taskStep = step || "";
  renderHero();
};

// Waechter: kommt keine frische Zustandsmeldung mehr, faellt die Anzeige auf
// BEREIT zurueck, statt ewig "HOERT ZU" anzuzeigen.
setInterval(() => {
  if (voiceState !== "off" && currentVoiceState() === "off") {
    voiceState = "off";
    renderHero();
  }
}, 1000);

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
// Ohne gesetzte PIN gibt es keinen Login-Bildschirm. Die Bildschirmfreigabe
// verlangt aber eine echte Sitzung in _sessions. Darum holt sich das Geraet
// dann einmalig eine Sitzung ueber /api/login mit leerem Passwort. Ist eine
// PIN gesetzt, passiert hier nichts.
async function ensureLoginSession() {
  try {
    const st = await fetch("/api/auth/status").then((r) => r.ok ? r.json() : null);
    if (!st || !st.ok || st.password_required || st.logged_in) return;
    await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: "" }),
    });
  } catch (_) { /* bester Versuch; bei PIN bleibt der Login-Bildschirm */ }
}
async function ensureAuth() {
  try {
    await api("/api/events?since=-1");
    await ensureLoginSession();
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
  startPhoneScreenViewer();
  autoSendPhoneLocation();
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

/* ---------- Chat: klickbare Links + Offline-Karte ---------- */
function _trimUrlTail(url) {
  let tail = "";
  while (/[),.;:!?\]}]$/.test(url)) {
    tail = url.slice(-1) + tail;
    url = url.slice(0, -1);
  }
  return [url, tail];
}

// Macht URLs und lokale /map/<id>-Links im Text antippbar. Wichtig am Handy:
// der Kartendienst liefert Google-Maps-Links als Text; bisher waren sie nur
// toter Text und die Route liess sich nicht im Browser oeffnen.
function appendLinkedText(container, text) {
  const raw = String(text || "");
  const pattern = /(https?:\/\/[^\s<>"']+|\/map\/[A-Za-z0-9_-]+)/g;
  let last = 0;
  let match;
  while ((match = pattern.exec(raw)) !== null) {
    if (match.index > last) {
      container.appendChild(document.createTextNode(raw.slice(last, match.index)));
    }
    const trimmed = _trimUrlTail(match[0]);
    const url = trimmed[0];
    const tail = trimmed[1];
    if (url) {
      const link = document.createElement("a");
      const internal = url.startsWith("/map/");
      link.className = internal
        ? "bubble-link bubble-map-inline"
        : "bubble-link";
      link.href = url;
      link.textContent = url;
      if (!internal) {
        link.target = "_blank";
        link.rel = "noopener noreferrer";
      }
      container.appendChild(link);
    }
    if (tail) container.appendChild(document.createTextNode(tail));
    last = match.index + match[0].length;
  }
  if (last < raw.length) {
    container.appendChild(document.createTextNode(raw.slice(last)));
  }
}

let lastMapShownId = "";

// Zeigt nach einer Antwort einen Knopf zur lokalen Offline-Karte, wenn der
// Karten-Skill gerade eine Route/einen Ort erzeugt hat.
async function addMapAction(bubble) {
  if (!bubble) return;
  try {
    const d = await api("/api/maps/last?max_age=180");
    const map = d && d.map;
    if (!map || !map.id) return;
    if (map.id === lastMapShownId) return;
    const body = bubble.querySelector(".bubble-body");
    if (!body) return;
    if (body.querySelector('a[href^="/map/"]')) return;
    lastMapShownId = map.id;
    bubble.dataset.mapShown = map.id;
    const link = document.createElement("a");
    link.className = "bubble-map-btn";
    link.href = "/map/" + encodeURIComponent(map.id);
    link.textContent = map.kind === "route"
      ? "Route auf Karte öffnen"
      : "Karte öffnen";
    body.appendChild(link);
    const chat = $("chat");
    if (chat) chat.scrollTop = chat.scrollHeight;
  } catch (_) { /* Karte ist ein Zusatz */ }
}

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
    if (text) {
      if (kind === "jarvis") appendLinkedText(body, text);
      else body.textContent = text;
    }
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
      // Kein "Verbunden"-Text mehr: verbunden ist der Normalzustand.
      if ($("statusText").textContent) $("statusText").textContent = "";
      renderHero();
      refreshNeed();
    } catch (e) {
      connected = false;
      $("statusDot").className = "status-dot";
      $("statusText").textContent = "Offline";
      renderHero();
      await sleep(2000);
    }
    // Im Hintergrund (Tab zu / Bildschirm aus) seltener fragen: spart Last.
    await sleep(document.hidden ? 2500 : 900);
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
    case "reply": {
      finishThinking();
      const replyBubble = addBubble("jarvis", ev.text);
      addMapAction(replyBubble);
      break;
    }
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
      if (ev.url) playWebAudio(ev.url);
      break;
    case "photo":
      addBubble("jarvis", ev.caption || "Screenshot vom PC", ev.url);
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

let lastAudioUrl = "";
let lastAudioAt = 0;

function isPlasmaSkin() {
  return new URLSearchParams(location.search).get("ui") === "plasma";
}

async function playWebAudio(url) {
  /* Dieselbe Antwort nicht zweimal abspielen.
     Zwei Faelle, die wie "er antwortet doppelt" klingen:
     1. Das Desktop-Fenster (?ui=plasma) bekommt die Antwort ZUSAETZLICH von
        der lokalen Stimme (Piper) vorgelesen. Dann hier stumm bleiben -
        sonst laufen zwei Tonspuren gleichzeitig.
     2. Derselbe Audio-Link kommt kurz hintereinander zweimal an. */
  const now = Date.now();
  if (url === lastAudioUrl && now - lastAudioAt < 3000) return;
  if (isPlasmaSkin()) {
    await sleep(300);
    try {
      const d = await api("/api/desktop/level");
      if (d && d.state === "speaking") return;
    } catch (_) {
      // Server nicht erreichbar: dann lieber gar nichts abspielen, statt
      // moeglicherweise doppelt mit der lokalen Stimme zu klingen.
      return;
    }
  }
  lastAudioUrl = url;
  lastAudioAt = now;
  playJarvisAudio(url);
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
  // Nur die sichtbare Anfrage zaehlt: ein alter Key im Set wuerde sonst
  // beantwortet, waehrend der Text bereits die neue Frage zeigt.
  pendingConfirmKeys.clear();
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

/* ---------- Clip-Knopf (vorhandener GPU Screen Recorder) ---------- */
function clipBeep() {
  try {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    const ctx = new AC();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.value = 660;
    gain.gain.setValueAtTime(0.0001, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.12, ctx.currentTime + 0.01);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.11);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.12);
    setTimeout(() => { try { ctx.close(); } catch (_) {} }, 300);
  } catch (_) { /* bester Versuch */ }
}
const clipBtn = $("clipBtn");
if (clipBtn) {
  clipBtn.addEventListener("click", async () => {
    startThinking();
    clipBeep();
    try {
      await api("/api/clip", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
    } catch (e) {
      finishThinking();
      addBubble("tool", "Clip fehlgeschlagen: " + (e.message || e));
    }
  });
}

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
    if (e && (e.name === "NotAllowedError" || e.name === "SecurityError")) {
      if (window.JarvisAndroid) openPermPanel();
      addBubble("tool", "Mikrofon-Berechtigung fehlt. Bitte im Panel „Berechtigungen“ auf Erlauben tippen.");
    } else {
      addBubble("tool", "Mikrofon nicht erreichbar: " + (e.message || e.name || e));
    }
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
async function refreshHealth() {
  if (document.hidden) return;
  try {
    const h = await api("/api/health");
    connected = true;
    $("statusDot").className = h.busy ? "status-dot busy" : "status-dot online";
    $("statusText").textContent = h.busy ? "Denkt nach ..." : "";
    busyState = Boolean(h.busy);
    renderHero();
    if (h.model && $("modelName").textContent !== h.model) $("modelName").textContent = h.model;
  } catch (_) { /* egal */ }
}
setInterval(refreshHealth, 5000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshHealth(); });

/* ---------- PC-Bildschirm ansehen (PC -> Handy) ---------- */
/* Primaer: WebRTC (Echtzeit, H.264/VP8). Fallback: MJPEG-WebSocket. */
let screenTimer = null;
let screenWs = null;
let screenPanelOpen = false;
let screenPipeline = null;
let screenBackCanvas = null;
let screenCanvasCtx = null;
let screenFrameSeen = false;
let screenPacketErrors = 0;
window.__jarvisScreenStats = null;
let rtcPc = null;
let rtcWs = null;
let rtcWatchdog = null;
let rtcVideoSeen = false; // Video-Frames sind angekommen -> nicht mehr auf MJPG wechseln

/* Aufloesung, FPS und Qualitaet aller Streams - eine Quelle der Wahrheit.
   Server: GET/POST /api/stream-settings; Fallback ist localStorage. */
const STREAM_KEY = "jarvis.screenStream"; // altes Panel-Format, nur noch lesen
const STREAM_SETTINGS_KEY = "jarvis.streamSettings";
const STREAM_DEFAULTS = {
  screen_width: 1280, screen_fps: 15, screen_quality: 70,
  phone_cam_fps: 10, phone_cam_width: 640, phone_cam_quality: 60,
  phone_screen_fps: 5, phone_screen_width: 720, phone_screen_quality: 60,
};
const STREAM_LIMITS = {
  screen_width: [320, 3840], screen_fps: [1, 60], screen_quality: [20, 95],
  phone_cam_fps: [1, 30], phone_cam_width: [320, 1920], phone_cam_quality: [20, 95],
  phone_screen_fps: [1, 30], phone_screen_width: [320, 1920], phone_screen_quality: [20, 95],
};
let streamSettings = Object.assign({}, STREAM_DEFAULTS);
/* Kurzform fuer den PC-Stream (WebRTC + MJPEG-Fallback). */
let streamCfg = { width: 1280, fps: 15, quality: 70 };

function clampStreamValue(key, value) {
  const lim = STREAM_LIMITS[key];
  const n = Math.round(Number(value));
  if (!lim || !isFinite(n)) return STREAM_DEFAULTS[key];
  return Math.max(lim[0], Math.min(lim[1], n));
}
function syncStreamControls() {
  const set = (id, v) => {
    const el = $(id);
    if (el && String(el.value) !== String(v)) el.value = String(v);
  };
  set("screenRes", streamSettings.screen_width);
  set("screenFps", streamSettings.screen_fps);
  set("screenQual", streamSettings.screen_quality);
  set("ssScreenRes", streamSettings.screen_width);
  set("ssScreenFps", streamSettings.screen_fps);
  set("ssScreenQual", streamSettings.screen_quality);
  set("ssCamFps", streamSettings.phone_cam_fps);
  set("ssCamRes", streamSettings.phone_cam_width);
  set("ssCamQual", streamSettings.phone_cam_quality);
  set("ssPhoneFps", streamSettings.phone_screen_fps);
  set("ssPhoneRes", streamSettings.phone_screen_width);
  set("ssPhoneQual", streamSettings.phone_screen_quality);
  const info = $("screenCfgInfo");
  if (info) {
    info.textContent = streamSettings.screen_width + " px \u00b7 " +
      streamSettings.screen_fps + " FPS \u00b7 Q" + streamSettings.screen_quality;
  }
}
function setStreamSettingValues(partial, opts) {
  opts = opts || {};
  let changedScreen = false, changedCam = false, changedPhone = false;
  if (partial && typeof partial === "object") {
    Object.keys(STREAM_DEFAULTS).forEach((key) => {
      if (partial[key] === undefined || partial[key] === null) return;
      const v = clampStreamValue(key, partial[key]);
      if (v === streamSettings[key]) return;
      streamSettings[key] = v;
      if (key.indexOf("screen_") === 0) changedScreen = true;
      else if (key.indexOf("phone_cam_") === 0) changedCam = true;
      else changedPhone = true;
    });
  }
  streamCfg.width = streamSettings.screen_width;
  streamCfg.fps = streamSettings.screen_fps;
  streamCfg.quality = streamSettings.screen_quality;
  syncStreamControls();
  try { localStorage.setItem(STREAM_SETTINGS_KEY, JSON.stringify(streamSettings)); } catch (_) {}
  if (changedCam && camStream) restartCamLoop();
  if (changedPhone) pushPhoneScreenConfig();
  if (changedScreen && opts.restart !== false) restartScreenStream();
  return { changedScreen: changedScreen, changedCam: changedCam, changedPhone: changedPhone };
}
function loadStreamCfg() {
  try {
    const saved = JSON.parse(localStorage.getItem(STREAM_SETTINGS_KEY) || "null");
    if (saved && typeof saved === "object") setStreamSettingValues(saved, { restart: false });
  } catch (_) {}
  try {
    // Alte Werte aus dem frueheren PC-Stream-Panel uebernehmen.
    const old = JSON.parse(localStorage.getItem(STREAM_KEY) || "{}");
    const legacy = {};
    if (old && Number(old.width)) legacy.screen_width = old.width;
    if (old && Number(old.fps)) legacy.screen_fps = old.fps;
    if (Object.keys(legacy).length) setStreamSettingValues(legacy, { restart: false });
  } catch (_) {}
  streamCfg.width = streamSettings.screen_width;
  streamCfg.fps = streamSettings.screen_fps;
  streamCfg.quality = streamSettings.screen_quality;
  syncStreamControls();
}
async function loadStreamSettingsFromServer() {
  try {
    const resp = await fetch("/api/stream-settings", { cache: "no-store" });
    if (!resp.ok) throw new Error("status " + resp.status);
    const data = await resp.json();
    if (data && data.ok && data.settings) {
      setStreamSettingValues(data.settings, { restart: true });
      return true;
    }
  } catch (_) { /* Offline/aelterer Server: localStorage-Werte bleiben */ }
  return false;
}
async function saveStreamSettings(partial) {
  setStreamSettingValues(partial, { restart: true });
  try {
    const resp = await fetch("/api/stream-settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(partial || {}),
    });
    if (!resp.ok) return false;
    const data = await resp.json().catch(() => null);
    if (data && data.ok && data.settings) {
      setStreamSettingValues(data.settings, { restart: true });
    }
    return true;
  } catch (_) { return false; }
}
function applyStreamCfg() {
  saveStreamSettings({
    screen_width: streamSettings.screen_width,
    screen_fps: streamSettings.screen_fps,
    screen_quality: streamSettings.screen_quality,
  });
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
  const c = $("screenCanvas");
  if (v) v.classList.remove("hidden");
  if (i) i.classList.add("hidden");
  if (c) c.classList.add("hidden");
  rtcVideoSeen = true;
}
function showScreenImg() {
  const v = $("screenVideo");
  const i = $("screenImg");
  const c = $("screenCanvas");
  if (v) {
    if (v.srcObject) { v.pause(); v.srcObject = null; }
    if (!v.classList.contains("hidden")) v.classList.add("hidden");
  }
  if (i) i.classList.add("hidden");
  if (c) {
    // Canvas erst zeigen, wenn wirklich ein Frame gezeichnet wurde -
    // sonst erscheint beim Oeffnen/Neuverbinden ein schwarzes Rechteck.
    if (screenFrameSeen) c.classList.remove("hidden");
    else c.classList.add("hidden");
  }
}
function setScreenMsg(text) {
  const box = $("screenMsg");
  if (!box) return;
  if (text) { box.textContent = text; box.classList.remove("hidden"); }
  else { box.textContent = ""; box.classList.add("hidden"); }
}
// Ein Frame wird erst vollstaendig dekodiert und in einen Back-Canvas gelegt;
// erst dann wird das sichtbare Canvas in EINEM drawImage-Aufruf aktualisiert.
// Fehlerhafte/fehlende Frames lassen das letzte gueltige Bild stehen.
function decodeScreenFrame(item) {
  return new Promise((resolve) => {
    if (!item || !item.blob || !screenPanelOpen || rtcVideoSeen) {
      resolve("cancelled");
      return;
    }
    const url = URL.createObjectURL(item.blob);
    const probe = new Image();
    let finished = false;
    const finish = (ok) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      try { URL.revokeObjectURL(url); } catch (_) {}
      if (!ok || !probe.naturalWidth || !probe.naturalHeight ||
          !screenPanelOpen || rtcVideoSeen) {
        resolve(ok ? "cancelled" : false);
        return;
      }
      try {
        const w = probe.naturalWidth || probe.width;
        const h = probe.naturalHeight || probe.height;
        if (!screenBackCanvas) screenBackCanvas = document.createElement("canvas");
        if (screenBackCanvas.width !== w || screenBackCanvas.height !== h) {
          screenBackCanvas.width = w;
          screenBackCanvas.height = h;
        }
        const bctx = screenBackCanvas.getContext("2d", { alpha: false });
        if (!bctx) { resolve(false); return; }
        bctx.drawImage(probe, 0, 0, w, h);
        const target = $("screenCanvas");
        if (!target) { resolve(false); return; }
        if (target.width !== w || target.height !== h) {
          target.width = w;
          target.height = h;
        }
        if (!screenCanvasCtx) screenCanvasCtx = target.getContext("2d", { alpha: false });
        if (!screenCanvasCtx) { resolve(false); return; }
        // Doppelpuffer: sichtbares Canvas wird nur mit einem fertigen Bild
        // in einem einzigen Schritt ausgetauscht (kein Zwischen-Schwarz).
        screenCanvasCtx.drawImage(screenBackCanvas, 0, 0);
        screenFrameSeen = true;
        setScreenMsg("");
        showScreenImg();
        resolve(true);
      } catch (_) {
        resolve(false);
      }
    };
    const timer = setTimeout(() => finish(false), 1800);
    probe.onload = () => finish(true);
    probe.onerror = () => finish(false);
    probe.src = url;
    if (probe.decode) {
      probe.decode().then(() => finish(true)).catch(() => {});
    }
  });
}
function ensureScreenPipeline() {
  if (!screenPipeline && window.JarvisScreenReceiver) {
    screenPipeline = new window.JarvisScreenReceiver.LatestFramePipeline({
      decodeDraw: decodeScreenFrame,
      onStats: (s) => { window.__jarvisScreenStats = s; },
    });
  }
  return screenPipeline;
}
function showScreenBlob(blob) {
  if (!blob || rtcVideoSeen) return;
  const pipe = ensureScreenPipeline();
  if (!pipe) return;
  pipe.push({ seq: -1, ts: 0, blob: blob, bytes: blob.size || 0 });
}
function handleScreenFrame(data) {
  if (!window.JarvisScreenReceiver) return;
  const pkt = window.JarvisScreenReceiver.parseScreenPacket(data);
  if (!pkt || !pkt.valid) {
    screenPacketErrors++;
    window.__jarvisScreenPacketErrors = screenPacketErrors;
    return;
  }
  if (rtcVideoSeen || !screenPanelOpen) return;
  const pipe = ensureScreenPipeline();
  if (!pipe) return;
  const blob = new Blob([pkt.jpeg], { type: "image/jpeg" });
  pipe.push({ seq: pkt.seq, ts: pkt.ts, blob: blob, bytes: pkt.jpeg.byteLength });
}
function screenEl() {
  const v = $("screenVideo");
  if (v && !v.classList.contains("hidden") && v.videoWidth) return v;
  const c = $("screenCanvas");
  if (c && !c.classList.contains("hidden")) return c;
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
    if (!screenPanelOpen) { try { ws.close(); } catch (_) {} return; }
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
      if (screenPipeline) screenPipeline.reset();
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
          // Server kann WebRTC hier nicht (z.B. KDE Wayland): sofort MJPEG.
          rtcFallback();
        }
      } catch (_) { /* egal */ }
    };
    ws.onclose = () => {
      if (rtcWs !== ws) return;
      if (screenPanelOpen && !rtcVideoSeen) rtcFallback();
    };
    const offer = await pc.createOffer();
    await pc.setLocalDescription(offer);
    await waitIceComplete(pc, 4000);
    if (rtcWs !== ws || rtcPc !== pc) return;
    ws.send(JSON.stringify({
      type: "offer",
      sdp: pc.localDescription.sdp,
      fps: streamCfg.fps,
      maxWidth: streamCfg.width,
      quality: streamCfg.quality,
    }));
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
  showScreenImg();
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
      encodeURIComponent(streamCfg.width) + "&fps=" + encodeURIComponent(streamCfg.fps) +
      "&q=" + encodeURIComponent(streamCfg.quality));
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      screenWs = ws;
      if (screenTimer) { clearInterval(screenTimer); screenTimer = null; }
    };
    ws.onmessage = (ev) => {
      if (rtcVideoSeen) return; // RTC laeuft -> kein Wechsel mehr auf JPEG
      handleScreenFrame(ev.data);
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
/* ---------- PC-Ton beim Bildschirm-Stream ---------- */
let screenAudioWs = null;
let screenAudioCtx = null;
let screenAudioGain = null;
let screenAudioRate = 48000;
let screenAudioNext = 0;
let screenAudioMuted = false;
let screenAudioClosed = true;
let screenAudioRetry = null;

function screenAudioUpdateButton() {
  const b = $("screenAudioBtn");
  if (!b) return;
  b.classList.toggle("audio-off", screenAudioMuted);
  b.setAttribute("aria-pressed", screenAudioMuted ? "false" : "true");
  b.title = screenAudioMuted
    ? "PC-Ton ist stumm (tippen zum Einschalten)"
    : "PC-Ton an (tippen zum Stummschalten)";
}
function ensureScreenAudioCtx() {
  if (!screenAudioCtx) {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) throw new Error("AudioContext nicht verfuegbar");
    screenAudioCtx = new Ctx();
    screenAudioGain = screenAudioCtx.createGain();
    screenAudioGain.gain.value = screenAudioMuted ? 0 : 1;
    screenAudioGain.connect(screenAudioCtx.destination);
  }
  if (screenAudioCtx.state === "suspended" && !screenAudioMuted) {
    const pr = screenAudioCtx.resume();
    if (pr && pr.catch) pr.catch(() => {});
  }
  return screenAudioCtx;
}
function stopScreenAudio() {
  screenAudioClosed = true;
  if (screenAudioRetry) { clearTimeout(screenAudioRetry); screenAudioRetry = null; }
  if (screenAudioWs) {
    const ws = screenAudioWs;
    screenAudioWs = null;
    ws.onopen = ws.onmessage = ws.onerror = ws.onclose = null;
    try { ws.close(); } catch (_) {}
  }
  if (screenAudioCtx) {
    try {
      const pr = screenAudioCtx.close();
      if (pr && pr.catch) pr.catch(() => {});
    } catch (_) {}
    screenAudioCtx = null;
    screenAudioGain = null;
  }
  screenAudioNext = 0;
}
function startScreenAudio() {
  if (screenAudioWs && (screenAudioWs.readyState === 0 || screenAudioWs.readyState === 1)) return;
  screenAudioClosed = false;
  screenAudioUpdateButton();
  try {
    ensureScreenAudioCtx();
  } catch (e) {
    addBubble("tool", "Bildschirm-Ton: " + e.message);
    return;
  }
  openScreenAudioWs();
}
function scheduleScreenAudioRetry() {
  if (screenAudioClosed || !screenPanelOpen || screenAudioRetry) return;
  screenAudioRetry = setTimeout(() => { screenAudioRetry = null; openScreenAudioWs(); }, 1500);
}
function openScreenAudioWs() {
  if (screenAudioClosed || !screenPanelOpen) return;
  if (screenAudioWs && screenAudioWs.readyState <= 1) return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  let ws;
  try { ws = new WebSocket(proto + "//" + location.host + "/ws/audio"); } catch (_) { scheduleScreenAudioRetry(); return; }
  ws.binaryType = "arraybuffer";
  screenAudioWs = ws;
  ws.onopen = () => {
    if (screenAudioWs !== ws) return;
    screenAudioNext = 0;
    if (screenAudioCtx && screenAudioCtx.state === "suspended" && !screenAudioMuted) {
      const pr = screenAudioCtx.resume();
      if (pr && pr.catch) pr.catch(() => {});
    }
  };
  ws.onmessage = async (ev) => {
    if (screenAudioWs !== ws) return;
    if (typeof ev.data === "string") {
      let d = null;
      try { d = JSON.parse(ev.data); } catch (_) {}
      if (d && d.type === "audio_start") {
        screenAudioRate = Number(d.rate) || 48000;
        screenAudioNext = 0;
      } else if (d && d.type === "error") {
        addBubble("tool", "Bildschirm-Ton: " + (d.error || "nicht verfuegbar"));
      }
      return;
    }
    if (screenAudioMuted || !screenAudioCtx) return;
    const ab = ev.data;
    if (!ab || !ab.byteLength || (ab.byteLength & 1)) return;
    const pcm = new Int16Array(ab);
    const ctx = screenAudioCtx;
    if (ctx.state === "suspended") {
      const pr = ctx.resume();
      if (pr && pr.catch) pr.catch(() => {});
    }
    const samples = pcm.length;
    if (!samples) return;
    const buf = ctx.createBuffer(1, samples, screenAudioRate);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < samples; i++) ch[i] = pcm[i] / 32768;
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(screenAudioGain || ctx.destination);
    const now = ctx.currentTime;
    let start = screenAudioNext;
    // Bei Aussetzern nicht in die Vergangenheit planen; kleiner Puffer
    // gegen Jitter im WLAN, aber nicht zu gross (sonst Verzoegerung).
    if (!start || start < now + 0.005 || start > now + 0.6) start = now + 0.05;
    try { src.start(start); } catch (_) { return; }
    screenAudioNext = start + buf.duration;
  };
  ws.onerror = () => { try { ws.close(); } catch (_) {} };
  ws.onclose = () => {
    if (screenAudioWs !== ws) return;
    screenAudioWs = null;
    if (!screenAudioClosed && screenPanelOpen) scheduleScreenAudioRetry();
  };
}
function toggleScreenAudioMute() {
  screenAudioMuted = !screenAudioMuted;
  if (!screenAudioMuted) {
    try { ensureScreenAudioCtx(); } catch (_) {}
    screenAudioNext = 0;
  }
  if (screenAudioGain) screenAudioGain.gain.value = screenAudioMuted ? 0 : 1;
  screenAudioUpdateButton();
}
$("screenAudioBtn").addEventListener("click", (ev) => {
  ev.stopPropagation();
  toggleScreenAudioMute();
});
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && screenPanelOpen && !screenAudioClosed && !screenAudioWs) {
    openScreenAudioWs();
  }
});

function openScreenWs() {
  if (!screenPanelOpen) return;
  if (screenWs && screenWs.readyState <= 1) return;
  if (rtcPc || rtcWs) return;
  if (!window.RTCPeerConnection) { startMjpegScreen(); return; }
  openRtcScreen();
}
function stopScreen() {
  screenPanelOpen = false;
  disableRemote();
  stopScreenAudio();
  stopRtc();
  if (screenWs) { try { screenWs.close(); } catch (_) {} screenWs = null; }
  if (screenTimer) { clearInterval(screenTimer); screenTimer = null; }
  if (screenPipeline) screenPipeline.reset();
  $("screenImg").removeAttribute("src");
  // Letztes Bild im Canvas NICHT leeren: beim schnellen Neu-Oeffnen bleibt es
  // sichtbar, bis der erste neue Frame da ist (kein schwarzes Flackern).
  setScreenMsg("");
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
    startScreenAudio();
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
      encodeURIComponent(streamCfg.width) + "&q=" + encodeURIComponent(streamCfg.quality));
    const ct = r.headers.get("content-type") || "";
    if (ct.startsWith("image/")) {
      const blob = await r.blob();
      showScreenBlob(blob);
    } else {
      const j = await r.json().catch(() => ({}));
      $("screenImg").alt = j.error || "Bildschirm nicht verfuegbar";
      setScreenMsg(j.error || "Bildschirm nicht verfuegbar");
    }
  } catch (e) {
    $("screenImg").alt = "Fehler: " + e.message;
    setScreenMsg("Fehler: " + e.message);
  }
}

/* ---------- Live-Steuerung (Handy -> PC) ---------- */
let remoteOn = false;
let remoteMeta = null;
let remoteMode = "mouse"; // "mouse" | "scroll"
function remoteBox() {
  const el = screenEl();
  if (!el || !remoteMeta || !remoteMeta.width || !remoteMeta.height) return null;
  const r = el.getBoundingClientRect();
  if (!r.width || !r.height) return null;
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
  if (!b || !b.dw || !b.dh) return null;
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
  ws.onmessage = (ev) => {
    try {
      const d = JSON.parse(ev.data);
      if (d && d.ok === false && d.error) {
        const now = Date.now();
        if (now - (window._lastRemoteErrAt || 0) > 2500) {
          window._lastRemoteErrAt = now;
          addBubble("tool", "Steuerung: " + d.error);
        }
      }
    } catch (_) {}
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
  addBubble("tool", "Live-Steuerung aktiv: Tippen setzt den Cursor dorthin, Ziehen bewegt die Maus, kurzes Tippen klickt.");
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
    const pos = toScreen(t.clientX, t.clientY);
    if (!pos) { ev.preventDefault(); return; }
    window._remStart = { x: t.clientX, y: t.clientY, moved: false, acc: 0, t: 0, pos: pos };
    window._lastTouchPoint = { x: t.clientX, y: t.clientY };
    // Direkte 1:1-Steuerung: Der Cursor springt sofort an den Tipp-Punkt
    // und folgt danach exakt dem Finger (absolute Koordinaten).
    if (remoteMode === "mouse") remote("move", pos);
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
    if (Math.abs(dx) + Math.abs(dy) > 10) s.moved = true;
    if (remoteMode === "scroll") {
      s.acc += dy;
    } else if (now - s.t > 30) {
      s.t = now;
      const pos = toScreen(t.clientX, t.clientY);
      if (!pos) { ev.preventDefault(); return; }
      s.pos = pos;
      remote("move", pos);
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
    // Tippen ohne Ziehen = Linksklick genau an dieser Stelle.
    if (!s.moved) {
      const pos = s.pos || toScreen(s.x, s.y);
      if (!pos) return;
      remote("click", { button: "left", clicks: 1, x: pos.x, y: pos.y });
    }
  });
  el.addEventListener("mousedown", (ev) => {
    if (!remoteOn || ev.button !== 0) return;
    const pos = toScreen(ev.clientX, ev.clientY);
    if (!pos) return;
    window._remStart = { x: ev.clientX, y: ev.clientY, moved: false, acc: 0, t: 0, pos: pos };
    if (remoteMode === "mouse") remote("move", pos);
  });
}
["screenCanvas", "screenImg", "screenVideo"].forEach((id) => bindRemoteTarget($(id)));
window.addEventListener("mousemove", (ev) => {
  const s = window._remStart;
  if (!remoteOn || !s || remoteMode === "scroll") return;
  if (Math.abs(ev.clientX - s.x) + Math.abs(ev.clientY - s.y) > 8) s.moved = true;
  const now = Date.now();
  if (s.moved && now - s.t > 30) {
    s.t = now;
    const pos = toScreen(ev.clientX, ev.clientY);
    if (!pos) return;
    s.pos = pos;
    remote("move", pos);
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
  if (!s.moved) {
    const pos = s.pos || toScreen(s.x, s.y);
    if (!pos) return;
    remote("click", { button: "left", clicks: 1, x: pos.x, y: pos.y });
  }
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
let camStopping = false;
const CAM_MAX_INFLIGHT = 1;
function camFrameIntervalMs() {
  const fps = Number(streamSettings.phone_cam_fps) || 10;
  return Math.max(33, Math.round(1000 / fps));
}
function restartCamLoop() {
  if (camTimer) { clearInterval(camTimer); camTimer = null; }
  if (!camStream) return;
  camTimer = setInterval(uploadCamFrame, camFrameIntervalMs());
}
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
  camStopping = true;
  if (camTimer) { clearInterval(camTimer); camTimer = null; }
  // Erst "stop" an den Server (WS-Nachricht + POST als Absicherung), damit
  // das Bild am PC sofort verschwindet und nicht erst nach 5-8 s.
  if (camWs && camWs.readyState === 1) {
    try { camWs.send(JSON.stringify({ type: "stop" })); } catch (_) {}
  }
  if (camWs) { try { camWs.close(); } catch (_) {} camWs = null; }
  if (camStream) { camStream.getTracks().forEach((t) => t.stop()); camStream = null; }
  if (camVideo) camVideo.srcObject = null;
  $("camBtn").classList.remove("recording");
  $("camPanel").classList.add("hidden");
  fetch("/api/camera/stop", { method: "POST", keepalive: true }).catch(() => {});
}
$("camClose").addEventListener("click", stopCam);
$("camBtn").addEventListener("click", async () => {
  if (camStream) { stopCam(); return; }
  try {
    const camIdealW = Math.max(1280, Number(streamSettings.phone_cam_width) || 640);
    camStream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: "environment", width: { ideal: camIdealW }, height: { ideal: Math.round(camIdealW * 9 / 16) } }, audio: false,
    });
  } catch (e) {
    if (e && (e.name === "NotAllowedError" || e.name === "SecurityError")) {
      if (window.JarvisAndroid) openPermPanel();
      addBubble("tool", "Kamera-Berechtigung fehlt. Bitte im Panel „Berechtigungen“ auf Erlauben tippen.");
    } else {
      addBubble("tool", "Kamera nicht verfuegbar: " + (e.message || e.name || e));
    }
    return;
  }
  camVideo.srcObject = camStream;
  await camVideo.play();
  camStopping = false;
  try { await fetch("/api/camera/start", { method: "POST" }); } catch (_) {}
  $("camPanel").classList.remove("hidden");
  $("camBtn").classList.add("recording");
  openCamWs();
  restartCamLoop();
});
async function uploadCamFrame() {
  if (camStopping || camInflight >= CAM_MAX_INFLIGHT) return;
  camInflight++;
  try {
    if (!camVideo.videoWidth) return;
    const w = Number(streamSettings.phone_cam_width) || 640;
    const h = Math.max(1, Math.round(camVideo.videoHeight * (w / camVideo.videoWidth)));
    camCanvas.width = w; camCanvas.height = h;
    camCanvas.getContext("2d").drawImage(camVideo, 0, 0, w, h);
    const cq = Math.max(0.1, Math.min(0.95, (Number(streamSettings.phone_cam_quality) || 60) / 100));
    const blob = await new Promise((res) => camCanvas.toBlob(res, "image/jpeg", cq));
    if (!blob || camStopping) return;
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

/* ---------- Berechtigungszentrum (Standort, Kamera, Mikrofon, Benachrichtigungen) ---------- */
const PERM_KINDS = ["location", "camera", "microphone", "notifications"];
const PERM_LABELS = {
  location: "Standort", camera: "Kamera", microphone: "Mikrofon",
  notifications: "Benachrichtigungen",
};
let permPollTimer = null;
function androidBridge() { return window.JarvisAndroid || null; }
function readAndroidPermissions() {
  const b = androidBridge();
  if (!b || typeof b.getPermissionStatus !== "function") return null;
  try { return JSON.parse(b.getPermissionStatus()); } catch (_) { return null; }
}
function setPermBadge(kind, state) {
  const badge = $("permBadge-" + kind);
  if (!badge) return;
  badge.className = "perm-badge";
  if (state === "granted") { badge.textContent = "Erteilt"; badge.classList.add("ok"); }
  else if (state === "missing" || state === "denied") { badge.textContent = "Fehlt"; badge.classList.add("missing"); }
  else if (state === "prompt") { badge.textContent = "Nicht erlaubt"; badge.classList.add("prompt"); }
  else { badge.textContent = "\u2013"; }
}
async function refreshPermPanel() {
  const native = readAndroidPermissions();
  const note = $("permNote");
  const hint = $("permHint");
  const settingsBtn = $("permOpenSettings");
  if (native) {
    setPermBadge("location", native.location ? "granted" : "missing");
    setPermBadge("camera", native.camera ? "granted" : "missing");
    setPermBadge("microphone", native.microphone ? "granted" : "missing");
    setPermBadge("notifications",
      native.notifications === true ? "granted" : native.notifications === false ? "missing" : "prompt");
    if (settingsBtn) settingsBtn.classList.remove("hidden");
    if (hint) hint.textContent = "Tippe auf \u201eErlauben\u201c \u2013 Android zeigt dann den System-Dialog. Wirst du nicht mehr gefragt, \u00f6ffne die Android-Einstellungen.";
    if (note) {
      const missing = PERM_KINDS.filter((k) => native[k] === false).map((k) => PERM_LABELS[k]);
      note.textContent = missing.length
        ? ("Fehlt noch: " + missing.join(", ") + ".")
        : "Alle Berechtigungen sind erteilt.";
      note.classList.toggle("warn", missing.length > 0);
    }
    document.querySelectorAll(".perm-ask").forEach((btn) => {
      const kind = btn.dataset.permRequest;
      const ok = kind === "notifications" ? native.notifications === true : Boolean(native[kind]);
      btn.textContent = ok ? "Erlaubt" : "Erlauben";
      btn.disabled = ok;
    });
    return;
  }
  if (settingsBtn) settingsBtn.classList.add("hidden");
  if (hint) hint.textContent = "Im Browser erscheint beim Tippen auf \u201eErlauben\u201c die Freigabe-Anfrage. Alternativ in den Browser-/Seiteneinstellungen erlauben.";
  const names = { location: "geolocation", camera: "camera", microphone: "microphone" };
  for (const kind of PERM_KINDS) {
    let state = "prompt";
    try {
      if (navigator.permissions && navigator.permissions.query) {
        const st = await navigator.permissions.query({ name: names[kind] });
        state = st.state === "granted" ? "granted" : st.state === "denied" ? "denied" : "prompt";
      }
    } catch (_) { state = "prompt"; }
    setPermBadge(kind, state);
    const btn = document.querySelector('.perm-ask[data-perm-request="' + kind + '"]');
    if (btn) {
      btn.textContent = state === "granted" ? "Erlaubt" : "Erlauben";
      btn.disabled = state === "granted";
    }
  }
  if (note) { note.textContent = ""; note.classList.remove("warn"); }
}
function startPermPoll(ms) {
  if (permPollTimer) clearInterval(permPollTimer);
  const until = Date.now() + (ms || 6000);
  permPollTimer = setInterval(() => {
    refreshPermPanel();
    if (Date.now() > until) { clearInterval(permPollTimer); permPollTimer = null; }
  }, 350);
}
function pollAndroidPermission(kind, timeoutMs, done) {
  const until = Date.now() + (timeoutMs || 6000);
  const timer = setInterval(() => {
    const st = readAndroidPermissions();
    if (st && st[kind]) { clearInterval(timer); done(true); return; }
    if (Date.now() > until) { clearInterval(timer); done(false); }
  }, 300);
}
function openPermPanel() {
  const panel = $("permPanel");
  if (!panel) return;
  panel.classList.remove("hidden");
  refreshPermPanel();
  startPermPoll(5000);
}
function closePermPanel() {
  const panel = $("permPanel");
  if (panel) panel.classList.add("hidden");
  if (permPollTimer) { clearInterval(permPollTimer); permPollTimer = null; }
}
async function requestBrowserPermission(kind) {
  if (kind === "location") {
    if (navigator.geolocation) {
      navigator.geolocation.getCurrentPosition(
        () => refreshPermPanel(), () => refreshPermPanel(),
        { timeout: 12000, maximumAge: 60000 }
      );
    }
    return;
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
  try {
    const stream = await navigator.mediaDevices.getUserMedia(
      kind === "camera" ? { video: true } : { audio: true }
    );
    stream.getTracks().forEach((t) => { try { t.stop(); } catch (_) {} });
  } catch (_) {}
  refreshPermPanel();
}
function requestPermissionKind(kind) {
  const b = androidBridge();
  if (b) {
    try {
      if (kind === "location" && b.requestLocationPermission) b.requestLocationPermission();
      else if ((kind === "camera" || kind === "microphone") && b.requestMediaPermissions) b.requestMediaPermissions();
      else if (b.requestAllPermissions) b.requestAllPermissions();
      else if (kind === "notifications" && b.requestAllPermissions) b.requestAllPermissions();
    } catch (_) {}
    startPermPoll(7000);
    return;
  }
  requestBrowserPermission(kind);
}
if ($("permBtn")) $("permBtn").addEventListener("click", (ev) => { ev.stopPropagation(); openPermPanel(); });
if ($("permClose")) $("permClose").addEventListener("click", closePermPanel);
if ($("permPanel")) $("permPanel").addEventListener("click", (ev) => { if (ev.target === $("permPanel")) closePermPanel(); });
document.querySelectorAll(".perm-ask").forEach((btn) => {
  btn.addEventListener("click", () => requestPermissionKind(btn.dataset.permRequest));
});
if ($("permAllowAll")) $("permAllowAll").addEventListener("click", () => {
  const b = androidBridge();
  if (b) {
    try {
      if (b.requestAllPermissions) b.requestAllPermissions();
      else requestPermissionKind("location");
    } catch (_) {}
    startPermPoll(8000);
  } else {
    requestBrowserPermission("location");
    requestBrowserPermission("camera");
    requestBrowserPermission("microphone");
  }
});
if ($("permOpenSettings")) $("permOpenSettings").addEventListener("click", () => {
  const b = androidBridge();
  try { if (b && b.openAppSettings) b.openAppSettings(); } catch (_) {}
});
// Die Android-App meldet Berechtigungsaenderungen (auch nach Rueckkehr aus
// den Einstellungen) per JS-Event - das Panel aktualisiert sich dann sofort.
window.__jarvisPermissionsChanged = function () { refreshPermPanel(); };
window.addEventListener("jarvis:permissions", () => refreshPermPanel());

/* ---------- Einstellungen am Handy (Rechte und Rueckfragen) ---------- */
async function loadMobileSettings() {
  const note = $("settingsNote");
  if (note) { note.textContent = "Lade ..."; note.classList.remove("warn"); }
  try {
    const d = await api("/api/desktop/settings");
    const s = d.settings || {};
    $("setRequireConfirm").checked = Boolean(s.require_confirmation);
    const tier = (key) => {
      const n = Number(s[key]);
      return String(n >= 1 && n <= 3 ? n : 3);
    };
    if ($("setPermissionTier")) $("setPermissionTier").value = tier("permission_max_tier");
    $("setWebTier").value = tier("remote_web_max_tier");
    $("setTelegramTier").value = tier("remote_telegram_max_tier");
    $("setSatelliteTier").value = tier("remote_satellite_max_tier");
    if (note) note.textContent = "";
  } catch (e) {
    if (note) {
      note.textContent = "Einstellungen konnten nicht geladen werden: " + (e.message || e);
      note.classList.add("warn");
    }
  }
}
function openSettingsPanel() {
  const panel = $("settingsPanel");
  if (!panel) return;
  panel.classList.remove("hidden");
  loadMobileSettings();
  loadStreamSettingsFromServer();
}
function closeSettingsPanel() {
  const panel = $("settingsPanel");
  if (panel) panel.classList.add("hidden");
}
if ($("settingsBtn")) $("settingsBtn").addEventListener("click", (ev) => {
  ev.stopPropagation();
  closeTools();
  openSettingsPanel();
});
if ($("settingsClose")) $("settingsClose").addEventListener("click", closeSettingsPanel);
if ($("settingsPanel")) $("settingsPanel").addEventListener("click", (ev) => {
  if (ev.target === $("settingsPanel")) closeSettingsPanel();
});
if ($("settingsSave")) $("settingsSave").addEventListener("click", async () => {
  const note = $("settingsNote");
  if (note) { note.textContent = "Speichere ..."; note.classList.remove("warn"); }
  try {
    await api("/api/desktop/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings: {
        require_confirmation: Boolean($("setRequireConfirm").checked),
        permission_max_tier: Number($("setPermissionTier").value),
        remote_web_max_tier: Number($("setWebTier").value),
        remote_telegram_max_tier: Number($("setTelegramTier").value),
        remote_satellite_max_tier: Number($("setSatelliteTier").value),
      } }),
    });
    if (note) note.textContent = "Gespeichert. Die Rechte gelten sofort.";
    addBubble("sys", "Einstellungen gespeichert.");
  } catch (e) {
    if (note) {
      note.textContent = "Speichern fehlgeschlagen: " + (e.message || e);
      note.classList.add("warn");
    }
  }
});

/* ---------- Handy-Standort an Jarvis senden (WebView-Geolocation) ---------- */
let phoneLocBusy = false;
function geoErrorText(err) {
  const code = err && err.code;
  if (code === 1) return "Standort-Berechtigung fehlt. Öffne das Schild-Symbol (Berechtigungen) und erlaube Standort.";
  if (code === 2) return "Standort nicht verf\u00fcgbar. Bitte Ortung/GPS am Handy einschalten.";
  if (code === 3) return "Standort-Abfrage hat zu lange gedauert. Bitte noch einmal versuchen.";
  return "Standort konnte nicht ermittelt werden.";
}
function sendPhoneLocation(interactive) {
  if (!navigator.geolocation) {
    if (interactive) addBubble("tool", "Standort nicht verf\u00fcgbar: Die App unterst\u00fctzt keine Ortung.");
    return;
  }
  if (phoneLocBusy) return;
  if (interactive) {
    const b = androidBridge();
    if (b && typeof b.hasLocationPermission === "function") {
      let allowed = false;
      try { allowed = Boolean(b.hasLocationPermission()); } catch (_) {}
      if (!allowed) {
        let asked = false;
        try {
          if (b.requestLocationPermission) { b.requestLocationPermission(); asked = true; }
          else if (b.requestAllPermissions) { b.requestAllPermissions(); asked = true; }
        } catch (_) {}
        pollAndroidPermission("location", 8000, (ok) => {
          if (ok) sendPhoneLocation(true);
          else {
            openPermPanel();
            addBubble("tool", asked
              ? "Standort-Berechtigung fehlt. Tippe im Panel \u201eBerechtigungen\u201c auf Erlauben oder \u00f6ffne die Android-Einstellungen."
              : "Standort-Berechtigung fehlt. Bitte im Panel \u201eBerechtigungen\u201c erlauben.");
          }
        });
        if (asked) addBubble("tool", "Standort-Berechtigung wird angefragt \u2013 bitte im Android-Dialog \u201eW\u00e4hrend der Nutzung der App erlauben\u201c tippen.");
        return;
      }
    }
  }
  phoneLocBusy = true;
  navigator.geolocation.getCurrentPosition(async (pos) => {
    try {
      const body = {
        lat: pos.coords.latitude,
        lon: pos.coords.longitude,
        acc: Math.round(pos.coords.accuracy || 0),
        ts: Date.now(),
      };
      const resp = await fetch("/api/phone/location", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data.ok) throw new Error(data.error || "Speichern fehlgeschlagen.");
      if (interactive) {
        addBubble("tool", "Standort an Jarvis gesendet (ca. " + body.acc + " m genau).");
      }
    } catch (e) {
      if (interactive) addBubble("tool", "Standort: " + (e.message || "Senden fehlgeschlagen."));
    } finally {
      phoneLocBusy = false;
    }
  }, (err) => {
    phoneLocBusy = false;
    if (!interactive) return;
    if (err && err.code === 1) {
      openPermPanel();
      if (window.JarvisAndroid) {
        addBubble("tool", "Standort-Berechtigung fehlt. Bitte im Panel \u201eBerechtigungen\u201c auf Erlauben tippen (oder Android-Einstellungen \u00f6ffnen).");
      } else {
        addBubble("tool", geoErrorText(err));
      }
      return;
    }
    addBubble("tool", "Standort: " + geoErrorText(err));
  }, { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 });
}
async function autoSendPhoneLocation() {
  if (!navigator.geolocation) return;
  if (window.JarvisAndroid && window.JarvisAndroid.hasLocationPermission) {
    try {
      if (window.JarvisAndroid.hasLocationPermission()) sendPhoneLocation(false);
      return;
    } catch (_) {}
  }
  if (!navigator.permissions) return;
  try {
    const perm = await navigator.permissions.query({ name: "geolocation" });
    if (perm && perm.state === "granted") sendPhoneLocation(false);
  } catch (_) { /* ohne permissions-API nur per Knopf */ }
}
if ($("locBtn")) $("locBtn").addEventListener("click", () => sendPhoneLocation(true));
setInterval(() => { if (!document.hidden) autoSendPhoneLocation(); }, 240000);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) autoSendPhoneLocation();
});

/* ---------- Stimme (TTS) aendern ---------- */
let vEdgeVoices = [], vPiperVoices = [], vKokoroVoices = [];
const V_PRESETS = {
  jarvis: [-2, 185, 70, 90], neutral: [0, 185, 40, 90],
  soft: [1, 170, 85, 85], deep: [-4, 165, 80, 90], fast: [0, 205, 35, 100],
};
async function fetchVoices() {
  try {
    const v = await api("/api/tts/voice");
    $("vEngine").value = v.engine || "edge";
    webTts = v.enabled !== false;
    updateTtsButton();
    vEdgeVoices = v.edge_voices || [];
    vPiperVoices = (v.piper_catalog && v.piper_catalog.length)
      ? v.piper_catalog
      : (v.piper_voices || []).map((id) => ({ id: id, label: id, installed: true }));
    vKokoroVoices = v.kokoro_voices || [];
    const e = $("vEdge");
    e.innerHTML = "";
    vEdgeVoices.forEach((vv) => {
      const o = document.createElement("option");
      o.value = vv.id; o.textContent = vv.label || vv.id;
      if (vv.id === v.edge_voice) o.selected = true;
      e.appendChild(o);
    });
    const p = $("vPiper");
    p.innerHTML = "";
    vPiperVoices.forEach((vv) => {
      const o = document.createElement("option");
      o.value = vv.id;
      o.textContent = (vv.label || vv.id) + (vv.installed === false ? " (wird bei Bedarf geladen)" : "");
      if (vv.id === v.piper_voice) o.selected = true;
      p.appendChild(o);
    });
    const kSel = $("vKokoro");
    kSel.innerHTML = "";
    vKokoroVoices.forEach((vv) => {
      const o = document.createElement("option");
      o.value = vv.id;
      o.textContent = (vv.label || vv.id) + (v.kokoro_available === false ? " (nicht installiert)" : "");
      if (vv.id === v.kokoro_voice) o.selected = true;
      kSel.appendChild(o);
    });
    $("vPitch").value = Number(v.pitch || 0);
    $("vRate").value = Number(v.rate || 185);
    $("vWarmth").value = Number(v.warmth || 0);
    $("vVolume").value = Math.round(Number(v.volume != null ? v.volume : 0.9) * 100);
    updateVSliders();
    updateVMode();
    syncVPreset();
    if (v.kokoro_available === false && (v.engine || "") === "kokoro") {
      $("vInfo").textContent =
        "Kokoro ist auf diesem Rechner nicht installiert – nimm Edge TTS oder Piper.";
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
  const showEdge = eng === "edge";
  const showPiper = eng === "piper" || eng === "sapi";
  const showKokoro = eng === "kokoro";
  $("vEdgeLabel").style.display = showEdge ? "" : "none";
  $("vEdge").style.display = showEdge ? "" : "none";
  $("vPiperLabel").style.display = showPiper ? "" : "none";
  $("vPiper").style.display = showPiper ? "" : "none";
  $("vKokoroLabel").style.display = showKokoro ? "" : "none";
  $("vKokoro").style.display = showKokoro ? "" : "none";
  if (eng === "sapi" && !$("vPiper").selectedOptions.length) {
    $("vPiper").innerHTML = "";
    const o = document.createElement("option");
    o.value = ""; o.textContent = "(Windows-Standard)";
    $("vPiper").appendChild(o);
  }
}
function syncVPreset() {
  const pitch = Number($("vPitch").value), rate = Number($("vRate").value);
  const warmth = Number($("vWarmth").value), volume = Math.round(Number($("vVolume").value));
  let match = "custom";
  Object.entries(V_PRESETS).forEach(([name, p]) => {
    if (p[0] === pitch && p[1] === rate && p[2] === warmth && p[3] === volume) match = name;
  });
  $("vPreset").value = match;
}
function applyVPreset(name) {
  const p = V_PRESETS[name];
  if (!p) return;
  $("vPitch").value = p[0];
  $("vRate").value = p[1];
  $("vWarmth").value = p[2];
  $("vVolume").value = p[3];
  updateVSliders();
  $("vPreset").value = name;
}
async function saveV() {
  const body = { engine: $("vEngine").value };
  const eSel = $("vEdge").selectedOptions;
  const pSel = $("vPiper").selectedOptions;
  const kSel = $("vKokoro").selectedOptions;
  if (eSel.length) body.edge_voice = eSel[0].value;
  if (pSel.length) body.piper_voice = pSel[0].value;
  if (kSel.length) body.kokoro_voice = kSel[0].value;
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
$("vKokoro").addEventListener("change", saveV);
$("vPreset").addEventListener("change", () => {
  const name = $("vPreset").value;
  if (name === "custom") return;
  applyVPreset(name);
  updateVSliders();
  syncVPreset();
  saveV();
});
let vSaveTimer = null;
function saveVSoon() {
  updateVSliders();
  syncVPreset();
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
    const r = await api("/api/tts/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        engine: $("vEngine").value,
        edge_voice: (($("vEdge").selectedOptions[0]) || {}).value || "",
        piper_voice: (($("vPiper").selectedOptions[0]) || {}).value || "",
        kokoro_voice: (($("vKokoro").selectedOptions[0]) || {}).value || "",
        pitch: Number($("vPitch").value),
        rate: Number($("vRate").value),
        warmth: Number($("vWarmth").value),
        text: "Hallo, so klingt meine neue Stimme.",
      }),
    });
    playJarvisAudio(r.url);
  } catch (e) {
    $("vInfo").textContent = e.message;
  }
});

/* ---------- Stream-Einstellungen (PC-Bildschirm, Handy-Kamera, Handy-Bildschirm) ---------- */
loadStreamCfg();
$("screenCfg").addEventListener("click", () => {
  $("screenSettings").classList.toggle("hidden");
  syncStreamControls();
});
$("screenRes").addEventListener("change", () => {
  saveStreamSettings({ screen_width: Number($("screenRes").value) || 1280 });
});
$("screenFps").addEventListener("change", () => {
  saveStreamSettings({ screen_fps: Number($("screenFps").value) || 15 });
});
if ($("screenQual")) $("screenQual").addEventListener("change", () => {
  saveStreamSettings({ screen_quality: Number($("screenQual").value) || 70 });
});
[
  ["ssScreenRes", "screen_width"], ["ssScreenFps", "screen_fps"], ["ssScreenQual", "screen_quality"],
  ["ssCamFps", "phone_cam_fps"], ["ssCamRes", "phone_cam_width"], ["ssCamQual", "phone_cam_quality"],
  ["ssPhoneFps", "phone_screen_fps"], ["ssPhoneRes", "phone_screen_width"], ["ssPhoneQual", "phone_screen_quality"],
].forEach(([id, key]) => {
  const el = $(id);
  if (!el) return;
  el.addEventListener("change", () => {
    const partial = {};
    partial[key] = Number(el.value);
    saveStreamSettings(partial);
  });
});

/* ---------- Live-Anruf (Jarvis anrufen, /ws/call) ---------- */
let callActive = false;
let callWs = null;
let callStream = null;
let callCtx = null;
let callSource = null;
let callNode = null;
let callMuted = false;
let callSpeakerOn = true;
let callVideoOn = false;
let callVideoFacing = "environment";
let callVideoStream = null;
let callVideoTimer = null;
let callVideoBusy = false;
let callScreenOn = false;
let callScreenPending = false;
let callScreenStream = null;
let callScreenTimer = null;
let callScreenCaptureBusy = false;
let callMinimized = false;
let callStartedAt = 0;
let callTimerInt = null;
let callAudioChunks = [];
let callReceivingAudio = false;
let callPlayQueue = [];
let callAudioSource = null;
let callCaptureParts = [];
let callCaptureSamples = 0;
let callEnded = false;
let callEndTimer = null;

/* ---------- Eingehender Anruf von Jarvis ---------- */
let incomingCall = null;
let incomingPollBusy = false;
let incomingRingTimer = null;
let incomingRingCtx = null;
function stopIncomingRing() {
  if (incomingRingTimer) { clearInterval(incomingRingTimer); incomingRingTimer = null; }
  if (incomingRingCtx) {
    try {
      const closing = incomingRingCtx.close();
      if (closing && closing.catch) closing.catch(() => {});
    } catch (_) {}
    incomingRingCtx = null;
  }
  try { if (navigator.vibrate) navigator.vibrate(0); } catch (_) {}
}
function startIncomingRing(silent) {
  stopIncomingRing();
  if (silent) return;
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) return;
    incomingRingCtx = new Ctx();
    const burst = () => {
      if (!incomingRingCtx) return;
      try {
        if (incomingRingCtx && incomingRingCtx.state === "suspended") {
          const resuming = incomingRingCtx.resume();
          if (resuming && resuming.catch) resuming.catch(() => {});
        }
      } catch (_) {}
      try {
        const t = incomingRingCtx.currentTime;
        [0, 0.42].forEach((off) => {
          const osc = incomingRingCtx.createOscillator();
          const gain = incomingRingCtx.createGain();
          osc.type = "sine";
          osc.frequency.value = 740;
          gain.gain.setValueAtTime(0.0001, t + off);
          gain.gain.exponentialRampToValueAtTime(0.22, t + off + 0.04);
          gain.gain.exponentialRampToValueAtTime(0.0001, t + off + 0.34);
          osc.connect(gain);
          gain.connect(incomingRingCtx.destination);
          osc.start(t + off);
          osc.stop(t + off + 0.38);
        });
      } catch (_) {}
      try { if (navigator.vibrate) navigator.vibrate([260, 140, 260]); } catch (_) {}
    };
    burst();
    incomingRingTimer = setInterval(burst, 1800);
  } catch (_) {}
}
function hideIncomingCall() {
  incomingCall = null;
  stopIncomingRing();
  const box = $("incomingCall");
  if (box) box.classList.add("hidden");
}
function showIncomingCall(call) {
  if (!call || callActive) return;
  if (incomingCall && incomingCall.id === call.id) return;
  incomingCall = call;
  if ($("incomingReason")) {
    $("incomingReason").textContent = call.reason || "Jarvis möchte mit dir sprechen.";
  }
  if ($("incomingHint")) {
    $("incomingHint").textContent = call.silent
      ? "Lautlos – tippe auf Annehmen."
      : "Klingelt – Annehmen oder Ablehnen.";
  }
  const box = $("incomingCall");
  if (box) box.classList.remove("hidden");
  startIncomingRing(Boolean(call.silent));
}
async function pollIncomingCall() {
  if (incomingPollBusy || callActive || document.hidden) return;
  incomingPollBusy = true;
  try {
    const resp = await fetch("/api/call/incoming", { cache: "no-store" });
    if (!resp.ok) return;
    const data = await resp.json();
    if (data && data.ok && data.call) showIncomingCall(data.call);
    else if (incomingCall) hideIncomingCall();
  } catch (_) { /* naechster Poll */ } finally { incomingPollBusy = false; }
}
async function acceptIncomingCall() {
  if (!incomingCall) return;
  const id = incomingCall.id;
  hideIncomingCall();
  await startCall({ incoming: id });
}
async function declineIncomingCall() {
  const id = incomingCall ? incomingCall.id : "";
  hideIncomingCall();
  try {
    await api("/api/call/incoming/dismiss", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: id }),
    });
  } catch (_) {}
}
if ($("incomingAccept")) $("incomingAccept").addEventListener("click", acceptIncomingCall);
if ($("incomingDecline")) $("incomingDecline").addEventListener("click", declineIncomingCall);
setInterval(pollIncomingCall, 1800);
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) pollIncomingCall();
});

function callSetState(state, label) {
  const el = $("callState");
  if (el) el.textContent = label || "";
  const dot = $("callMiniDot");
  if (dot) dot.className = "wa-mini-dot" + (state ? " " + state : "");
}
function callFormatDuration(totalSec) {
  const s = Math.max(0, Math.floor(totalSec));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  const mm = String(m).padStart(2, "0"), ss = String(sec).padStart(2, "0");
  return h > 0 ? (String(h).padStart(2, "0") + ":" + mm + ":" + ss) : (mm + ":" + ss);
}
function callUpdateTimer() {
  const elapsed = callStartedAt ? (Date.now() - callStartedAt) / 1000 : 0;
  const txt = callFormatDuration(elapsed);
  if ($("callTimer")) $("callTimer").textContent = txt;
  if ($("callMiniText")) $("callMiniText").textContent = "Jarvis · " + txt;
}
function callStartTimer() {
  if (callTimerInt) clearInterval(callTimerInt);
  callUpdateTimer();
  callTimerInt = setInterval(callUpdateTimer, 1000);
}
function callStopTimer() {
  if (callTimerInt) { clearInterval(callTimerInt); callTimerInt = null; }
}
function callPermissionMessage(e, label) {
  const name = e && e.name;
  if (name === "NotAllowedError" || name === "SecurityError") {
    if (window.JarvisAndroid) openPermPanel();
    return label + "-Berechtigung fehlt. Bitte im Panel „Berechtigungen“ auf Erlauben tippen.";
  }
  if (name === "NotFoundError") return "Kein " + label + " am Handy gefunden.";
  if (name === "NotReadableError") return label + " wird gerade von einer anderen App benutzt.";
  return label + " konnte nicht gestartet werden.";
}
function callUpdateControls() {
  const mute = $("callMute");
  if (mute) {
    mute.classList.toggle("on", !callMuted);
    mute.classList.toggle("muted", callMuted);
    mute.setAttribute("aria-label", callMuted ? "Mikrofon einschalten" : "Mikrofon stumm");
  }
  if ($("callMuteLabel")) $("callMuteLabel").textContent = callMuted ? "Ton an" : "Stumm";
  const sp = $("callSpeakerBtn");
  if (sp) {
    sp.classList.toggle("on", callSpeakerOn);
    sp.setAttribute("aria-label", callSpeakerOn ? "Lautsprecher aus" : "Lautsprecher an");
  }
  const cam = $("callCamBtn");
  if (cam) {
    cam.classList.toggle("on", callVideoOn);
    cam.setAttribute("aria-label", callVideoOn ? "Kamera aus" : "Kamera an");
  }
  if ($("callFlipBtn")) {
    $("callFlipBtn").classList.toggle("hidden", !callVideoOn);
    const flipWrap = $("callFlipBtn").closest(".wa-ctrl");
    if (flipWrap) flipWrap.classList.toggle("hidden", !callVideoOn);
  }
  if ($("callFlipLabel")) $("callFlipLabel").classList.toggle("hidden", !callVideoOn);
  const scr = $("callScreenBtn");
  if (scr) {
    scr.classList.toggle("on", callScreenOn || callScreenPending);
    scr.setAttribute("aria-label", callScreenOn ? "Bildschirmfreigabe beenden" : "Handy-Bildschirm teilen");
  }
  if ($("callScreenLabel")) $("callScreenLabel").textContent = callScreenOn ? "Teilen an" : "Bildschirm";
  const mini = $("callMiniMute");
  if (mini) mini.classList.toggle("muted", callMuted);
}
function callApplyAudioRoute() {
  const b = window.JarvisAndroid;
  if (!b) return;
  try { if (b.setCallAudio) b.setCallAudio(true); } catch (_) {}
  try { if (b.setSpeakerphone) b.setSpeakerphone(callSpeakerOn); } catch (_) {}
}
function toggleCallSpeaker() {
  callSpeakerOn = !callSpeakerOn;
  callApplyAudioRoute();
  callUpdateControls();
}
function setCallMuted(muted, send) {
  callMuted = Boolean(muted);
  if (callStream) callStream.getAudioTracks().forEach((t) => { t.enabled = !callMuted; });
  if (send && callWs && callWs.readyState === 1) {
    try { callWs.send(JSON.stringify({ type: "mute", muted: callMuted })); } catch (_) {}
  }
  callUpdateControls();
  if (callActive) {
    if (callMuted) callSetState("muted", "Stumm");
    else callSetState("listening", "H\u00f6rt zu \u2026");
  }
}
function callSetMinimized(min) {
  if (!callActive) return;
  callMinimized = Boolean(min);
  const panel = $("callPanel"), bar = $("callMiniBar");
  if (panel) panel.classList.toggle("minimized", callMinimized);
  if (bar) bar.classList.toggle("hidden", !callMinimized);
  callUpdateTimer();
}
async function startCallVideo(facing) {
  if (!callActive) return;
  const want = facing || callVideoFacing || "environment";
  try {
    const stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: want }, width: { ideal: 1280 }, height: { ideal: 720 } },
      audio: false,
    });
    if (!callActive) { stream.getTracks().forEach((t) => { try { t.stop(); } catch (_) {} }); return; }
    if (callVideoStream) callVideoStream.getTracks().forEach((t) => { try { t.stop(); } catch (_) {} });
    callVideoStream = stream;
    callVideoFacing = want;
    callVideoOn = true;
    callShowError("");
    const v = $("callLocalVideo");
    if (v) {
      v.srcObject = stream;
      v.classList.remove("hidden");
      const pr = v.play();
      if (pr && pr.catch) pr.catch(() => {});
    }
    const panel = $("callPanel");
    if (panel) panel.classList.add("video-on");
    callUpdateControls();
    if (callWs && callWs.readyState === 1) {
      try { callWs.send(JSON.stringify({ type: "video_start" })); } catch (_) {}
    }
    startCallVideoFrames();
  } catch (e) {
    callVideoOn = false;
    callShowError(callPermissionMessage(e, "Kamera"));
    callUpdateControls();
  }
}
function stopCallVideo(sendStop) {
  if (callVideoTimer) { clearInterval(callVideoTimer); callVideoTimer = null; }
  if (callVideoStream) {
    callVideoStream.getTracks().forEach((t) => { try { t.stop(); } catch (_) {} });
    callVideoStream = null;
  }
  const v = $("callLocalVideo");
  if (v) {
    try { v.pause(); } catch (_) {}
    v.srcObject = null;
    v.classList.add("hidden");
  }
  const panel = $("callPanel");
  if (panel) panel.classList.remove("video-on");
  const wasOn = callVideoOn;
  callVideoOn = false;
  callVideoBusy = false;
  if (sendStop && wasOn && callWs && callWs.readyState === 1) {
    try { callWs.send(JSON.stringify({ type: "video_stop" })); } catch (_) {}
  }
  callUpdateControls();
}
function startCallVideoFrames() {
  if (callVideoTimer) clearInterval(callVideoTimer);
  callVideoTimer = setInterval(sendCallVideoFrame, 320);
  sendCallVideoFrame();
}
async function sendCallVideoFrame() {
  if (!callActive || !callVideoOn || callVideoBusy || !callWs || callWs.readyState !== 1) return;
  const v = $("callLocalVideo");
  if (!v || !v.videoWidth) return;
  callVideoBusy = true;
  try {
    const w = 640;
    const h = Math.max(1, Math.round(v.videoHeight * (w / v.videoWidth)));
    const c = sendCallVideoFrame._canvas || (sendCallVideoFrame._canvas = document.createElement("canvas"));
    c.width = w; c.height = h;
    c.getContext("2d").drawImage(v, 0, 0, w, h);
    const blob = await new Promise((res) => c.toBlob(res, "image/jpeg", 0.62));
    if (!blob || !callVideoOn || !callWs || callWs.readyState !== 1) return;
    const dataUrl = await new Promise((res, rej) => {
      const fr = new FileReader();
      fr.onload = () => res(String(fr.result || ""));
      fr.onerror = rej;
      fr.readAsDataURL(blob);
    });
    const b64 = dataUrl.split(",")[1] || "";
    if (b64 && callWs && callWs.readyState === 1) {
      callWs.send(JSON.stringify({ type: "video_frame", data: b64 }));
    }
  } catch (_) { /* Frame verworfen */ }
  finally { callVideoBusy = false; }
}
async function toggleCallCamera() {
  if (!callActive) return;
  if (callVideoOn) { stopCallVideo(true); return; }
  await startCallVideo(callVideoFacing || "environment");
}
function pushPhoneScreenConfig() {
  const b = window.JarvisAndroid;
  if (!b || typeof b.setScreenShareConfig !== "function") return;
  try {
    b.setScreenShareConfig(
      Number(streamSettings.phone_screen_fps) || 5,
      Number(streamSettings.phone_screen_width) || 720,
      Number(streamSettings.phone_screen_quality) || 60
    );
  } catch (_) {}
}
function callSendScreenStart(active) {
  if (callWs && callWs.readyState === 1) {
    try {
      callWs.send(JSON.stringify({ type: active ? "phone_screen_start" : "phone_screen_stop" }));
    } catch (_) {}
  }
}
function callSetScreenState(active, message) {
  const was = callScreenOn;
  callScreenOn = Boolean(active);
  callScreenPending = false;
  if (message) callShowError(message);
  else if (callScreenOn) callShowError("");
  if (callActive && callScreenOn !== was) callSendScreenStart(callScreenOn);
  if (callScreenOn && !was) callLogLine("System", "Handy-Bildschirm wird an Jarvis geteilt.");
  if (!callScreenOn && was) callLogLine("System", "Bildschirmfreigabe beendet.");
  callUpdateControls();
}
// Native Bruecke der Android-App (CallForegroundService).
window.__jarvisScreenShareState = function (active, message) {
  callSetScreenState(Boolean(active), message ? String(message) : "");
};
window.__jarvisPhoneScreenFrame = function (b64) {
  if (!callActive || !callScreenOn || !b64) return;
  if (!callWs || callWs.readyState !== 1) return;
  try { callWs.send(JSON.stringify({ type: "phone_screen_frame", data: String(b64) })); } catch (_) {}
};
// Android-Zurueck-Taste: Anruf minimieren statt die App zu verlassen.
window.__jarvisHandleBack = function () {
  if (callActive && !callMinimized) {
    callSetMinimized(true);
    return true;
  }
  return false;
};
async function sendBrowserScreenFrame() {
  if (!callActive || !callScreenOn || callScreenCaptureBusy || !callScreenStream) return;
  if (!callWs || callWs.readyState !== 1) return;
  const v = $("callRemoteScreen");
  if (!v || !v.videoWidth) return;
  callScreenCaptureBusy = true;
  try {
    const w = Number(streamSettings.phone_screen_width) || 540;
    const h = Math.max(1, Math.round(v.videoHeight * (w / v.videoWidth)));
    const c = sendBrowserScreenFrame._canvas || (sendBrowserScreenFrame._canvas = document.createElement("canvas"));
    c.width = w; c.height = h;
    c.getContext("2d").drawImage(v, 0, 0, w, h);
    const sq = Math.max(0.1, Math.min(0.95, (Number(streamSettings.phone_screen_quality) || 60) / 100));
    const blob = await new Promise((res) => c.toBlob(res, "image/jpeg", sq));
    if (!blob || !callScreenOn || !callWs || callWs.readyState !== 1) return;
    const dataUrl = await new Promise((res, rej) => {
      const fr = new FileReader();
      fr.onload = () => res(String(fr.result || ""));
      fr.onerror = rej;
      fr.readAsDataURL(blob);
    });
    const b64 = dataUrl.split(",")[1] || "";
    if (b64 && callWs && callWs.readyState === 1) {
      callWs.send(JSON.stringify({ type: "phone_screen_frame", data: b64 }));
    }
  } catch (_) { /* Frame verworfen */ }
  finally { callScreenCaptureBusy = false; }
}
function stopBrowserScreenShare() {
  if (callScreenTimer) { clearInterval(callScreenTimer); callScreenTimer = null; }
  if (callScreenStream) {
    callScreenStream.getTracks().forEach((t) => { try { t.onended = null; t.stop(); } catch (_) {} });
    callScreenStream = null;
  }
  const v = $("callRemoteScreen");
  if (v) { try { v.pause(); } catch (_) {} v.srcObject = null; v.remove(); }
}
async function toggleCallScreenShare() {
  if (!callActive || callScreenPending) return;
  const b = window.JarvisAndroid;
  if (b && typeof b.startScreenShare === "function") {
    callScreenPending = true;
    callShowError("");
    callUpdateControls();
    try {
      if (callScreenOn) b.stopScreenShare();
      else b.startScreenShare();
    } catch (_) {
      callScreenPending = false;
      callShowError("Bildschirmfreigabe konnte nicht gestartet werden.");
      callUpdateControls();
    }
    return;
  }
  if (callScreenOn) {
    stopBrowserScreenShare();
    callSetScreenState(false, "");
    return;
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
    callShowError("Bildschirmfreigabe geht nur in der Jarvis-App auf dem Handy.");
    return;
  }
  try {
    const stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
    if (!callActive) { stream.getTracks().forEach((t) => { try { t.stop(); } catch (_) {} }); return; }
    callScreenStream = stream;
    let v = $("callRemoteScreen");
    if (!v) {
      v = document.createElement("video");
      v.id = "callRemoteScreen";
      v.autoplay = true; v.muted = true; v.playsInline = true;
      v.style.cssText = "position:fixed;width:2px;height:2px;opacity:0;pointer-events:none;left:-10px;top:-10px;";
      document.body.appendChild(v);
    }
    v.srcObject = stream;
    const pr = v.play(); if (pr && pr.catch) pr.catch(() => {});
    const track = stream.getVideoTracks()[0];
    if (track) track.onended = () => { if (callScreenOn) { stopBrowserScreenShare(); callSetScreenState(false, ""); } };
    callScreenPending = false;
    callSetScreenState(true, "");
    if (callScreenTimer) clearInterval(callScreenTimer);
    callScreenTimer = setInterval(sendBrowserScreenFrame,
      Math.max(33, Math.round(1000 / (Number(streamSettings.phone_screen_fps) || 5))));
    sendBrowserScreenFrame();
  } catch (e) {
    if (e && e.name !== "NotAllowedError") callShowError("Bildschirmfreigabe nicht verfuegbar.");
  }
}
async function flipCallCamera() {
  if (!callVideoOn) return;
  const next = callVideoFacing === "environment" ? "user" : "environment";
  await startCallVideo(next);
}
function callLogLine(who, text) {
  const box = $("callLog");
  if (!box) return;
  const row = document.createElement("div");
  row.className = "call-line " + (who === "Du" ? "you" : "jarvis");
  const tag = document.createElement("span");
  tag.className = "call-who";
  tag.textContent = who;
  row.appendChild(tag);
  row.appendChild(document.createTextNode(text || ""));
  box.appendChild(row);
  box.scrollTop = box.scrollHeight;
}
function callShowError(message) {
  const box = $("callError");
  if (!box) return;
  if (!message) {
    box.textContent = "";
    box.classList.add("hidden");
    return;
  }
  box.textContent = message;
  box.classList.remove("hidden");
}
function stopCallPlayback() {
  callPlayQueue = [];
  callReceivingAudio = false;
  callAudioChunks = [];
  if (callAudioSource) {
    try { callAudioSource.onended = null; callAudioSource.stop(); } catch (_) {}
    callAudioSource = null;
  }
}
function playNextCallAudio() {
  if (!callActive || !callCtx || callAudioSource) return;
  if (!callPlayQueue.length) {
    if (!callReceivingAudio) callSetState("listening", "H\u00f6rt zu \u2026");
    return;
  }
  const buf = callPlayQueue.shift();
  try {
    const src = callCtx.createBufferSource();
    src.buffer = buf;
    src.connect(callCtx.destination);
    callAudioSource = src;
    callSetState("speaking", "Spricht \u2026");
    src.onended = () => {
      if (callAudioSource !== src) return;
      callAudioSource = null;
      playNextCallAudio();
    };
    src.start();
  } catch (_) {
    callAudioSource = null;
    callShowError("Sprachausgabe konnte nicht abgespielt werden.");
  }
}
function downsampleCall16k(input, inRate) {
  if (inRate === 16000) {
    const out = new Int16Array(input.length);
    for (let i = 0; i < input.length; i++) {
      const s = Math.max(-1, Math.min(1, input[i]));
      out[i] = s < 0 ? s * 32768 : s * 32767;
    }
    return out;
  }
  const ratio = inRate / 16000;
  const outLen = Math.max(1, Math.floor(input.length / ratio));
  const out = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const pos = i * ratio;
    const i0 = Math.floor(pos);
    const frac = pos - i0;
    const a = input[i0] || 0;
    const b = input[i0 + 1] != null ? input[i0 + 1] : a;
    const s = Math.max(-1, Math.min(1, a * (1 - frac) + b * frac));
    out[i] = s < 0 ? s * 32768 : s * 32767;
  }
  return out;
}
function callPushCapture(float32) {
  if (!callActive || callMuted || !callWs || callWs.readyState !== 1) return;
  if (!float32 || !float32.length) return;
  callCaptureParts.push(float32);
  callCaptureSamples += float32.length;
  const need = Math.max(1, Math.round(callCtx.sampleRate * 0.04));
  while (callCaptureSamples >= need) {
    const combined = new Float32Array(callCaptureSamples);
    let off = 0;
    for (const part of callCaptureParts) { combined.set(part, off); off += part.length; }
    const take = combined.subarray(0, need);
    const rest = combined.subarray(need);
    callCaptureParts = rest.length ? [rest] : [];
    callCaptureSamples = rest.length;
    const pcm = downsampleCall16k(take, callCtx.sampleRate);
    try { callWs.send(pcm.buffer); } catch (_) { break; }
  }
}
async function startCallCapture() {
  if (!callStream || !callCtx || !callActive) return;
  try {
    callSource = callCtx.createMediaStreamSource(callStream);
    let node = null;
    const workletCode = `class JarvisCallProcessor extends AudioWorkletProcessor {
      process(inputs) {
        const ch = inputs[0] && inputs[0][0];
        if (ch) this.port.postMessage(ch.slice(0));
        return true;
      }
    }
    registerProcessor("jarvis-call", JarvisCallProcessor);`;
    if (callCtx.audioWorklet) {
      try {
        const url = URL.createObjectURL(new Blob([workletCode], { type: "application/javascript" }));
        await callCtx.audioWorklet.addModule(url);
        URL.revokeObjectURL(url);
        node = new AudioWorkletNode(callCtx, "jarvis-call");
        node.port.onmessage = (ev) => callPushCapture(ev.data);
      } catch (_) { node = null; }
    }
    if (!node) {
      node = callCtx.createScriptProcessor(2048, 1, 1);
      node.onaudioprocess = (ev) => callPushCapture(ev.inputBuffer.getChannelData(0));
    }
    const zero = callCtx.createGain();
    zero.gain.value = 0;
    callSource.connect(node);
    node.connect(zero);
    zero.connect(callCtx.destination);
    callNode = node;
  } catch (e) {
    callShowError("Mikrofon konnte nicht gestartet werden: " + (e.message || e));
  }
}
async function handleCallMessage(ev) {
  if (typeof ev.data === "string") {
    let d = null;
    try { d = JSON.parse(ev.data); } catch (_) { return; }
    if (!d || typeof d !== "object") return;
    if (d.type === "ready") {
      callSetState("listening", "H\u00f6rt zu \u2026");
    } else if (d.type === "state") {
      if (d.state === "muted") {
        setCallMuted(true, false);
      } else if (d.state === "listening") {
        if (!callMuted) callSetState("listening", "H\u00f6rt zu \u2026");
      } else if (d.state === "thinking") {
        callSetState("thinking", "Denkt nach \u2026");
      } else if (d.state === "speaking") {
        callSetState("speaking", "Spricht \u2026");
      } else if (d.state === "ended") {
        callSetState("", "Beendet");
      }
    } else if (d.type === "stream_settings") {
      if (d.settings && typeof d.settings === "object") {
        setStreamSettingValues(d.settings, { restart: true });
      }
      pushPhoneScreenConfig();
    } else if (d.type === "phone_screen_state") {
      // Desktop-Anzeige hat die Freigabe beendet -> Handy-Aufnahme stoppen.
      if (d.active === false && callScreenOn) {
        const b = window.JarvisAndroid;
        if (b && typeof b.stopScreenShare === "function") {
          try { b.stopScreenShare(); } catch (_) {}
        } else {
          stopBrowserScreenShare();
        }
        callSetScreenState(false, "");
      }
    } else if (d.type === "ended") {
      callEnded = true;
      callSetState("", "Aufgelegt");
      callLogLine("System", d.by === "jarvis" ? "Jarvis hat aufgelegt." : "Anruf beendet.");
      const started = Date.now();
      const finish = () => {
        if (!callActive) return;
        if ((!callAudioSource && !callPlayQueue.length && !callReceivingAudio)
            || Date.now() - started > 5000) {
          cleanupCall(false);
          return;
        }
        callEndTimer = setTimeout(finish, 150);
      };
      finish();
    } else if (d.type === "transcript") {
      callLogLine("Du", d.text || "");
    } else if (d.type === "reply") {
      callLogLine("Jarvis", d.text || "");
    } else if (d.type === "error") {
      callShowError(d.error || "Anruf-Fehler.");
      callSetState("listening", "H\u00f6rt zu \u2026");
    } else if (d.type === "audio_start") {
      callAudioChunks = [];
      callReceivingAudio = true;
    } else if (d.type === "audio_end") {
      callReceivingAudio = false;
      const chunks = callAudioChunks;
      callAudioChunks = [];
      if (!chunks.length || !callCtx) return;
      let total = 0;
      for (const c of chunks) total += c.length;
      const bytes = new Uint8Array(total);
      let off = 0;
      for (const c of chunks) { bytes.set(c, off); off += c.length; }
      try {
        const audioBuf = await callCtx.decodeAudioData(bytes.buffer.slice(0));
        if (!callActive) return;
        callPlayQueue.push(audioBuf);
        playNextCallAudio();
      } catch (_) {
        callShowError("Audio konnte nicht abgespielt werden.");
      }
    } else if (d.type === "audio_stop") {
      stopCallPlayback();
      if (!callMuted) callSetState("listening", "H\u00f6rt zu \u2026");
    }
    return;
  }
  if (callReceivingAudio && ev.data instanceof ArrayBuffer) {
    callAudioChunks.push(new Uint8Array(ev.data));
  }
}
function cleanupCall(sendStop) {
  if (callEndTimer) { clearTimeout(callEndTimer); callEndTimer = null; }
  callStopTimer();
  const ws = callWs;
  stopCallPlayback();
  if (callVideoTimer) { clearInterval(callVideoTimer); callVideoTimer = null; }
  const wasVideoOn = callVideoOn;
  if (ws && sendStop && ws.readyState === 1 && wasVideoOn) {
    try { ws.send(JSON.stringify({ type: "video_stop" })); } catch (_) {}
  }
  if (ws && sendStop && ws.readyState === 1 && callScreenOn) {
    try { ws.send(JSON.stringify({ type: "phone_screen_stop" })); } catch (_) {}
  }
  if (callScreenOn && window.JarvisAndroid && typeof window.JarvisAndroid.stopScreenShare === "function") {
    try { window.JarvisAndroid.stopScreenShare(); } catch (_) {}
  }
  stopBrowserScreenShare();
  callScreenOn = false;
  callScreenPending = false;
  if (callVideoStream) {
    callVideoStream.getTracks().forEach((t) => { try { t.stop(); } catch (_) {} });
    callVideoStream = null;
  }
  const lv = $("callLocalVideo");
  if (lv) { try { lv.pause(); } catch (_) {} lv.srcObject = null; lv.classList.add("hidden"); }
  callVideoOn = false;
  callVideoBusy = false;
  callWs = null;
  if (ws) {
    if (sendStop && ws.readyState === 1) {
      try { ws.send(JSON.stringify({ type: "stop" })); } catch (_) {}
    }
    try { ws.onclose = null; ws.onerror = null; ws.onmessage = null; ws.close(); } catch (_) {}
  }
  if (callNode) { try { callNode.disconnect(); } catch (_) {} callNode = null; }
  if (callSource) { try { callSource.disconnect(); } catch (_) {} callSource = null; }
  if (callStream) {
    callStream.getTracks().forEach((t) => { try { t.stop(); } catch (_) {} });
    callStream = null;
  }
  if (callCtx) { try { callCtx.close(); } catch (_) {} callCtx = null; }
  const b = window.JarvisAndroid;
  if (b && b.setCallAudio) { try { b.setCallAudio(false); } catch (_) {} }
  callActive = false;
  callEnded = false;
  callMuted = false;
  callMinimized = false;
  callSpeakerOn = true;
  callStartedAt = 0;
  callCaptureParts = [];
  callCaptureSamples = 0;
  const panel = $("callPanel");
  if (panel) panel.classList.remove("video-on", "minimized", "show-log");
  const bar = $("callMiniBar");
  if (bar) bar.classList.add("hidden");
  if ($("callBtn")) $("callBtn").classList.remove("recording");
  callUpdateControls();
  callUpdateTimer();
  setTimeout(() => { if (!callActive && $("callPanel")) $("callPanel").classList.add("hidden"); }, 700);
}
function endCall() {
  if (!callActive && !callWs && !callStream) {
    if ($("callPanel")) $("callPanel").classList.add("hidden");
    if ($("callMiniBar")) $("callMiniBar").classList.add("hidden");
    return;
  }
  callEnded = true;
  callSetState("", "Aufgelegt");
  cleanupCall(true);
}
async function startCall(options) {
  if (callActive) return;
  callActive = true;
  callEnded = false;
  if (callEndTimer) { clearTimeout(callEndTimer); callEndTimer = null; }
  callMuted = false;
  callMinimized = false;
  callSpeakerOn = true;
  callVideoOn = false;
  callVideoBusy = false;
  callVideoFacing = "environment";
  callScreenOn = false;
  callScreenPending = false;
  stopBrowserScreenShare();
  callStartedAt = Date.now();
  callShowError("");
  if ($("callLog")) $("callLog").innerHTML = "";
  const panel = $("callPanel");
  if (panel) panel.classList.remove("hidden", "minimized", "video-on", "show-log");
  const bar = $("callMiniBar");
  if (bar) bar.classList.add("hidden");
  if ($("callBtn")) $("callBtn").classList.add("recording");
  callStartTimer();
  callUpdateControls();
  callSetState("connecting", "Verbinde \u2026");
  callApplyAudioRoute();
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    const msg = "Mikrofon nicht verf\u00fcgbar. Bitte die Seite \u00fcber HTTPS \u00f6ffnen.";
    callShowError(msg);
    addBubble("tool", msg);
    callSetState("", "Fehler");
    cleanupCall(false);
    return;
  }
  try {
    try { callCtx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: 16000 }); }
    catch (_) { callCtx = new (window.AudioContext || window.webkitAudioContext)(); }
    if (callCtx.state === "suspended") { try { await callCtx.resume(); } catch (_) {} }
    callStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      video: false,
    });
  } catch (e) {
    const msg = callPermissionMessage(e, "Mikrofon");
    callShowError(msg);
    addBubble("tool", msg);
    callSetState("", "Fehler");
    cleanupCall(false);
    return;
  }
  try {
    // Sitzung vor dem Anruf sicherstellen (wichtig nach Dienst-Neustart und
    // fuer die Bildschirmfreigabe, die eine echte Login-Sitzung verlangt).
    await ensureLoginSession();
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const incomingId = options && options.incoming ? String(options.incoming) : "";
    const ws = new WebSocket(proto + "//" + location.host + "/ws/call"
      + (incomingId ? "?incoming=" + encodeURIComponent(incomingId) : ""));
    ws.binaryType = "arraybuffer";
    callWs = ws;
    ws.onopen = () => {
      if (callWs !== ws || !callActive) { try { ws.close(); } catch (_) {} return; }
      try { ws.send(JSON.stringify({ type: "start" })); } catch (_) {}
      callApplyAudioRoute();
      callSetState("listening", "H\u00f6rt zu \u2026");
      pushPhoneScreenConfig();
      startCallCapture();
    };
    ws.onmessage = (ev) => { handleCallMessage(ev).catch(() => {}); };
    ws.onerror = () => { if (callWs === ws && !callEnded) callShowError("Verbindung zu Jarvis fehlgeschlagen."); };
    ws.onclose = () => {
      if (callWs !== ws) return;
      const wasActive = callActive;
      callWs = null;
      if (callEnded) return;
      if (wasActive) {
        callShowError("Verbindung zum PC beendet.");
        callSetState("", "Beendet");
        cleanupCall(false);
      }
    };
  } catch (e) {
    callShowError("Anruf konnte nicht gestartet werden: " + (e.message || e));
    cleanupCall(false);
  }
}
if ($("callBtn")) {
  $("callBtn").addEventListener("click", () => {
    if (callActive) endCall(); else startCall();
  });
}
if ($("callHangup")) $("callHangup").addEventListener("click", endCall);
if ($("callMiniHangup")) $("callMiniHangup").addEventListener("click", endCall);
if ($("callMute")) {
  $("callMute").addEventListener("click", () => {
    if (!callActive) return;
    setCallMuted(!callMuted, true);
  });
}
if ($("callMiniMute")) {
  $("callMiniMute").addEventListener("click", () => {
    if (!callActive) return;
    setCallMuted(!callMuted, true);
  });
}
if ($("callSpeakerBtn")) $("callSpeakerBtn").addEventListener("click", toggleCallSpeaker);
if ($("callCamBtn")) $("callCamBtn").addEventListener("click", () => { toggleCallCamera().catch(() => {}); });
if ($("callFlipBtn")) $("callFlipBtn").addEventListener("click", () => { flipCallCamera().catch(() => {}); });
if ($("callScreenBtn")) $("callScreenBtn").addEventListener("click", () => { toggleCallScreenShare().catch(() => {}); });
if ($("callMinBtn")) $("callMinBtn").addEventListener("click", () => callSetMinimized(true));
if ($("callMiniRestore")) $("callMiniRestore").addEventListener("click", () => callSetMinimized(false));
if ($("callMoreBtn")) {
  $("callMoreBtn").addEventListener("click", () => {
    if ($("callPanel")) $("callPanel").classList.toggle("show-log");
  });
}
callUpdateControls();

/* ---------- Handy-Bildschirm in der Desktop-App (Tauri/Web-Bridge) ---------- */
// Die Freigabe kommt aus dem Web-Anruf (/ws/call) und wird serverseitig nur
// im Speicher gehalten. Der Desktop-Viewer lauscht auf /ws/phone-screen und
// zeigt nur waehrend der Freigabe ein Panel mit "Handy-Bildschirm".
let phoneViewerStarted = false;
let phoneViewerWs = null;
let phoneViewerRetry = null;
let phoneViewerActive = false;
let phoneViewerPopoutMode = "none"; // "none" | "popout" | "hidden" | "panel"
let phoneViewerPopoutDismissed = false;
let phoneViewerPipeline = null;
let phoneViewerBackCanvas = null;
let phoneViewerCtx = null;
let phoneViewerPacketErrors = 0;
window.__jarvisPhoneScreenStats = () => ({
  active: phoneViewerActive,
  packetErrors: phoneViewerPacketErrors,
  pipeline: phoneViewerPipeline ? phoneViewerPipeline.snapshot() : null,
});
function isPhoneScreenDesktopViewer() {
  return !window.JarvisAndroid && !/Android/i.test(navigator.userAgent || "");
}
function phoneViewerSetStatus(text) {
  const el = $("phoneScreenStatus");
  if (el) el.textContent = text || "";
}
function phonePopoutHost() {
  const host = window.JarvisPhonePopoutHost;
  return host && host.available() ? host : null;
}
function resetPhoneScreenPanelDom() {
  const panel = $("phoneScreenPanel");
  if (panel) panel.classList.add("hidden");
  const canvas = $("phoneScreenCanvas");
  const msg = $("phoneScreenMsg");
  if (canvas) {
    canvas.classList.add("hidden");
    try {
      if (phoneViewerCtx && canvas.width && canvas.height) {
        phoneViewerCtx.clearRect(0, 0, canvas.width, canvas.height);
      }
      canvas.width = 0;
      canvas.height = 0;
    } catch (_) {}
  }
  phoneViewerCtx = null;
  if (phoneViewerBackCanvas) {
    try {
      const bctx = phoneViewerBackCanvas.getContext("2d");
      if (bctx) bctx.clearRect(0, 0, phoneViewerBackCanvas.width, phoneViewerBackCanvas.height);
      phoneViewerBackCanvas.width = 0;
      phoneViewerBackCanvas.height = 0;
    } catch (_) {}
    phoneViewerBackCanvas = null;
  }
  if (msg) {
    msg.textContent = "Warte auf Bild \u2026";
    msg.classList.remove("hidden");
  }
  if (phoneViewerPipeline) phoneViewerPipeline.reset();
  phoneViewerSetStatus("Live");
}
function hidePhoneScreenPanel() {
  phoneViewerActive = false;
  resetPhoneScreenPanelDom();
}
function showPhoneScreenPanel() {
  phoneViewerActive = true;
  const panel = $("phoneScreenPanel");
  if (panel) panel.classList.remove("hidden");
}
function decodePhoneViewerFrame(item) {
  return new Promise((resolve) => {
    if (!item || !item.blob || !phoneViewerActive) {
      resolve("cancelled");
      return;
    }
    const url = URL.createObjectURL(item.blob);
    const probe = new Image();
    let finished = false;
    const finish = (ok) => {
      if (finished) return;
      finished = true;
      clearTimeout(timer);
      try { URL.revokeObjectURL(url); } catch (_) {}
      if (!ok || !probe.naturalWidth || !probe.naturalHeight || !phoneViewerActive) {
        resolve(ok ? "cancelled" : false);
        return;
      }
      try {
        const w = probe.naturalWidth || probe.width;
        const h = probe.naturalHeight || probe.height;
        if (!phoneViewerBackCanvas) phoneViewerBackCanvas = document.createElement("canvas");
        if (phoneViewerBackCanvas.width !== w || phoneViewerBackCanvas.height !== h) {
          phoneViewerBackCanvas.width = w;
          phoneViewerBackCanvas.height = h;
        }
        const bctx = phoneViewerBackCanvas.getContext("2d", { alpha: false });
        if (!bctx) { resolve(false); return; }
        bctx.drawImage(probe, 0, 0, w, h);
        const target = $("phoneScreenCanvas");
        if (!target) { resolve(false); return; }
        if (target.width !== w || target.height !== h) {
          target.width = w;
          target.height = h;
        }
        if (!phoneViewerCtx) phoneViewerCtx = target.getContext("2d", { alpha: false });
        if (!phoneViewerCtx) { resolve(false); return; }
        // Doppelpuffer: sichtbares Canvas nur komplett mit fertigem Bild tauschen.
        phoneViewerCtx.drawImage(phoneViewerBackCanvas, 0, 0);
        target.classList.remove("hidden");
        const msg = $("phoneScreenMsg");
        if (msg) msg.classList.add("hidden");
        resolve(true);
      } catch (_) {
        resolve(false);
      }
    };
    const timer = setTimeout(() => finish(false), 1800);
    probe.onload = () => finish(true);
    probe.onerror = () => finish(false);
    probe.src = url;
    if (probe.decode) probe.decode().then(() => finish(true)).catch(() => {});
  });
}
function ensurePhoneViewerPipeline() {
  if (!phoneViewerPipeline && window.JarvisScreenReceiver) {
    phoneViewerPipeline = new window.JarvisScreenReceiver.LatestFramePipeline({
      decodeDraw: decodePhoneViewerFrame,
    });
  }
  return phoneViewerPipeline;
}
function handlePhoneViewerFrame(data) {
  if (!window.JarvisScreenReceiver) return;
  const pkt = window.JarvisScreenReceiver.parseScreenPacket(data);
  if (!pkt || !pkt.valid) {
    phoneViewerPacketErrors++;
    return;
  }
  if (phonePopoutHost() && phoneViewerPopoutMode !== "panel") {
    // Pop-out offen oder per "Beenden" geschlossen: Das eigene Fenster zeigt
    // den Frame; im Hauptfenster wird nichts decodiert oder gezeichnet.
    return;
  }
  showPhoneScreenPanel();
  const pipe = ensurePhoneViewerPipeline();
  if (!pipe) return;
  pipe.push({
    seq: pkt.seq, ts: pkt.ts,
    blob: new Blob([pkt.jpeg], { type: "image/jpeg" }),
    bytes: pkt.jpeg.byteLength,
  });
  phoneViewerSetStatus("Live");
}
function phoneViewerOnMessage(ev) {
  if (typeof ev.data === "string") {
    let d = null;
    try { d = JSON.parse(ev.data); } catch (_) { return; }
    if (!d || typeof d !== "object") return;
    if (d.type === "state") {
      if (d.active) {
        phoneViewerActive = true;
        const host = phonePopoutHost();
        if (host) {
          host.setButton("screen", true);
          if (phoneViewerPopoutMode === "panel") {
            // Angedockt: Anzeige im Hauptfenster.
            showPhoneScreenPanel();
          } else if (phoneViewerPopoutMode === "none" && !phoneViewerPopoutDismissed) {
            // Neubeginn der Freigabe: eigenes Pop-out-Fenster oeffnen.
            phoneViewerPopoutMode = "popout";
            resetPhoneScreenPanelDom();
            host.open("screen");
          } else {
            // Pop-out laeuft bereits oder wurde per "Beenden" geschlossen.
            resetPhoneScreenPanelDom();
          }
        } else {
          showPhoneScreenPanel();
          const canvas = $("phoneScreenCanvas");
          const msg = $("phoneScreenMsg");
          if (canvas && canvas.classList.contains("hidden") && msg) {
            msg.classList.remove("hidden");
          }
        }
        phoneViewerSetStatus("Live");
      } else {
        const host = phonePopoutHost();
        if (host) {
          host.close("screen");
          host.setButton("screen", false);
          phoneViewerPopoutMode = "none";
          phoneViewerPopoutDismissed = false;
        }
        hidePhoneScreenPanel();
      }
    }
    return;
  }
  if (ev.data instanceof ArrayBuffer || (ArrayBuffer.isView && ArrayBuffer.isView(ev.data))) {
    handlePhoneViewerFrame(ev.data);
  }
}
function connectPhoneViewer() {
  if (!isPhoneScreenDesktopViewer()) return;
  if (phoneViewerWs && (phoneViewerWs.readyState === 0 || phoneViewerWs.readyState === 1)) return;
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  let ws;
  try {
    ws = new WebSocket(proto + "//" + location.host + "/ws/phone-screen");
  } catch (_) {
    schedulePhoneViewerReconnect();
    return;
  }
  ws.binaryType = "arraybuffer";
  phoneViewerWs = ws;
  ws.onmessage = phoneViewerOnMessage;
  ws.onclose = () => {
    if (phoneViewerWs !== ws) return;
    phoneViewerWs = null;
    const host = phonePopoutHost();
    if (host) {
      host.close("screen");
      host.setButton("screen", false);
      phoneViewerPopoutMode = "none";
      phoneViewerPopoutDismissed = false;
    }
    if (phoneViewerActive) hidePhoneScreenPanel();
    else resetPhoneScreenPanelDom();
    schedulePhoneViewerReconnect();
  };
  ws.onerror = () => { try { ws.close(); } catch (_) {} };
}
function schedulePhoneViewerReconnect() {
  if (!isPhoneScreenDesktopViewer()) return;
  if (phoneViewerRetry) return;
  phoneViewerRetry = setTimeout(() => {
    phoneViewerRetry = null;
    connectPhoneViewer();
  }, 2000);
}
function startPhoneScreenViewer() {
  if (phoneViewerStarted || !isPhoneScreenDesktopViewer()) return;
  phoneViewerStarted = true;
  hidePhoneScreenPanel();
  const host = phonePopoutHost();
  if (host) {
    host.onOpenRequest((kind) => {
      if (kind !== "screen") return;
      phoneViewerPopoutDismissed = false;
      phoneViewerPopoutMode = "popout";
      resetPhoneScreenPanelDom();
    });
    host.onClosed((kind) => {
      if (kind !== "screen" || !phoneViewerActive) return;
      phoneViewerPopoutDismissed = true;
      phoneViewerPopoutMode = "hidden";
      resetPhoneScreenPanelDom();
      host.setButton("screen", true);
    });
    host.onDock((kind) => {
      if (kind !== "screen" || !phoneViewerActive) return;
      phoneViewerPopoutDismissed = false;
      phoneViewerPopoutMode = "panel";
      showPhoneScreenPanel();
      host.setButton("screen", true);
    });
  }
  connectPhoneViewer();
}
async function stopPhoneViewerFromDesktop() {
  const btn = $("phoneScreenStop");
  if (btn) btn.disabled = true;
  phoneViewerSetStatus("Beende \u2026");
  try {
    await api("/api/phone-screen/stop", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    hidePhoneScreenPanel();
  } catch (_) {
    phoneViewerSetStatus("Fehler");
  } finally {
    if (btn) btn.disabled = false;
  }
}
if ($("phoneScreenStop")) {
  $("phoneScreenStop").addEventListener("click", () => {
    stopPhoneViewerFromDesktop();
  });
}

/* ---------- Start ---------- */
ensureAuth();
