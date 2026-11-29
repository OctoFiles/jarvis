"use strict";

/* Einstellungen, Local/API und Systemdaten fuer die Tauri-Desktopansicht. */
(() => {
  const params = new URLSearchParams(location.search);
  if (params.get("ui") !== "plasma") return;

  const $ = (id) => document.getElementById(id);
  const app = $("app");
  const modeBtn = document.querySelector('#plasmaMenu button[data-target="mode"]');
  const voiceBtn = document.querySelector('#plasmaMenu button[data-target="voice"]');
  if (!app || !modeBtn) return;

  let currentMode = "api";
  let voiceActive = false;
  let dataTimer = null;
  let stateTimer = null;
  // Erst nach erfolgreichem Laden darf gespeichert werden. Sonst wuerden
  // die anfangs ungecheckten Checkboxen als "false" geschrieben und z. B.
  // das Wake-Word still abgeschaltet.
  let settingsLoaded = false;

  const scrim = document.createElement("div");
  scrim.id = "desktopPanelScrim";
  app.appendChild(scrim);

  const dataPanel = document.createElement("aside");
  dataPanel.id = "desktopDataPanel";
  dataPanel.className = "desktop-panel";
  dataPanel.innerHTML = `
    <div class="desktop-panel-head">
      <span>SYSTEM &amp; STATUS</span>
      <button type="button" data-close="data" aria-label="Schliessen">&times;</button>
    </div>
    <div id="desktopDataGrid" class="desktop-data-grid"></div>`;
  app.appendChild(dataPanel);

  const settingsPanel = document.createElement("aside");
  settingsPanel.id = "desktopSettingsPanel";
  settingsPanel.className = "desktop-panel";
  settingsPanel.innerHTML = `
    <div class="desktop-panel-head">
      <span>EINSTELLUNGEN</span>
      <button type="button" data-close="settings" aria-label="Schliessen">&times;</button>
    </div>
    <form id="desktopSettingsForm" autocomplete="off">
      <section>
        <h3>SPRACHMODELL</h3>
        <label>Betriebsart
          <select data-key="llm_mode">
            <option value="api">Cloud / API (Internet)</option>
            <option value="local">Lokal (dieser PC)</option>
          </select>
        </label>
        <label>Modell <input data-key="model_name" type="text"></label>
        <label>API-URL <input data-key="api_base_url" type="text" placeholder="https://..."></label>
        <label>API-Key <input data-key="api_key" type="password" placeholder="gespeichert"></label>
        <label>Vision-Modell <input data-key="vision_model" type="text"></label>
        <div class="desktop-form-row">
          <label>Temperatur <input data-key="temperature" type="number" step="0.05" min="0" max="2"></label>
          <label>Max. Tokens <input data-key="max_tokens" type="number" step="64" min="64"></label>
        </div>
      </section>
      <section>
        <h3>LOKALES MODELL</h3>
        <label>Modell-Datei <input data-key="local_model_file" type="text" placeholder="Pfad zur .gguf"></label>
        <div class="desktop-form-row">
          <label>Port <input data-key="local_port" type="number" min="1" max="65535"></label>
          <label>Kontext <input data-key="local_ctx" type="number" min="512" step="512"></label>
          <label>GPU-Schichten <input data-key="local_gpu_layers" type="number" min="0"></label>
        </div>
        <label>Server nach Leerlauf beenden (Minuten) <input data-key="local_idle_minutes" type="number" min="0"></label>
      </section>
      <section>
        <h3>SPRACHEINGABE</h3>
        <label>Whisper-Modell <input data-key="whisper_model" type="text" placeholder="small"></label>
        <div class="desktop-form-row">
          <label>Gerät
            <select data-key="whisper_device">
              <option value="auto">Auto</option>
              <option value="cuda">GPU / CUDA</option>
              <option value="cpu">CPU</option>
            </select>
          </label>
          <label>Berechnung <input data-key="whisper_compute" type="text" placeholder="float32"></label>
          <label>Sprache <input data-key="stt_language" type="text" placeholder="de"></label>
        </div>
        <div class="desktop-form-row">
          <label>Sprechpause (s) <input data-key="silence_after_speech" type="number" step="0.1" min="0.2"></label>
          <label>Mikrofon
            <select data-key="mic_device_name" id="desktopMicSelect">
              <option value="">Automatisch (bestes Signal)</option>
            </select>
          </label>
        </div>
        <div class="desktop-mic-test">
          <button type="button" id="desktopMicTest">Mikrofon testen</button>
          <span id="desktopMicInfo" class="desktop-mic-info">–</span>
        </div>
        <div id="desktopMicLevels" class="desktop-mic-levels"></div>
        <label class="desktop-check"><input data-key="barge_in_enabled" type="checkbox"> Dazwischenreden erlauben</label>
      </section>
      <section>
        <h3>SPRACHAUSGABE</h3>
        <label class="desktop-check"><input data-key="tts_enabled" type="checkbox"> Vorlesen aktiv</label>
        <label>Engine
          <select data-key="tts_engine">
            <option value="piper">Piper (lokal)</option>
            <option value="edge">Edge TTS (Internet)</option>
            <option value="kokoro">Kokoro (lokal)</option>
            <option value="sapi">Windows SAPI</option>
          </select>
        </label>
        <div class="desktop-form-row">
          <label>Lautstärke <input data-key="tts_volume" type="number" step="0.05" min="0" max="1"></label>
          <label>Tempo <input data-key="tts_rate" type="number" min="80" max="320"></label>
          <label>Tonhöhe <input data-key="tts_pitch" type="number" min="-6" max="6"></label>
          <label>Wärme <input data-key="tts_warmth" type="number" min="0" max="100"></label>
        </div>
        <label>Piper-Stimme <input data-key="piper_voice" type="text"></label>
        <label>Edge-Stimme <input data-key="tts_edge_voice" type="text"></label>
        <label>Kokoro-Stimme <input data-key="kokoro_voice" type="text"></label>
      </section>
      <section>
        <h3>ALLGEMEIN</h3>
        <label class="desktop-check"><input data-key="auto_listen_on_start" type="checkbox"> Sprachsteuerung beim Start aktiv</label>
        <label class="desktop-check"><input data-key="wake_word_enabled" type="checkbox"> Wake-Word aktiv</label>
        <div class="desktop-form-row">
          <label>Wake-Word <input data-key="wake_word" type="text"></label>
          <label>Schwelle <input data-key="wake_threshold" type="number" step="0.05" min="0" max="1"></label>
        </div>
        <label class="desktop-check"><input data-key="require_confirmation" type="checkbox"> Vor Aktionen nachfragen (aus = alles ohne Rückfrage)</label>
        <div class="desktop-form-row">
          <label>Fernzugriff App/Handy
            <select data-key="remote_web_max_tier">
              <option value="1">1 – nur lesen</option>
              <option value="2">2 – ändern</option>
              <option value="3">3 – alles (System)</option>
            </select>
          </label>
          <label>Fernzugriff Telegram
            <select data-key="remote_telegram_max_tier">
              <option value="1">1 – nur lesen</option>
              <option value="2">2 – ändern</option>
              <option value="3">3 – alles (System)</option>
            </select>
          </label>
          <label>Fernzugriff Satellit
            <select data-key="remote_satellite_max_tier">
              <option value="1">1 – nur lesen</option>
              <option value="2">2 – ändern</option>
              <option value="3">3 – alles (System)</option>
            </select>
          </label>
        </div>
        <label class="desktop-check"><input data-key="allow_downloads" type="checkbox"> Automatische Downloads erlauben</label>
        <label class="desktop-check"><input data-key="autostart" type="checkbox"> Mit Windows starten</label>
        <div class="desktop-form-row">
          <label>OCR-Sprache <input data-key="ocr_language" type="text"></label>
          <label>Antwortsprache <input data-key="language" type="text"></label>
        </div>
      </section>
      <section>
        <h3>LEISTUNG</h3>
        <label class="desktop-check"><input data-key="stream_enabled" type="checkbox"> Token-Streaming</label>
        <label class="desktop-check"><input data-key="tts_stream" type="checkbox"> Sätze direkt vorlesen</label>
        <label class="desktop-check"><input data-key="tool_filter_enabled" type="checkbox"> Nur passende Werkzeuge senden</label>
        <div class="desktop-form-row">
          <label>Verlauf <input data-key="history_limit" type="number" min="1"></label>
          <label>Max. Tool-Schritte <input data-key="max_tool_steps" type="number" min="1"></label>
        </div>
      </section>
      <section>
        <h3>WEITERE EINSTELLUNGEN</h3>
        <div id="desktopAdvancedFields" class="desktop-advanced-fields"></div>
      </section>
      <div class="desktop-form-actions">
        <button type="button" id="desktopClearHistory">Verlauf löschen</button>
        <button type="submit" id="desktopSaveSettings">Speichern</button>
      </div>
      <p id="desktopSettingsInfo" class="desktop-settings-info"></p>
    </form>`;
  app.appendChild(settingsPanel);

  function closePanels() {
    document.body.classList.remove("panel-open");
    dataPanel.classList.remove("open");
    settingsPanel.classList.remove("open");
    if (dataTimer) {
      clearInterval(dataTimer);
      dataTimer = null;
    }
  }

  function openPanel(panel) {
    closePanels();
    document.body.classList.add("panel-open");
    panel.classList.add("open");
    if (panel === dataPanel) {
      loadData();
      dataTimer = setInterval(loadData, 2000);
    }
  }

  scrim.addEventListener("click", closePanels);
  document.querySelectorAll("[data-close]").forEach((button) => {
    button.addEventListener("click", closePanels);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closePanels();
  });

  /* ---------- Local / API ---------- */
  async function refreshState() {
    try {
      const response = await fetch("/api/desktop/state", { cache: "no-store" });
      if (!response.ok) return null;
      const data = await response.json();
      currentMode = data.mode === "local" ? "local" : "api";
      modeBtn.textContent = currentMode === "local" ? "LOKAL" : "API";
      modeBtn.title = currentMode === "local"
        ? "Lokal aktiv - Klick fuer Cloud/API"
        : "Cloud/API aktiv - Klick fuer lokal";
      voiceActive = Boolean(data.voice_active);
      updateMicBadge(data);
      if (voiceBtn) {
        voiceBtn.textContent = voiceActive ? "\u25C9" : "\u25CB";
        voiceBtn.classList.toggle("active", voiceActive);
        voiceBtn.title = voiceActive
          ? "Sprachsteuerung aktiv - Klick zum Stoppen"
          : "Sprachsteuerung starten (Hey Jarvis)";
      }
      return data;
    } catch (_) {
      return null;
    }
  }

  function updateMicState(state, active, signalOk) {
    const badge = $("heroMic");
    if (!badge) return;
    if (!active) {
      badge.textContent = "STIMME \u00b7 AUS";
      badge.className = "hero-mic unknown";
    } else if (state === "listening") {
      badge.textContent = "MIKRO \u00b7 H\u00d6RT ZU";
      badge.className = "hero-mic";
    } else if (state === "transcribing") {
      badge.textContent = "MIKRO \u00b7 VERSTEHE ...";
      badge.className = "hero-mic";
    } else if (signalOk) {
      badge.textContent = "MIKRO \u00b7 BEREIT";
      badge.className = "hero-mic";
    } else {
      badge.textContent = "MIKRO \u00b7 KEIN SIGNAL";
      badge.className = "hero-mic dead";
    }
  }

  /* Mikrofon-Status direkt unter dem Hero-Status anzeigen. */
  function updateMicBadge(data) {
    const badge = $("heroMic");
    if (!badge) return;
    const mic = data.mic || {};
    const label = mic.label || "";
    badge.title = label
      ? `Mikrofon: ${label}`
      : "Kein Mikrofon erkannt";
    updateMicState(data.voice_state, data.voice_active, mic.signal_ok);
  }

  async function toggleMode() {
    const next = currentMode === "local" ? "api" : "local";
    modeBtn.textContent = "...";
    try {
      const response = await fetch("/api/desktop/mode", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: next }),
      });
      if (!response.ok) throw new Error("Moduswechsel fehlgeschlagen");
      await new Promise((resolve) => setTimeout(resolve, 900));
    } catch (_) {
      modeBtn.textContent = "!";
      await new Promise((resolve) => setTimeout(resolve, 700));
    }
    await refreshState();
  }

  async function toggleVoice() {
    const next = !voiceActive;
    if (voiceBtn) {
      voiceBtn.textContent = "...";
      voiceBtn.classList.remove("active");
    }
    try {
      const response = await fetch("/api/desktop/voice", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: next }),
      });
      if (!response.ok) throw new Error("Sprachsteuerung nicht erreichbar");
      await new Promise((resolve) => setTimeout(resolve, next ? 1600 : 500));
    } catch (_) {
      if (voiceBtn) voiceBtn.textContent = "!";
      await new Promise((resolve) => setTimeout(resolve, 800));
    }
    await refreshState();
  }

  /* ---------- Systemdaten ---------- */
  function statRow(label, value) {
    return `<div class="desktop-stat"><span>${label}</span><strong>${value}</strong></div>`;
  }

  async function loadData() {
    const data = await refreshState();
    if (!data) return;
    const stats = data.stats || {};
    const gpu = stats.gpu == null ? "–" : `${Math.round(stats.gpu)} %`;
    const gpuTemp = stats.gpu_temp == null ? "" : ` · ${Math.round(stats.gpu_temp)} °C`;
    const vram = stats.vram_used_mb && stats.vram_total_mb
      ? `${(stats.vram_used_mb / 1024).toFixed(1)} / ${(stats.vram_total_mb / 1024).toFixed(0)} GB`
      : "–";
    const micValue = !data.voice_active
      ? "AUS"
      : ((data.mic || {}).signal_ok ? "OK" : "KEIN SIGNAL");
    const uptime = Number(stats.uptime_s || 0);
    const session = `${String(Math.floor(uptime / 3600)).padStart(2, "0")}:${String(Math.floor(uptime % 3600 / 60)).padStart(2, "0")}`;
    $("desktopDataGrid").innerHTML = [
      statRow("CPU", stats.cpu == null ? "–" : `${Math.round(stats.cpu)} %`),
      statRow("RAM", stats.ram == null ? "–" : `${Math.round(stats.ram)} %`),
      statRow("GPU", gpu + gpuTemp),
      statRow("VRAM", vram),
      statRow("PLATTE", stats.disk_free_gb == null ? "–" : `${stats.disk_free_gb.toFixed(1)} GB frei`),
      statRow("SITZUNG", session),
      statRow("MIKRO", micValue),
      statRow("MODUS", data.mode === "local" ? "LOKAL" : "API"),
      statRow("MODELL", data.model || "–"),
    ].join("");
  }

  /* ---------- Einstellungen ---------- */
  const form = $("desktopSettingsForm");

  function setField(key, value) {
    const field = form.querySelector(`[data-key="${key}"]`);
    if (!field) return;
    if (field.type === "checkbox") field.checked = Boolean(value);
    else field.value = value == null ? "" : String(value);
  }

  function prettyKey(key) {
    return key.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
  }

  function addAdvancedField(key, value) {
    const label = document.createElement("label");
    if (typeof value === "boolean") label.className = "desktop-check";
    const text = document.createElement("span");
    text.textContent = prettyKey(key);
    const input = document.createElement("input");
    input.dataset.key = key;
    if (typeof value === "boolean") {
      input.type = "checkbox";
    } else if (typeof value === "number") {
      input.type = "number";
      input.step = "any";
    } else {
      input.type = "text";
    }
    if (typeof value === "boolean") label.append(input, text);
    else label.append(text, input);
    $("desktopAdvancedFields").appendChild(label);
  }

  /* Der gespeicherte API-Key wird vom Server nie zurueckgegeben. Damit das
     Feld nicht wie "geloescht" aussieht, zeigt es eine Maske; die Maske selbst
     wird nie gespeichert, ein neu getippter Wert ersetzt den Key. */
  const API_KEY_MASK = "\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022\u2022";
  let apiKeyStored = false;

  const apiKeyInput = () => form.querySelector('[data-key="api_key"]');

  async function loadSettings() {
    const info = $("desktopSettingsInfo");
    const saveBtn = $("desktopSaveSettings");
    settingsLoaded = false;
    if (saveBtn) saveBtn.disabled = true;
    info.textContent = "Lade Einstellungen ...";
    try {
      const response = await fetch("/api/desktop/settings", { cache: "no-store" });
      const data = await response.json();
      if (!data.ok) throw new Error(data.error || "Fehler");
      const settings = data.settings || {};
      const known = new Set(
        [...form.querySelectorAll("[data-key]")].map((field) => field.dataset.key)
      );
      Object.entries(settings).forEach(([key, value]) => {
        if (key === "api_key_set" || known.has(key)) return;
        addAdvancedField(key, value);
        known.add(key);
      });
      Object.entries(settings).forEach(([key, value]) => setField(key, value));
      const keyField = apiKeyInput();
      apiKeyStored = Boolean(data.settings?.api_key_set);
      if (keyField) {
        keyField.value = apiKeyStored ? API_KEY_MASK : "";
        keyField.placeholder = apiKeyStored
          ? "gespeichert - leer lassen zum Behalten"
          : "API-Key eintragen";
        keyField.title = apiKeyStored
          ? "API-Key ist gespeichert (wird nicht angezeigt). Neu tippen ersetzt ihn."
          : "";
      }
      info.textContent = "";
      settingsLoaded = true;
      if (saveBtn) saveBtn.disabled = false;
    } catch (error) {
      info.textContent = (error.message || "Einstellungen nicht ladbar")
        + " - Speichern gesperrt, bitte Panel neu oeffnen.";
    }
  }

  /* ---------- Mikrofon ---------- */
  function micLevelRow(device, silencePeak) {
    const peak = Number(device.peak == null ? 0 : device.peak);
    const percent = Math.min(100, Math.round((peak / 2000) * 100));
    const dead = device.peak != null && peak < silencePeak;
    const rms = device.rms == null ? "" : ` · RMS ${Number(device.rms).toFixed(0)}`;
    const name = device.name + (device.loopback ? " (Loopback)" : "");
    return `<div class="desktop-mic-level${dead ? " dead" : ""}"
      title="${name}"><span>${name}</span>
      <span class="desktop-mic-bar"><i style="width:${percent}%"></i></span>
      <em>${device.peak == null ? "?" : peak}${rms}</em></div>`;
  }

  async function loadMic(measure) {
    const select = $("desktopMicSelect");
    const info = $("desktopMicInfo");
    const levels = $("desktopMicLevels");
    if (measure) info.textContent = "Messe ...";
    try {
      const url = measure ? "/api/desktop/mic?measure=1" : "/api/desktop/mic";
      const response = await fetch(url, { cache: "no-store" });
      const data = await response.json();
      if (!data.ok) throw new Error(data.error || "Mikrofon-Liste nicht ladbar");
      const devices = data.devices || [];
      if (select) {
        const current = select.value;
        const names = [...new Set(devices.map((d) => d.name))];
        select.innerHTML = '<option value="">Automatisch (bestes Signal)</option>' +
          names.map((n) => `<option value="${n}">${n}</option>`).join("");
        if (current && names.includes(current)) select.value = current;
      }
      if (levels && measure) {
        const sorted = [...devices].sort((a, b) => (b.peak || 0) - (a.peak || 0));
        levels.innerHTML = sorted.slice(0, 6)
          .map((d) => micLevelRow(d, data.silence_peak || 8)).join("");
        const usable = sorted.filter((d) => (d.peak || 0) >= (data.silence_peak || 8)
          && !d.loopback);
        info.textContent = usable.length
          ? `Signal gefunden: ${usable[0].name}`
          : "Kein Mikrofon mit Signal - bitte anschliessen/entsperren";
      }
    } catch (error) {
      if (info) info.textContent = error.message || "Mikrofon-Liste nicht ladbar";
    }
  }

  function collectSettings() {
    const values = {};
    form.querySelectorAll("[data-key]").forEach((field) => {
      const key = field.dataset.key;
      if (field.type === "checkbox") {
        values[key] = field.checked;
      } else if (field.type === "number") {
        if (field.value.trim() !== "") values[key] = Number(field.value);
      } else if (key === "api_key") {
        // Die Maske ist kein Key: leer senden heisst "gespeicherten behalten"
        // (der Server laesst api_key dann unveraendert).
        let value = field.value;
        if (value === API_KEY_MASK) value = "";
        else if (value.startsWith(API_KEY_MASK)) value = value.slice(API_KEY_MASK.length);
        values[key] = value;
      } else if (key.endsWith("_tier")) {
        // Stufen sind Zahlen: als String gespeichert wuerde die
        // Rechte-Pruefung sie spaeter als Text vergleichen.
        values[key] = Number(field.value);
      } else {
        values[key] = field.value;
      }
    });
    return values;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const info = $("desktopSettingsInfo");
    if (!settingsLoaded) {
      info.textContent = "Einstellungen sind noch nicht geladen - Speichern gesperrt.";
      return;
    }
    info.textContent = "Speichere ...";
    try {
      const payload = collectSettings();
      const response = await fetch("/api/desktop/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settings: payload }),
      });
      const data = await response.json();
      if (!data.ok) throw new Error(data.error || "Speichern fehlgeschlagen");
      // Nach dem Speichern neu laden: die Maske zeigt dann auch beim allerersten
      // Eintragen an, dass der Key wirklich hinterlegt ist.
      await loadSettings();
      info.textContent = payload.api_key
        ? "Gespeichert - API-Key uebernommen."
        : "Gespeichert.";
      await refreshState();
      setTimeout(closePanels, 650);
    } catch (error) {
      info.textContent = error.message || "Speichern fehlgeschlagen";
    }
  });

  $("desktopClearHistory").addEventListener("click", async () => {
    if (!confirm("Chat-Verlauf wirklich löschen?")) return;
    await fetch("/api/desktop/clear", { method: "POST" }).catch(() => {});
    closePanels();
  });

  /* ---------- Ereignisse ---------- */
  window.addEventListener("plasma:mode", toggleMode);
  window.addEventListener("plasma:voice", toggleVoice);
  window.addEventListener("plasma:data", () => openPanel(dataPanel));
  window.addEventListener("plasma:settings", () => {
    openPanel(settingsPanel);
    loadSettings();
    loadMic(false);
  });

  const micTestBtn = $("desktopMicTest");
  if (micTestBtn) micTestBtn.addEventListener("click", () => loadMic(true));
  window.addEventListener("plasma:stop", () => {
    fetch("/api/desktop/stop", { method: "POST" }).catch(() => {});
  });

  /* ---------- Live-Pegel fuer den Kern ---------- */
  let lastLevel = 0;
  async function pollLevel() {
    try {
      const response = await fetch("/api/desktop/level", { cache: "no-store" });
      if (!response.ok) return;
      const data = await response.json();
      // Statuszeile + Mikro-Badge live nachziehen: der 3-s-Poll von
      // /api/desktop/state war fuer "Hey Jarvis" viel zu traege.
      if (typeof window.jarvisVoiceState === "function") {
        window.jarvisVoiceState(
          data.state, data.busy, data.progress, data.progress_text,
        );
      }
      updateMicState(data.state, data.voice_active, data.mic_signal_ok);
      const listening = data.state === "listening";
      document.body.classList.toggle("voice-live", listening);
      if (!listening) {
        // Im Standby sofort auf 0 - kein Nachzucken des alten Pegels.
        lastLevel = 0;
        window.__jarvisLevel = 0;
        return;
      }
      const level = Number(data.level || 0);
      // Sanft abklingen, damit der Kern nicht flackert.
      lastLevel = level > lastLevel ? level : lastLevel * 0.72;
      window.__jarvisLevel = lastLevel;
    } catch (_) {
      window.__jarvisLevel = 0;
    }
  }

  // Maske antippen = Feld leeren, damit ein neuer Key nicht an die Punkte
  // angehaengt wird.
  const apiKeyFieldEl = apiKeyInput();
  if (apiKeyFieldEl) {
    apiKeyFieldEl.addEventListener("focus", () => {
      if (apiKeyFieldEl.value === API_KEY_MASK) apiKeyFieldEl.value = "";
    });
    apiKeyFieldEl.addEventListener("blur", () => {
      if (!apiKeyFieldEl.value.trim() && apiKeyStored) {
        apiKeyFieldEl.value = API_KEY_MASK;
      }
    });
  }

  refreshState();
  stateTimer = setInterval(refreshState, 3000);
  setInterval(pollLevel, 120);
  window.addEventListener("beforeunload", () => {
    if (stateTimer) clearInterval(stateTimer);
  });
})();
