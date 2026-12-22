"use strict";

/* Einstellungen, Local/API und Systemdaten fuer die Tauri-Desktopansicht. */
(() => {
  const params = new URLSearchParams(location.search);
  if (params.get("ui") !== "plasma") return;

  const $ = (id) => document.getElementById(id);
  // Dynamische Texte (Modellname, Mikrofonname) landen in innerHTML:
  // Anfuehrungszeichen oder < im Namen wuerden sonst Markup zerlegen.
  const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (value) => String(value == null ? "" : value)
    .replace(/[&<>"']/g, (ch) => ESC_MAP[ch]);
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
      <div class="desktop-settings-search">
        <input id="desktopSettingsSearch" type="search" placeholder="Einstellung suchen ..." aria-label="Einstellungen durchsuchen" autocomplete="off">
        <span id="desktopSettingsSearchInfo"></span>
      </div>
      <section data-section="ai">
        <h3>KI &amp; API</h3>
        <p class="desktop-hint">Modell, Zugang und Bildanalyse. Gehört nicht zur Stimme.</p>
        <label>Betriebsart
          <select data-key="llm_mode">
            <option value="api">Cloud / API (Internet)</option>
            <option value="local">Lokal (dieser PC)</option>
          </select>
        </label>
        <div class="desktop-form-row">
          <label>Modell <input data-key="model_name" type="text"></label>
          <label>API-Key <input data-key="api_key" type="password" placeholder="gespeichert"></label>
        </div>
        <div class="desktop-extra-fields" data-extra="ai"></div>
      </section>
      <section data-section="local">
        <h3>LOKALES MODELL</h3>
        <p class="desktop-hint">Nur aktiv, wenn die Betriebsart auf „Lokal (dieser PC)“ steht.</p>
        <div class="desktop-extra-fields" data-extra="local"></div>
      </section>
      <section data-section="voice">
        <h3>STIMME &amp; VORLESEN</h3>
        <p class="desktop-hint">Nur Sprachausgabe (TTS): Stimme, Tempo, Tonhöhe und Wärme.</p>
        <div class="desktop-voice-row">
          <label class="desktop-voice-main">Stimme
            <select id="desktopVoiceChoice" aria-label="Stimme wählen"></select>
          </label>
          <label>Klang-Preset
            <select id="desktopVoicePreset">
              <option value="jarvis">Jarvis – warm &amp; tief</option>
              <option value="neutral">Klar &amp; neutral</option>
              <option value="soft">Sanft &amp; ruhig</option>
              <option value="deep">Tief &amp; dunkel</option>
              <option value="fast">Schnell &amp; direkt</option>
              <option value="custom">Eigene Werte</option>
            </select>
          </label>
        </div>
        <div class="desktop-form-row">
          <label>Tempo
            <select data-key="tts_rate">
              <option value="150">Sehr langsam (150)</option>
              <option value="165">Ruhig (165)</option>
              <option value="170">Bedacht (170)</option>
              <option value="185">Normal (185)</option>
              <option value="200">Zügig (200)</option>
              <option value="205">Schnell (205)</option>
              <option value="215">Sehr schnell (215)</option>
            </select>
          </label>
          <label>Tonhöhe
            <select data-key="tts_pitch">
              <option value="-4">Sehr tief (-4)</option>
              <option value="-3">Tief (-3)</option>
              <option value="-2">Warm tief (-2)</option>
              <option value="-1">Etwas tief (-1)</option>
              <option value="0">Normal (0)</option>
              <option value="1">Etwas hoch (1)</option>
              <option value="2">Hoch (2)</option>
              <option value="3">Sehr hoch (3)</option>
            </select>
          </label>
          <label>Wärme
            <select data-key="tts_warmth">
              <option value="0">Neutral (0)</option>
              <option value="25">Leicht (25)</option>
              <option value="35">Dezent (35)</option>
              <option value="40">Sanft (40)</option>
              <option value="50">Mittel (50)</option>
              <option value="70">Warm (70)</option>
              <option value="80">Sehr warm (80)</option>
              <option value="85">Weich (85)</option>
              <option value="100">Maximal (100)</option>
            </select>
          </label>
          <label>Lautstärke
            <select data-key="tts_volume">
              <option value="0.5">50 %</option>
              <option value="0.7">70 %</option>
              <option value="0.85">85 %</option>
              <option value="0.9">90 %</option>
              <option value="1">100 %</option>
            </select>
          </label>
        </div>
        <input type="hidden" data-key="tts_engine">
        <input type="hidden" data-key="tts_edge_voice">
        <input type="hidden" data-key="piper_voice">
        <input type="hidden" data-key="kokoro_voice">
        <div class="desktop-voice-test">
          <button type="button" id="desktopVoiceTest">Stimme testen</button>
          <span id="desktopVoiceTestInfo" class="desktop-mic-info">–</span>
        </div>
        <label class="desktop-check"><input data-key="tts_enabled" type="checkbox"> Vorlesen aktiv</label>
        <label class="desktop-check"><input data-key="tts_stream" type="checkbox"> Sätze direkt vorlesen</label>
        <div class="desktop-extra-fields" data-extra="voice"></div>
      </section>
      <section data-section="stt">
        <h3>SPRACHERKENNUNG &amp; MIKROFON</h3>
        <div class="desktop-form-row">
          <label>Spracherkennung
            <select data-key="stt_engine">
              <option value="auto">Automatisch</option>
              <option value="local">Lokal (Whisper)</option>
              <option value="gemini">Gemini (Cloud)</option>
            </select>
          </label>
          <label>Mikrofon
            <select data-key="mic_device_name" id="desktopMicSelect">
              <option value="">Automatisch (bestes Signal)</option>
            </select>
          </label>
        </div>
        <label class="desktop-check"><input data-key="wake_word_enabled" type="checkbox"> Wake-Word aktiv</label>
        <label class="desktop-check"><input data-key="auto_listen_on_start" type="checkbox"> Sprachsteuerung beim Start aktiv</label>
        <label class="desktop-check"><input data-key="barge_in_enabled" type="checkbox"> Dazwischenreden erlauben</label>
        <div class="desktop-mic-test">
          <button type="button" id="desktopMicTest">Mikrofon testen</button>
          <span id="desktopMicInfo" class="desktop-mic-info">–</span>
        </div>
        <div id="desktopMicLevels" class="desktop-mic-levels"></div>
        <div class="desktop-extra-fields" data-extra="stt"></div>
      </section>
      <section data-section="calls">
        <h3>ANRUFE</h3>
        <label class="desktop-check"><input data-key="call_auto_enabled" type="checkbox"> Jarvis darf mich bei Problemen auf dem Handy anrufen</label>
        <label class="desktop-check"><input data-key="call_auto_silent" type="checkbox"> Anruf lautlos (nur Anzeige, kein Klingelton)</label>
        <label>Mindestabstand zwischen Anrufen
          <select data-key="call_auto_cooldown_minutes">
            <option value="0">Kein Abstand</option>
            <option value="5">5 Minuten</option>
            <option value="15">15 Minuten</option>
            <option value="30">30 Minuten</option>
            <option value="60">1 Stunde</option>
            <option value="120">2 Stunden</option>
          </select>
        </label>
        <p class="desktop-hint">Eingehende Anrufe klingeln, solange die Jarvis-App auf dem Handy geöffnet ist.</p>
        <div class="desktop-extra-fields" data-extra="calls"></div>
      </section>
      <section data-section="remote">
        <h3>HANDY, STANDORT &amp; FERNZUGRIFF</h3>
        <p class="desktop-hint">Berechtigungen für Standort, Kamera und Mikrofon vergibst du direkt in der Jarvis-App auf dem Handy über das Schild-Symbol „Berechtigungen“.</p>
        <div class="desktop-form-row">
          <label>Jarvis-Rechte (alle Quellen)
            <select data-key="permission_max_tier">
              <option value="1">1 – nur lesen</option>
              <option value="2">2 – ändern</option>
              <option value="3">3 – alles (volle Rechte, Standard)</option>
            </select>
          </label>
          <label>Fernzugriff App/Handy (Rechte)
            <select data-key="remote_web_max_tier">
              <option value="1">1 – nur lesen</option>
              <option value="2">2 – ändern</option>
              <option value="3">3 – alles (volle Rechte, Standard)</option>
            </select>
          </label>
        </div>
        <p class="desktop-hint">„Jarvis-Rechte“ gilt als harte Obergrenze für alle Quellen (PC, Anruf, Handy/Web, Telegram, Satellit); eine Bestätigung hebt sie nicht auf. Die Fernzugriff-Stufen begrenzen Handy/Web, Telegram und Satellit zusätzlich. Bei „Vor Aktionen nachfragen“ an fragt Jarvis vor erlaubten Stufe-2/3-Aktionen nach; aus = erlaubte Aktionen ohne Rückfrage.</p>
        <div class="desktop-extra-fields" data-extra="remote"></div>
      </section>
      <section data-section="security">
        <h3>SICHERHEIT &amp; BESTÄTIGUNGEN</h3>
        <label class="desktop-check"><input data-key="require_confirmation" type="checkbox"> Vor Aktionen nachfragen (aus = alles ohne Rückfrage)</label>
        <div class="desktop-extra-fields" data-extra="security"></div>
      </section>
      <section data-section="display">
        <h3>BILDSCHIRM &amp; DARSTELLUNG</h3>
        <div class="desktop-extra-fields" data-extra="display"></div>
      </section>
      <section data-section="system">
        <h3>SYSTEM, START &amp; ÜBERWACHUNG</h3>
        <label class="desktop-check"><input data-key="autostart" type="checkbox"> Beim Anmelden automatisch starten</label>
        <label class="desktop-check"><input data-key="allow_downloads" type="checkbox"> Automatische Downloads erlauben</label>
        <div class="desktop-extra-fields" data-extra="system"></div>
      </section>
      <details id="desktopAdvancedSection" class="desktop-advanced">
        <summary>Weitere Einstellungen</summary>
        <div id="desktopAdvancedFields" class="desktop-advanced-fields"></div>
      </details>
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
      // Der Schalter zeigt den DAUERBETRIEB. Eine kurze Einzelaufnahme
      // (Mikrofonknopf) darf das Icon nicht dauerhaft "an" lassen.
      voiceActive = Boolean(
        data.voice_continuous !== undefined
          ? data.voice_continuous
          : data.voice_active
      );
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

  let micBadgeKey = "";
  let micBadgeTitle = null;
  function updateMicState(state, active, signalOk) {
    const badge = $("heroMic");
    if (!badge) return;
    let text;
    let cls;
    if (!active) {
      text = "STIMME \u00b7 AUS";
      cls = "hero-mic unknown";
    } else if (state === "listening") {
      text = "MIKRO \u00b7 H\u00d6RT ZU";
      cls = "hero-mic";
    } else if (state === "transcribing") {
      text = "MIKRO \u00b7 VERSTEHE ...";
      cls = "hero-mic";
    } else if (signalOk) {
      text = "MIKRO \u00b7 BEREIT";
      cls = "hero-mic";
    } else {
      text = "MIKRO \u00b7 KEIN SIGNAL";
      cls = "hero-mic dead";
    }
    // Nur schreiben, wenn sich wirklich etwas aendert (kein DOM-Flackern).
    const key = text + "\n" + cls;
    if (key === micBadgeKey) return;
    micBadgeKey = key;
    badge.textContent = text;
    badge.className = cls;
  }

  /* Mikrofon-Status direkt unter dem Hero-Status anzeigen. */
  function updateMicBadge(data) {
    const badge = $("heroMic");
    if (!badge) return;
    const mic = data.mic || {};
    const label = mic.label || "";
    const title = label
      ? `Mikrofon: ${label}`
      : "Kein Mikrofon erkannt";
    if (title !== micBadgeTitle) {
      micBadgeTitle = title;
      badge.title = title;
    }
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
    if (!next) {
      // Ausschalten ist eine bewusste Entscheidung - nicht per Fehlklick.
      const sure = window.confirm(
        "Sprachsteuerung ausschalten? Jarvis hoert dann nicht mehr auf \u201eHey Jarvis\u201c."
      );
      if (!sure) {
        await refreshState();
        return;
      }
    }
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
    return `<div class="desktop-stat"><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`;
  }

  async function loadData() {
    if (document.hidden) return;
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
  // Feldzugriff ueber Map statt querySelector bei jedem Zugriff.
  let fieldMap = null;
  function rebuildFieldMap() {
    fieldMap = new Map();
    form.querySelectorAll("[data-key]").forEach((field) => {
      fieldMap.set(field.dataset.key, field);
    });
  }
  function fieldEl(key) {
    if (!fieldMap) rebuildFieldMap();
    return fieldMap.get(key) || null;
  }
  const fieldValue = (key) => {
    const field = fieldEl(key);
    return field ? String(field.value || "") : "";
  };

  function setField(key, value) {
    const field = fieldEl(key);
    if (!field) return;
    if (field.type === "checkbox") {
      field.checked = Boolean(value);
      return;
    }
    const text = value == null ? "" : String(value);
    if (field.tagName === "SELECT" && text !== ""
        && !Array.from(field.options).some((option) => option.value === text)) {
      const extra = document.createElement("option");
      extra.value = text;
      extra.textContent = text;
      field.appendChild(extra);
    }
    field.value = text;
  }

  function prettyKey(key) {
    return key.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
  }


  const PRETTY_LABELS = {
    api_key: "API-Key",
    api_base_url: "API-Basis-URL",
    vision_model: "Vision-Modell (Bildanalyse)",
    temperature: "Temperatur (Kreativität)",
    max_tokens: "Max. Antwortlänge (Tokens)",
    max_tool_steps: "Max. Werkzeugschritte",
    request_timeout: "Zeitlimit Anfrage (Sekunden)",
    reasoning_effort: "Denkaufwand",
    stream_enabled: "Antwort streamen",
    show_reasoning: "Denkprozess anzeigen",
    tool_filter_enabled: "Werkzeugauswahl filtern",
    model_fallbacks: "Ersatzmodelle",
    local_model_file: "Lokales Modell (Datei)",
    local_models_dir: "Modell-Ordner",
    local_runtime_dir: "Runtime-Ordner",
    local_port: "Lokaler Server-Port",
    local_ctx: "Kontextgröße (Tokens)",
    local_gpu_layers: "GPU-Schichten",
    local_threads: "CPU-Threads",
    local_idle_minutes: "Modell nach Leerlauf entladen (Minuten)",
    local_thinking: "Denkmodus aktiv",
    local_reasoning_budget: "Denk-Budget (Tokens)",
    local_gaming_guard: "Während Spielen pausieren",
    local_vision_model_file: "Lokales Bildmodell (Datei)",
    local_vision_ctx: "Kontextgröße Bildmodell (Tokens)",
    local_vision_port: "Bildmodell-Server-Port",
    local_vision_idle_minutes: "Bildmodell nach Leerlauf entladen (Minuten)",
    dynamic_bar_hide_when_idle: "Dynamische Leiste im Leerlauf ausblenden",
    dynamic_bar_idle_timeout_seconds: "Leerlauf-Zeit bis Ausblenden (Sekunden)",
    satellite_host: "Satellit-Server-Adresse",
    satellite_port: "Satellit-Port",
    satellite_suppress_local_tts: "Lokale Sprachausgabe beim Satellit stumm",
    satellite_tts: "Vorlesen über Satellit",
    telegram_allowed_user_ids: "Erlaubte Telegram-Nutzer-IDs",
    whisper_compute: "Whisper-Rechenart",
    search_max_results: "Max. Suchergebnisse",
    search_max_seconds: "Max. Suchdauer (Sekunden)",
    tts_voice_id: "Stimm-ID",
    web_tts: "Vorlesen im Browser",
    ack_sound_path: "Bestätigungston (Datei)",
    stt_model: "Spracherkennungs-Modell",
    stt_language: "Sprache der Spracherkennung",
    mic_device_index: "Mikrofon-Geräteindex",
    wake_word: "Wake-Word",
    wake_threshold: "Wake-Word-Schwelle",
    silence_after_speech: "Stille nach Sprache (Sekunden)",
    whisper_model: "Whisper-Modell",
    whisper_device: "Whisper-Gerät (CPU/GPU)",
    permission_max_tier: "Jarvis-Rechte – alle Quellen (Stufe 1–3)",
    remote_web_max_tier: "Fernzugriff App/Handy (Stufe 1–3)",
    remote_telegram_max_tier: "Fernzugriff Telegram (Stufe 1–3)",
    remote_satellite_max_tier: "Fernzugriff Satellit (Stufe 1–3)",
    web_enabled: "Web-Oberfläche aktiv",
    web_port: "Web-Port",
    web_https: "HTTPS aktiv",
    web_cert_san: "Zertifikat-Adressen (SAN)",
    web_wol_hosts: "Wake-on-LAN-Ziele",
    telegram_enabled: "Telegram aktiv",
    telegram_token: "Telegram-Token",
    telegram_chat_id: "Telegram-Chat-ID",
    satellite_enabled: "Satellit aktiv",
    confirm_timeout: "Rückfrage-Zeitlimit (Sekunden)",
    widget_mode: "Widget-Modus",
    hud_enabled: "HUD aktiv",
    window_opacity: "Fenster-Deckkraft",
    idle_animation: "Leerlauf-Animation",
    ocr_language: "OCR-Sprache",
    dynamic_bar_enabled: "Dynamische Leiste aktiv",
    dynamic_bar_color: "Farbe der dynamischen Leiste",
    server_host: "Server-Adresse",
    server_port: "Server-Port",
    search_provider: "Suchanbieter",
    search_api_key: "Such-API-Key",
    resource_watch_enabled: "Ressourcen-Überwachung aktiv",
    resource_watch_interval: "Überwachungs-Intervall (Sekunden)",
    ram_warn_percent: "RAM-Warnung ab (%)",
    gpu_warn_temp: "GPU-Warnung ab (°C)",
    shutdown_delay_min: "Herunterfahren-Verzögerung (Minuten)",
    history_limit: "Verlaufslimit",
    language: "Sprache",
  };

  const GROUP_RULES = [
    { group: "local", prefixes: ["local_"] },
    { group: "calls", prefixes: ["call_"] },
    { group: "voice", prefixes: ["tts_", "voice_"], keys: ["web_tts", "ack_sound_path"] },
    { group: "stt", prefixes: ["stt_", "mic_", "whisper_", "wake_", "silence_", "barge_in", "auto_listen"] },
    { group: "remote", prefixes: ["remote_", "web_", "telegram_", "satellite_", "phone_", "location_"] },
    { group: "security", prefixes: ["confirm_", "security_", "permission_"], keys: ["require_confirmation", "confirm_timeout"] },
    { group: "display", prefixes: ["widget_", "hud_", "dynamic_bar_", "idle_", "window_", "ocr_", "theme_", "ui_"], keys: ["window_opacity", "show_reasoning"] },
    { group: "system", prefixes: ["server_", "search_", "resource_watch_", "ram_", "gpu_", "shutdown_", "history_", "log_", "debug_", "update_", "startup_"], keys: ["autostart", "allow_downloads", "language"] },
    { group: "ai", prefixes: ["llm_", "api_", "model_", "vision_", "max_", "reasoning_", "stream_", "tool_filter", "temperature", "request_", "openai_", "gemini_", "groq_", "cloud_"], keys: ["api_base_url", "vision_model", "temperature", "max_tokens", "max_tool_steps", "request_timeout", "reasoning_effort", "stream_enabled", "tool_filter_enabled", "model_fallbacks"] },
  ];

  function groupForKey(key) {
    const name = String(key || "");
    for (const rule of GROUP_RULES) {
      if ((rule.keys || []).includes(name)) return rule.group;
      if ((rule.prefixes || []).some((prefix) => name.startsWith(prefix))) return rule.group;
    }
    return "advanced";
  }

  function addAdvancedField(key, value, group) {
    const label = document.createElement("label");
    if (typeof value === "boolean") label.className = "desktop-check";
    const text = document.createElement("span");
    text.textContent = PRETTY_LABELS[key] || prettyKey(key);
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
    let target = null;
    if (group && group !== "advanced") {
      target = form.querySelector(`[data-extra="${group}"]`);
    }
    (target || $("desktopAdvancedFields")).appendChild(label);
    if (target) {
      target.hidden = false;
      const section = target.closest("section");
      if (section) section.classList.remove("desktop-section-empty");
    }
  }

  /* ---------- Stimme, Presets, Suche ---------- */
  const VOICE_PRESETS = {
    jarvis: { pitch: -2, rate: 185, warmth: 70, volume: 0.9 },
    neutral: { pitch: 0, rate: 185, warmth: 40, volume: 0.9 },
    soft: { pitch: 1, rate: 170, warmth: 85, volume: 0.85 },
    deep: { pitch: -4, rate: 165, warmth: 80, volume: 0.9 },
    fast: { pitch: 0, rate: 205, warmth: 35, volume: 1.0 },
  };
  let voiceCatalog = null;

  async function loadVoiceCatalog() {
    try {
      const response = await fetch("/api/tts/voice", { cache: "no-store" });
      const data = await response.json();
      if (data && data.ok) voiceCatalog = data;
    } catch (_) { /* aktuelle Werte bleiben waehlbar */ }
    populateVoiceChoice(voiceCatalog);
  }

  function populateVoiceChoice(catalog) {
    const select = $("desktopVoiceChoice");
    if (!select) return;
    const data = catalog || {};
    const engine = String(fieldValue("tts_engine") || "edge").toLowerCase();
    const current = engine === "edge" ? fieldValue("tts_edge_voice")
      : engine === "piper" ? fieldValue("piper_voice")
      : engine === "kokoro" ? fieldValue("kokoro_voice") : "";
    select.innerHTML = "";
    const addGroup = (label, entries) => {
      if (!entries.length) return;
      const group = document.createElement("optgroup");
      group.label = label;
      entries.forEach((entry) => {
        const option = document.createElement("option");
        option.value = entry.value;
        option.textContent = entry.label;
        group.appendChild(option);
      });
      select.appendChild(group);
    };
    addGroup("Edge TTS (Internet) – natürlich", (data.edge_voices || []).map((v) => ({
      value: `edge|${v.id}`, label: v.label || v.id,
    })));
    const piperEntries = (data.piper_catalog && data.piper_catalog.length
      ? data.piper_catalog
      : (data.piper_voices || []).map((id) => ({ id: id, label: id, installed: true })))
      .map((v) => ({
        value: `piper|${v.id}`,
        label: `${v.label || v.id}${v.installed === false ? " (wird bei Bedarf geladen)" : ""}`,
      }));
    addGroup("Piper (lokal)", piperEntries);
    addGroup(data.kokoro_available === false ? "Kokoro (nicht installiert)" : "Kokoro (lokal)",
      (data.kokoro_voices || []).map((v) => ({
        value: `kokoro|${v.id}`,
        label: `${v.label || v.id}${data.kokoro_available === false ? " (nicht installiert)" : ""}`,
      })));
    if (/Win/i.test(navigator.platform || "")) {
      addGroup("Windows SAPI", [{ value: "sapi|", label: "Windows-Standardstimme" }]);
    }
    const wanted = `${engine}|${current}`;
    if (!Array.from(select.options).some((option) => option.value === wanted)) {
      const fallback = document.createElement("option");
      fallback.value = wanted;
      fallback.textContent = `${engine}: ${current || "Standard"}`;
      select.appendChild(fallback);
    }
    select.value = wanted;
  }

  function syncVoiceFields() {
    const select = $("desktopVoiceChoice");
    if (!select || !select.value) return;
    const parts = select.value.split("|");
    const engine = parts.shift();
    const voice = parts.join("|");
    setField("tts_engine", engine);
    if (engine === "edge") setField("tts_edge_voice", voice);
    else if (engine === "piper") setField("piper_voice", voice);
    else if (engine === "kokoro") setField("kokoro_voice", voice);
  }

  function syncPresetSelection() {
    const preset = $("desktopVoicePreset");
    if (!preset) return;
    const pitch = Number(fieldValue("tts_pitch"));
    const rate = Number(fieldValue("tts_rate"));
    const warmth = Number(fieldValue("tts_warmth"));
    const volume = Number(fieldValue("tts_volume"));
    let match = "custom";
    Object.entries(VOICE_PRESETS).forEach(([name, values]) => {
      if (values.pitch === pitch && values.rate === rate
          && values.warmth === warmth && Math.abs(values.volume - volume) < 0.001) {
        match = name;
      }
    });
    preset.value = match;
  }

  function applyVoicePreset(name) {
    const values = VOICE_PRESETS[name];
    if (!values) return;
    setField("tts_rate", values.rate);
    setField("tts_pitch", values.pitch);
    setField("tts_warmth", values.warmth);
    setField("tts_volume", values.volume);
    syncPresetSelection();
  }

  /* Suchindex: Texte einmal aufbereiten statt bei jedem Tastendruck alle
     Labels neu zu lesen (das war bei ~200 Feldern spuerbar zaeh). */
  let filterModel = null;
  let filterRaf = 0;

  function rebuildFilterModel() {
    filterModel = { sections: [], advanced: null };
    form.querySelectorAll("section").forEach((section) => {
      const titleEl = section.querySelector("h3");
      const entry = {
        section: section,
        title: (titleEl ? titleEl.textContent : "").toLowerCase(),
        labels: [],
      };
      section.querySelectorAll("label").forEach((label) => {
        entry.labels.push({
          label: label,
          text: (label.textContent || "").toLowerCase(),
        });
      });
      filterModel.sections.push(entry);
    });
    const advanced = $("desktopAdvancedSection");
    if (advanced) {
      const summary = advanced.querySelector("summary");
      const entry = {
        section: advanced,
        title: (summary ? summary.textContent : "").toLowerCase(),
        labels: [],
      };
      advanced.querySelectorAll("label").forEach((label) => {
        entry.labels.push({
          label: label,
          text: (label.textContent || "").toLowerCase(),
        });
      });
      filterModel.advanced = entry;
    }
  }

  function filterSettings() {
    if (!filterModel) rebuildFilterModel();
    const input = $("desktopSettingsSearch");
    const count = $("desktopSettingsSearchInfo");
    const query = (input && input.value ? input.value : "").trim().toLowerCase();
    let total = 0;
    filterModel.sections.forEach((entry) => {
      const titleMatch = Boolean(query) && entry.title.includes(query);
      let shown = 0;
      entry.labels.forEach((item) => {
        const hit = !query || titleMatch || item.text.includes(query);
        if (item.label.hidden === hit) item.label.hidden = !hit;
        if (hit) shown += 1;
      });
      const hideSection = Boolean(query) && shown === 0;
      if (entry.section.hidden !== hideSection) entry.section.hidden = hideSection;
      total += shown;
    });
    const adv = filterModel.advanced;
    if (adv) {
      const titleMatch = Boolean(query) && adv.title.includes(query);
      let shown = 0;
      adv.labels.forEach((item) => {
        const hit = !query || titleMatch || item.text.includes(query);
        if (item.label.hidden === hit) item.label.hidden = !hit;
        if (hit) shown += 1;
      });
      const hideAdv = adv.labels.length === 0 || (Boolean(query) && shown === 0);
      if (adv.section.hidden !== hideAdv) adv.section.hidden = hideAdv;
      const openAdv = Boolean(query) && shown > 0;
      if (adv.section.open !== openAdv) adv.section.open = openAdv;
      total += shown;
    }
    if (count) count.textContent = query ? `${total} Treffer` : "";
  }

  // Tippen buendeln: hoechstens ein Filterlauf pro Frame.
  function scheduleFilter() {
    if (filterRaf) return;
    filterRaf = requestAnimationFrame(() => {
      filterRaf = 0;
      filterSettings();
    });
  }

  const searchInput = $("desktopSettingsSearch");
  if (searchInput) searchInput.addEventListener("input", scheduleFilter);
  const voiceChoiceInput = $("desktopVoiceChoice");
  if (voiceChoiceInput) voiceChoiceInput.addEventListener("change", syncVoiceFields);
  const presetInput = $("desktopVoicePreset");
  if (presetInput) {
    presetInput.addEventListener("change", () => {
      if (presetInput.value !== "custom") applyVoicePreset(presetInput.value);
    });
  }
  ["tts_rate", "tts_pitch", "tts_warmth", "tts_volume"].forEach((key) => {
    const field = form.querySelector(`[data-key="${key}"]`);
    if (!field) return;
    field.addEventListener("change", () => {
      const preset = $("desktopVoicePreset");
      if (preset) preset.value = "custom";
    });
  });
  const voiceTestBtn = $("desktopVoiceTest");
  if (voiceTestBtn) {
    voiceTestBtn.addEventListener("click", async () => {
      syncVoiceFields();
      const info = $("desktopVoiceTestInfo");
      if (info) info.textContent = "Erzeuge Hörprobe ...";
      const body = {
        engine: fieldValue("tts_engine") || "edge",
        edge_voice: fieldValue("tts_edge_voice"),
        piper_voice: fieldValue("piper_voice"),
        kokoro_voice: fieldValue("kokoro_voice"),
        pitch: Number(fieldValue("tts_pitch") || 0),
        warmth: Number(fieldValue("tts_warmth") || 0),
        rate: Number(fieldValue("tts_rate") || 185),
        text: "Hallo, ich bin Jarvis. So klinge ich.",
      };
      try {
        const response = await fetch("/api/tts/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        });
        const data = await response.json();
        if (!response.ok || !data.ok) throw new Error(data.error || "Hörprobe fehlgeschlagen");
        new Audio(data.url).play().catch(() => {});
        if (info) info.textContent = "Hörprobe läuft.";
      } catch (error) {
        if (info) info.textContent = error.message || "Hörprobe fehlgeschlagen";
      }
    });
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
        addAdvancedField(key, value, groupForKey(key));
        known.add(key);
      });
      // Leere Zusatzbereiche und Sektionen ohne Felder ausblenden.
      form.querySelectorAll(".desktop-extra-fields").forEach((box) => {
        box.hidden = box.children.length === 0;
      });
      form.querySelectorAll("section").forEach((section) => {
        const hasFields = Boolean(section.querySelector("label"));
        section.classList.toggle("desktop-section-empty", !hasFields);
      });
      const advSection = $("desktopAdvancedSection");
      if (advSection) {
        advSection.hidden = advSection.querySelectorAll("label").length === 0;
      }
      fieldMap = null;
      filterModel = null;
      Object.entries(settings).forEach(([key, value]) => setField(key, value));
      await loadVoiceCatalog();
      syncPresetSelection();
      filterSettings();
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
      title="${esc(name)}"><span>${esc(name)}</span>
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
          names.map((n) => `<option value="${esc(n)}">${esc(n)}</option>`).join("");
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
    syncVoiceFields();
    const values = {};
    const numericSelects = new Set([
      "tts_rate", "tts_pitch", "tts_warmth", "tts_volume",
      "call_auto_cooldown_minutes",
    ]);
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
      } else if (field.tagName === "SELECT" && numericSelects.has(key)) {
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
  let levelPollBusy = false;
  let levelFails = 0;

  // Zuhoer-Anzeige sicher abschalten (Server weg oder keine Antwort).
  function showIdle() {
    document.body.classList.remove("voice-live");
    lastLevel = 0;
    window.__jarvisLevel = 0;
    if (typeof window.jarvisVoiceState === "function") {
      window.jarvisVoiceState("off", false, 0, "");
    }
  }

  async function pollLevel() {
    // Kein Ueberholen: bei 120 ms Takt kann eine alte Antwort sonst NACH
    // einer neuen eintreffen und die Anzeige wieder auf "hoert zu" setzen.
    // Minimiertes Fenster: kein 8-mal-pro-Sekunde-Polling gegen den Kern.
    if (levelPollBusy || document.hidden) return;
    levelPollBusy = true;
    try {
      const response = await fetch("/api/desktop/level", { cache: "no-store" });
      // Vorher stand hier "if (!response.ok) return;" - damit blieb bei einem
      // Fehler der letzte Zustand ("HOERT ZU") fuer immer stehen.
      if (!response.ok) throw new Error("Status " + response.status);
      const data = await response.json();
      levelFails = 0;
      // Statuszeile + Mikro-Badge live nachziehen: der 3-s-Poll von
      // /api/desktop/state war fuer "Hey Jarvis" viel zu traege.
      if (typeof window.jarvisVoiceState === "function") {
        window.jarvisVoiceState(
          data.state, data.busy, data.progress, data.progress_text,
        );
      }
      updateMicState(data.state, data.voice_active, data.mic_signal_ok);
      // Zuhoeren nur, wenn der Server es meldet UND die Sprachsteuerung
      // wirklich laeuft. Sonst bleibt die Anzeige nach einem Absturz haengen.
      const listening = data.state === "listening" && data.voice_active !== false;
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
      // Zwei Fehlversuche in Folge (~0,25 s): Anzeige freigeben.
      levelFails += 1;
      lastLevel = 0;
      window.__jarvisLevel = 0;
      if (levelFails >= 2) {
        showIdle();
      } else {
        document.body.classList.remove("voice-live");
      }
    } finally {
      levelPollBusy = false;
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

  // Desktop-Mikrofon: der Python-Kern nimmt auf (dieselbe VAD wie das
  // Wake-Gate). Nur die Plasma-/Tauri-Ansicht; das Handy behaelt den
  // Browser-Recorder aus app.js.
  if (voiceBtn) {
    document.addEventListener("click", (event) => {
      const target = event.target && event.target.closest
        ? event.target.closest("#micBtn")
        : null;
      if (!target) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      fetch("/api/desktop/listen", { method: "POST" }).catch(() => {});
    }, true);
  }

  refreshState();
  stateTimer = setInterval(() => {
    if (!document.hidden) refreshState();
  }, 3000);
  setInterval(pollLevel, 120);
  window.addEventListener("beforeunload", () => {
    if (stateTimer) clearInterval(stateTimer);
  });
})();
