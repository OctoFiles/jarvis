"""Einstellungen-Dialog (Sprachmodell, STT, TTS, Sicherheit, Allgemein)."""
from __future__ import annotations

import threading
from dataclasses import replace
from typing import List, Tuple

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from jarvis.ai.local_server import find_models, get_local_server
from jarvis.ai.lm_studio_client import LMStudioClient
from jarvis.config.settings import Settings, normalize_api_base
from jarvis.gui import icons
from jarvis.gui.theme import (
    C_ERR,
    C_OK,
    C_TEXT_DIM,
    C_WARN,
    GAP_LG,
    GAP_MD,
    GAP_SM,
)
from jarvis.tts.piper_voice import PIPER_VOICES
from jarvis.tts.edge_tts import EDGE_VOICES
from jarvis.tts.kokoro_tts import KOKORO_VOICES
from jarvis.utils.logger import log

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"]
WHISPER_DEVICES = ["cpu", "auto", "cuda"]
WHISPER_COMPUTE = ["int8", "float32", "int8_float16", "float16", "int8_float32"]
LANGUAGES = [("de", "Deutsch"), ("en", "English"), ("auto", "Automatisch")]
OCR_LANGUAGES = [("deu+eng", "Deutsch + Englisch"), ("deu", "Deutsch"), ("eng", "Englisch")]


class _DialogWorker(QObject):
    finished = Signal(str, object)

    def __init__(self, kind: str, client: LMStudioClient) -> None:
        super().__init__()
        self._kind = kind
        self._client = client

    def run(self) -> None:
        try:
            if self._kind == "test":
                result = self._client.check_connection()
            else:
                try:
                    result = self._client.list_models()
                except Exception as exc:
                    result = exc
        except Exception as exc:
            result = exc
        self.finished.emit(self._kind, result)


class _WheelGuard(QObject):
    """Mausrad ueber Feldern aendert keine Einstellungen mehr.

    Qt-Standard: Scrollen ueber einer QComboBox/QSpinBox/QSlider veraendert
    sofort den Wert - beim Durchblaettern der Einstellungen hat man so
    versehentlich Ports, Temperaturen und Stimmen verstellt.

    Der Filter haengt an der QApplication statt an einzelnen Widgets: damit
    werden auch Felder erfasst, die erst spaeter entstehen (Modell- und
    Stimmlisten werden nachgeladen). Das Rad wird immer an die Scrollflaeche
    weitergegeben - auch ueber einem Feld mit Fokus, denn genau dort ging
    das versehentliche Verstellen vorher weiter. Werte aendert man ueber
    Klick/Pfeile/Tastatur.
    """

    _TYPES = (QComboBox, QAbstractSpinBox, QSlider)

    def __init__(self, dialog: QDialog, area: QScrollArea) -> None:
        super().__init__(dialog)
        self._dialog = dialog
        self._area = area
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def _target(self, obj) -> QWidget | None:
        """Feld im Dialog, ueber dem das Rad gedreht wurde (sonst None)."""
        widget = obj if isinstance(obj, QWidget) else None
        found = None
        while widget is not None:
            # Auswahllisten (offenes Dropdown) sollen normal scrollen.
            if isinstance(widget, QAbstractItemView):
                return None
            if isinstance(widget, self._TYPES):
                found = widget
            if widget is self._dialog:
                return found
            widget = widget.parentWidget()
        return None

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() != QEvent.Wheel:
            return False
        try:
            if not self._dialog.isVisible():
                return False
            if self._target(obj) is None:
                return False
            bar = self._area.verticalScrollBar()
            if bar is not None:
                delta = event.angleDelta().y()
                if not delta:
                    delta = event.pixelDelta().y() * 8
                # Ein Rastschritt (120) entspricht drei Zeilen.
                step = max(1, int(bar.singleStep())) * 3
                bar.setValue(bar.value() - int(step * (delta / 120.0)))
        except RuntimeError:  # Widget schon abgebaut
            return False
        return True


class SettingsDialog(QDialog):
    # Statusmeldung aus dem Hintergrund-Thread (Server starten/beenden).
    local_state = Signal(str)

    def __init__(self, settings: Settings, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Einstellungen")
        # Breite richtet sich nach dem breitesten Inhalt (Cloud-URL plus
        # Port, Preset-Knoepfe). Zu schmal laufen die Felder sonst aus dem
        # Dialog heraus.
        self.setMinimumWidth(840)
        self.setMinimumHeight(500)
        self.setMaximumHeight(780)
        self._source = settings
        self._draft: Settings = replace(settings)
        self._worker = None
        self.local_state.connect(self._on_local_state)

        root = QVBoxLayout(self)
        root.setContentsMargins(GAP_LG, GAP_LG, GAP_LG, GAP_MD)
        root.setSpacing(GAP_MD)

        # Kurze Kopfzeile: was macht dieses Fenster, und wie speichert man?
        intro = QVBoxLayout()
        intro.setSpacing(2)
        intro_title = QLabel("Einstellungen")
        intro_title.setObjectName("dialogTitle")
        intro_sub = QLabel(
            "Alles laeuft lokal auf diesem Rechner. Aenderungen greifen meist "
            "sofort; Whisper- und Stimmwechsel uebernehmen beim Beenden der "
            "Sprachsteuerung.")
        intro_sub.setObjectName("dialogSubtitle")
        intro_sub.setWordWrap(True)
        intro.addWidget(intro_title)
        intro.addWidget(intro_sub)
        root.addLayout(intro)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 0, GAP_SM, 0)
        content_layout.setSpacing(GAP_MD)

        content_layout.addWidget(self._build_lm_group())
        row = QHBoxLayout()
        stt_group = self._build_stt_group()
        tts_group = self._build_tts_group()
        row.addWidget(stt_group, 1)
        row.addWidget(tts_group, 1)
        content_layout.addLayout(row)
        content_layout.addWidget(self._build_general_group())
        content_layout.addWidget(self._build_perf_group())
        content_layout.addStretch(1)

        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        # Fusszeile: links ein Hinweis, rechts die Aktionen.
        footer = QHBoxLayout()
        footer.setSpacing(GAP_SM)
        hint = QLabel("Esc schliesst ohne Aenderung")
        hint.setObjectName("dialogHint")
        footer.addWidget(hint)
        footer.addStretch(1)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Speichern")
        buttons.button(QDialogButtonBox.Ok).setObjectName("primaryButton")
        # Auf der amberfarbenen Primaerflaeche muss das Icon dunkel sein,
        # sonst verschwindet es im Hintergrund.
        icons.apply(buttons.button(QDialogButtonBox.Ok), "save", 16,
                    color="#1a0a02", checked_color="#1a0a02")
        buttons.button(QDialogButtonBox.Cancel).setText("Abbrechen")
        icons.apply(buttons.button(QDialogButtonBox.Cancel), "close", 16)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        root.addLayout(footer)

        self._load_from_settings()

        # Mausrad-Schutz: Durchscrollen der Einstellungen veraendert keine
        # Werte mehr (gilt fuer alle Felder, auch nachgeladene).
        self._wheel_guard = _WheelGuard(self, scroll)
        felder = (len(self.findChildren(QComboBox))
                  + len(self.findChildren(QAbstractSpinBox))
                  + len(self.findChildren(QSlider)))
        log.debug("Einstellungen offen - Mausrad-Schutz aktiv (%d Felder)", felder)

    # ------------------------------------------------------------------
    def _build_lm_group(self) -> QGroupBox:
        group = QGroupBox("Sprachmodell (lokal oder Cloud)")
        form = QFormLayout(group)
        form.setLabelAlignment(Qt.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(GAP_MD)
        form.setVerticalSpacing(10)

        # Betriebsart zuerst: Cloud (API) oder eigenes Modell auf diesem PC.
        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Cloud / API (Internet)", "api")
        self.mode_combo.addItem("Lokal (dieser PC, ohne Internet)", "local")
        self.mode_combo.setToolTip(
            "Cloud: Gemini, OpenRouter usw. ueber Cloud-API-URL + Key.\n"
            "Lokal: Jarvis startet bei Bedarf einen llama.cpp-Server mit\n"
            "einem Modell aus dem Modellordner - und beendet ihn nach der\n"
            "Ruhezeit wieder. Kein Dauerbetrieb, kaum Stromverbrauch.")
        form.addRow("Betriebsart:", self.mode_combo)

        self.port_spin = QSpinBox(); self.port_spin.setRange(1, 65535)
        self.port_spin.setToolTip("Port des lokalen Modell-Dienstes (LM Studio: 1234)")
        self.model_combo = QComboBox(); self.model_combo.setEditable(True)
        reload_btn = QPushButton("Modelle laden")
        icons.apply(reload_btn, "refresh", 16)
        reload_btn.clicked.connect(self._on_reload_models)
        self.reload_btn = reload_btn
        model_row = QHBoxLayout()
        model_row.setSpacing(GAP_SM)
        model_row.addWidget(self.model_combo, 1)
        model_row.addWidget(reload_btn)
        model_widget = _wrap(model_row)

        self.test_btn = QPushButton("Verbindung testen")
        icons.apply(self.test_btn, "check", 16)
        self.test_btn.clicked.connect(self._on_test_connection)
        self.test_result = QLabel("")
        self.test_result.setObjectName("dialogHint")
        test_row = QHBoxLayout()
        test_row.addWidget(self.test_btn)
        test_row.addWidget(self.test_result, 1)

        self.temp_spin = QDoubleSpinBox(); self.temp_spin.setRange(0.0, 2.0); self.temp_spin.setSingleStep(0.05)
        self.temp_spin.setToolTip(
            "Kreativitaet. Niedrig = praezise und werkzeugtreu (empfohlen), "
            "hoch = fantasievoller, aber unzuverlaessiger.")
        self.tokens_spin = QSpinBox(); self.tokens_spin.setRange(64, 4096); self.tokens_spin.setSingleStep(64)
        self.tokens_spin.setToolTip(
            "Obergrenze fuer die Antwortlaenge. Groessere Werte = laengere "
            "Antworten und mehr Rechenzeit.")

        host_row = QHBoxLayout()
        host_row.setSpacing(GAP_SM)
        self.host_edit = _make_text_edit()
        host_row.addWidget(self.host_edit, 1)
        self.port_spin.setMaximumWidth(110)
        host_row.addWidget(QLabel("Port:"))
        host_row.addWidget(self.port_spin)

        form.addRow("Server-Adresse:", host_row)
        form.addRow("Modell:", model_widget)
        form.addRow("", test_row)
        form.addRow("Temperatur:", self.temp_spin)
        form.addRow("Max. Tokens:", self.tokens_spin)

        self.api_url_edit = QLineEdit()
        self.api_url_edit.setPlaceholderText(
            "leer = lokal (LM Studio / Ollama)")
        self.api_url_edit.setToolTip(
            "Leer lassen = lokal. Bei Cloud-Anbietern die vollstaendige,\n"
            "OpenAI-kompatible Basis eintragen - Jarvis haengt selbst\n"
            "/models und /chat/completions an:\n"
            "  Google Gemini:  https://generativelanguage.googleapis.com/v1beta/openai\n"
            "  OpenRouter:     https://openrouter.ai/api/v1")
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("API-Key (nur fuer Cloud noetig)")
        self.vision_edit = QLineEdit()
        self.vision_edit.setPlaceholderText(
            "leer = Hauptmodell; z.B. qwen/qwen3.8-27b (Vision)")
        form.addRow("Cloud-API-URL:", self.api_url_edit)
        form.addRow("Cloud-API-Key:", self.api_key_edit)
        form.addRow("Vision-Modell:", self.vision_edit)

        # ---------------- Lokales Modell (Betriebsart "Lokal") ----------
        self.local_combo = QComboBox()
        self.local_combo.setToolTip(
            "GGUF-Modelle aus dem Modellordner. Jarvis laedt das Modell\n"
            "direkt - ohne LM Studio, ohne Import.")
        local_scan = QPushButton("Suchen")
        icons.apply(local_scan, "refresh", 16)
        local_scan.clicked.connect(self._populate_local_models)
        local_model_row = QHBoxLayout()
        local_model_row.setSpacing(GAP_SM)
        local_model_row.addWidget(self.local_combo, 1)
        local_model_row.addWidget(local_scan)
        local_model_wrap = _wrap(local_model_row)

        self.local_status = QLabel("")
        self.local_status.setObjectName("dialogHint")
        self.local_status.setWordWrap(True)
        self.local_start_btn = QPushButton("Server starten")
        icons.apply(self.local_start_btn, "play", 16)
        self.local_start_btn.setToolTip(
            "Startet den lokalen Server sofort (sonst passiert das\n"
            "automatisch bei der ersten Frage).")
        self.local_start_btn.clicked.connect(self._on_local_toggle)
        local_action_row = QHBoxLayout()
        local_action_row.setSpacing(GAP_SM)
        local_action_row.addWidget(self.local_start_btn)
        local_action_row.addWidget(self.local_status, 1)
        local_action_wrap = _wrap(local_action_row)

        self.local_idle_spin = QSpinBox()
        self.local_idle_spin.setRange(0, 240)
        self.local_idle_spin.setSuffix(" min")
        self.local_idle_spin.setToolTip(
            "So lange bleibt der Server nach der letzten Frage an.\n"
            "Danach wird er beendet: kein VRAM, keine GPU-Last, kein Strom.\n"
            "0 = nie automatisch beenden.")

        form.addRow("Lokales Modell:", local_model_wrap)
        form.addRow("", local_action_wrap)
        form.addRow("Ruhezeit bis Aus:", self.local_idle_spin)

        self._local_rows = [
            (local_model_wrap, "Lokales Modell:"),
            (local_action_wrap, ""),
            (self.local_idle_spin, "Ruhezeit bis Aus:"),
        ]

        def _apply_preset(base_url: str, model_id: str, label: str) -> None:
            self.api_url_edit.setText(base_url)
            self.model_combo.setCurrentText(model_id)
            self._set_result(f"Preset „{label}“ uebernommen", C_OK)

        # Presets als fliessende Buttons: bei schmalem Fenster rutschen sie
        # untereinander, statt aus dem Dialog herauszulaufen.
        preset_row = QHBoxLayout()
        preset_row.setSpacing(GAP_SM)
        zen_mimo_btn = QPushButton("Preset: Zen + MiMo")
        zen_mimo_btn.setToolTip(
            "OpenCode-Zen: MiMo-V2.5 (kostenlos, aber NUR in der OpenCode-App "
            "nutzbar - fuer Jarvis ungeeignet).")
        zen_mimo_btn.clicked.connect(
            lambda: _apply_preset(
                "https://opencode.ai/zen/v1", "mimo-v2.5-free", "Zen + MiMo"))
        or_qwen_btn = QPushButton("Preset: OpenRouter + Qwen3.8")
        or_qwen_btn.setToolTip(
            "OpenRouter: Qwen3.8-27B (kostenlos, Reasoning + Tool-Calling + "
            "Vision). Benoetigt einen OpenRouter-API-Key aus "
            "openrouter.ai/settings/keys.")
        or_qwen_btn.clicked.connect(
            lambda: _apply_preset(
                "https://openrouter.ai/api/v1", "qwen/qwen3.8-27b:free",
                "OpenRouter + Qwen3.8"))
        gemini_btn = QPushButton("Preset: Google Gemini")
        gemini_btn.setToolTip(
            "Gemini ueber die OpenAI-kompatible Schnittstelle.\n"
            "Key aus aistudio.google.com/apikey.\n"
            "Modell 'gemini-flash-latest' ist stabiler als eine feste\n"
            "Version, die Google zeitweise ueberlastet (HTTP 503).")
        gemini_btn.clicked.connect(
            lambda: _apply_preset(
                "https://generativelanguage.googleapis.com/v1beta/openai",
                "gemini-flash-latest", "Google Gemini"))
        for btn in (zen_mimo_btn, or_qwen_btn, gemini_btn):
            icons.apply(btn, "play", 14)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        preset_row.addWidget(zen_mimo_btn)
        preset_row.addWidget(or_qwen_btn)
        preset_row.addWidget(gemini_btn)
        preset_widget = _wrap(preset_row)

        # Lokal zuruecksetzen: haeufigster Fehler ist eine Cloud-URL, die
        # trotz lokaler Modelle stehen bleibt.
        local_btn = QPushButton("Preset: Lokal (LM Studio)")
        local_btn.setToolTip(
            "Setzt Cloud-API-URL und Key zurueck. Danach in LM Studio den\n"
            "Local Server starten und hier ein geladenes Modell waehlen.")
        local_btn.clicked.connect(self._apply_local_preset)

        or_free_btn = QPushButton("Preset: OpenRouter + Nemotron 3.5")
        or_free_btn.setToolTip(
            "OpenRouter: NVIDIA Nemotron 3.5 Lightning (kostenlos, 1M Kontext, "
            "Reasoning). Benoetigt einen OpenRouter-API-Key.")
        or_free_btn.clicked.connect(
            lambda: _apply_preset(
                "https://openrouter.ai/api/v1",
                "nvidia/nemotron-3.5-lightning:free",
                "OpenRouter + Nemotron 3.5"))
        preset_row2 = QHBoxLayout()
        preset_row2.setSpacing(GAP_SM)
        for btn in (or_free_btn, local_btn):
            icons.apply(btn, "play", 14)
            btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        preset_row2.addWidget(or_free_btn)
        preset_row2.addWidget(local_btn)
        preset_widget2 = _wrap(preset_row2)
        form.addRow("", preset_widget)
        form.addRow("", preset_widget2)
        return group

    # ---------------- Lokales Modell (Betriebsart "Lokal") ------------
    def _on_mode_changed(self, *_args) -> None:
        local = (self.mode_combo.currentData() or "api") == "local"
        for widget in (self.host_edit, self.port_spin, self.api_url_edit,
                       self.api_key_edit, self.vision_edit, self.model_combo,
                       self.reload_btn, self.test_btn):
            widget.setEnabled(not local)
        for widget, _label in self._local_rows:
            widget.setEnabled(local)
        if local:
            self._set_result(
                "Lokal: das Modell wird bei der ersten Frage geladen.",
                C_TEXT_DIM)
        self._refresh_local_status()

    def _populate_local_models(self) -> None:
        current = (self.local_combo.currentData()
                   or str(getattr(self._draft, "local_model_file", "") or ""))
        self.local_combo.blockSignals(True)
        self.local_combo.clear()
        models = find_models(self._draft)
        if not models:
            self.local_combo.addItem("Kein GGUF-Modell gefunden", "")
        for model in models:
            self.local_combo.addItem(model.label(), model.path)
        self.local_combo.blockSignals(False)
        index = self.local_combo.findData(current)
        if index >= 0:
            self.local_combo.setCurrentIndex(index)
        self._refresh_local_status()

    def _refresh_local_status(self) -> None:
        try:
            server = get_local_server(self._draft)
            self.local_status.setText(server.status())
            running = server.is_running()
            self.local_start_btn.setText(
                "Server beenden" if running else "Server starten")
        except Exception as exc:
            self.local_status.setText(f"Status nicht verfuegbar: {exc}")

    def _on_local_toggle(self) -> None:
        # Auswahl sofort in den Entwurf uebernehmen - Start/Stop arbeitet
        # mit genau diesem Modell.
        self._draft.local_model_file = self.local_combo.currentData() or ""
        self._draft.local_idle_minutes = self.local_idle_spin.value()
        server = get_local_server(self._draft)
        self.local_start_btn.setEnabled(False)
        if server.is_running():
            self.local_status.setText("Server wird beendet ...")
            threading.Thread(target=self._stop_local_worker, daemon=True).start()
        else:
            self.local_status.setText(
                "Server startet ... das Modell wird in den VRAM geladen.")
            threading.Thread(target=self._start_local_worker, daemon=True).start()

    def _start_local_worker(self) -> None:
        ok = get_local_server(self._draft).start()
        self.local_state.emit("gestartet" if ok else "Start fehlgeschlagen")

    def _stop_local_worker(self) -> None:
        get_local_server(self._draft).stop()
        self.local_state.emit("gestoppt")

    def _on_local_state(self, _state: str) -> None:
        self.local_start_btn.setEnabled(True)
        self._refresh_local_status()

    def reject(self) -> None:  # noqa: D102 - Qt-Slot
        super().reject()
        # Abbrechen: globale Server-Instanz wieder auf die echten
        # Einstellungen zeigen lassen (der Entwurf wird verworfen).
        try:
            get_local_server(self._source)
        except Exception:
            pass

    def _apply_local_preset(self) -> None:
        """Cloud-Felder leeren und auf das lokale Modell zurueckfallen."""
        self.api_url_edit.clear()
        self.api_key_edit.clear()
        self._set_result(
            "Lokal gesetzt. In LM Studio den Local Server starten und "
            "unten ein Modell waehlen.", C_OK)

    def _build_stt_group(self) -> QGroupBox:
        group = QGroupBox("Spracherkennung (STT)")
        form = QFormLayout(group)
        form.setLabelAlignment(Qt.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(GAP_MD)
        form.setVerticalSpacing(10)
        # Die Gruppe selbst bekommt eine Mindestbreite: sonst presst Qt
        # die beiden Spalten nebeneinander so eng, dass lange
        # Combo-Eintraege (Stimmen) abgeschnitten werden.
        group.setMinimumWidth(360)

        self.whisper_combo = QComboBox(); self.whisper_combo.addItems(WHISPER_MODELS)
        device_wrap, self.device_combo = _combo(WHISPER_DEVICES)
        compute_wrap, self.compute_combo = _combo(WHISPER_COMPUTE)
        lang_labels = [label for _code, label in LANGUAGES]
        lang_wrap, self.lang_combo = _combo(lang_labels)
        self.lang_combo.setProperty("codes", [code for code, _label in LANGUAGES])

        self.mic_combo = QComboBox()
        mic_row = QHBoxLayout()
        mic_row.setSpacing(GAP_SM)
        mic_row.addWidget(self.mic_combo, 1)
        mic_refresh = QPushButton("\u21bb")
        # Breite aus dem Inhalt, damit der Knopf nicht beschnitten wird.
        mic_refresh.setMinimumWidth(40)
        mic_refresh.setToolTip("Mikrofonliste neu laden")
        mic_refresh.clicked.connect(self._populate_mics)
        mic_row.addWidget(mic_refresh, 0)
        mic_widget = _wrap(mic_row)

        # Wie lange darf eine Sprechpause sein, bevor die Aeu\u00dferung als
        # fertig gilt? Zu kurz = Saetze werden mitten im Satz abgeschnitten.
        self.silence_spin = QDoubleSpinBox()
        self.silence_spin.setRange(0.8, 6.0)
        self.silence_spin.setSingleStep(0.2)
        self.silence_spin.setDecimals(1)
        self.silence_spin.setSuffix(" s")
        self.silence_spin.setToolTip(
            "Ruhezeit nach dem letzten Wort, bis Jarvis die Eingabe "
            "abschickt. Bei h\u00e4ufigem Abschneiden auf 3-4 s erh\u00f6hen.")

        self.barge_in_check = QCheckBox(
            "Beim Sprechen weiter zuh\u00f6ren (Unterbrechen durch Reden)")
        self.barge_in_check.setToolTip(
            "Jarvis h\u00f6rt w\u00e4hrend der Ausgabe weiter. Sagst du etwas, "
            "stoppt er sofort und reagiert darauf \u2013 ohne \u201eHey Jarvis\u201c.")

        form.addRow("Whisper-Modell:", self.whisper_combo)
        form.addRow("Ger\u00e4t:", device_wrap)
        form.addRow("Rechenpr\u00e4zision:", compute_wrap)
        form.addRow("Sprache:", lang_wrap)
        form.addRow("Mikrofon:", mic_widget)
        form.addRow("Sprechpause:", self.silence_spin)
        form.addRow(self.barge_in_check)
        self._populate_mics()
        return group

    def _build_tts_group(self) -> QGroupBox:
        group = QGroupBox("Sprachausgabe (TTS)")
        form = QFormLayout(group)
        form.setLabelAlignment(Qt.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(GAP_MD)
        form.setVerticalSpacing(10)
        group.setMinimumWidth(360)

        self.tts_check = QCheckBox("Antworten vorlesen")

        engine_labels = [
            "Edge TTS \u2013 nat\u00fcrlich (empfohlen, Internet)",
            "Kokoro \u2013 deutsche Neuralstimme (offline)",
            "Piper \u2013 neuronale Stimme",
            "Windows SAPI \u2013 klassisch",
        ]
        engine_wrap, self.engine_combo = _combo(engine_labels)
        self.engine_combo.setProperty("values", ["edge", "kokoro", "piper", "sapi"])
        self.engine_combo.setToolTip(
            "Kokoro = deutsche Neuralstimme (offline, ~326 MB einmalig). "
            "Ohne installiertes Modell und ohne erlaubte Downloads wird "
            "automatisch Piper bzw. Windows SAPI verwendet.")

        piper_labels = [label for _name, label in PIPER_VOICES]
        piper_wrap, self.piper_combo = _combo(piper_labels)
        self.piper_combo.setProperty("values", [name for name, _label in PIPER_VOICES])

        edge_labels = [label for _name, label in EDGE_VOICES]
        edge_wrap, self.edge_combo = _combo(edge_labels)
        self.edge_combo.setProperty("values", [name for name, _label in EDGE_VOICES])

        kokoro_labels = [label for _name, label in KOKORO_VOICES]
        kokoro_wrap, self.kokoro_combo = _combo(kokoro_labels)
        self.kokoro_combo.setProperty("values", [name for name, _label in KOKORO_VOICES])
        self.kokoro_combo.setToolTip(
            "Deutsche Kokoro-Stimme (Community-Modell kikiri-german-martin).")

        vol_row = QHBoxLayout()
        vol_row.setContentsMargins(0, 0, 0, 0)
        vol_row.setSpacing(GAP_SM)
        self.volume_slider = QSlider(Qt.Horizontal); self.volume_slider.setRange(0, 100)
        self.volume_label = QLabel("")
        self.volume_label.setMinimumWidth(46)
        self.volume_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.volume_slider.valueChanged.connect(
            lambda v: self.volume_label.setText(f"{v} %"))
        vol_row.addWidget(self.volume_slider, 1); vol_row.addWidget(self.volume_label)

        rate_row = QHBoxLayout()
        rate_row.setContentsMargins(0, 0, 0, 0)
        rate_row.setSpacing(GAP_SM)
        self.rate_slider = QSlider(Qt.Horizontal); self.rate_slider.setRange(80, 320)
        self.rate_label = QLabel("")
        self.rate_label.setMinimumWidth(96)
        self.rate_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.rate_slider.valueChanged.connect(
            lambda v: self.rate_label.setText(f"{v} W\u00f6rter/min"))
        rate_row.addWidget(self.rate_slider, 1); rate_row.addWidget(self.rate_label)

        pitch_row = QHBoxLayout()
        pitch_row.setContentsMargins(0, 0, 0, 0)
        pitch_row.setSpacing(GAP_SM)
        self.pitch_slider = QSlider(Qt.Horizontal)
        self.pitch_slider.setRange(-6, 6)
        self.pitch_slider.setToolTip(
            "Tiefer (negativ) oder hoeher (positiv) in Halbtoenen. Wirkt auf "
            "alle Stimmen; -2 bis -3 klingt deutlich dunkler/tiefer.")
        self.pitch_label = QLabel("")
        self.pitch_label.setMinimumWidth(96)
        self.pitch_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.pitch_slider.valueChanged.connect(
            lambda v: self.pitch_label.setText(_pitch_text(v)))
        pitch_row.addWidget(self.pitch_slider, 1)
        pitch_row.addWidget(self.pitch_label)

        warmth_row = QHBoxLayout()
        warmth_row.setContentsMargins(0, 0, 0, 0)
        warmth_row.setSpacing(GAP_SM)
        self.warmth_slider = QSlider(Qt.Horizontal)
        self.warmth_slider.setRange(0, 100)
        self.warmth_slider.setToolTip(
            "Weicher und voller (0 = neutral, 60-70 = warm, "
            "100 = sehr weich). Nimmt harte Hoehen heraus.")
        self.warmth_label = QLabel("")
        self.warmth_label.setMinimumWidth(96)
        self.warmth_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.warmth_slider.valueChanged.connect(
            lambda v: self.warmth_label.setText(_warmth_text(v)))
        warmth_row.addWidget(self.warmth_slider, 1)
        warmth_row.addWidget(self.warmth_label)

        voice_wrap, self.voice_combo = _combo(["Systemstandard"])
        voices = _list_voices_safe()
        for voice_id, name in voices:
            self.voice_combo.addItem(name, voice_id)

        # Kontrollkasten ueber die volle Breite (siehe _build_general_group).
        form.addRow(self.tts_check)
        form.addRow("Stimm-Engine:", engine_wrap)
        form.addRow("Piper-Stimme:", piper_wrap)
        form.addRow("Edge-Stimme:", edge_wrap)
        form.addRow("Kokoro-Stimme:", kokoro_wrap)
        form.addRow("Lautst\u00e4rke:", vol_row)
        form.addRow("Geschwindigkeit:", rate_row)
        form.addRow("Tonh\u00f6he:", pitch_row)
        form.addRow("W\u00e4rme:", warmth_row)
        form.addRow("Stimme:", voice_wrap)
        return group

    def _build_general_group(self) -> QGroupBox:
        group = QGroupBox("Bildschirm & Allgemein")
        form = QFormLayout(group)
        form.setLabelAlignment(Qt.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(GAP_MD)
        form.setVerticalSpacing(10)

        ocr_labels = [label for _c, label in OCR_LANGUAGES]
        ocr_wrap, self.ocr_combo = _combo(ocr_labels)
        self.ocr_combo.setProperty("codes", [code for code, _label in OCR_LANGUAGES])

        self.wake_check = QCheckBox("Auf \u201eHey Jarvis\u201c reagieren (Wake Word)")
        self.ack_path_edit = QLineEdit()
        self.ack_path_edit.setPlaceholderText("sounds/ja_sir.mp3")
        ack_browse = QPushButton()
        ack_browse.setObjectName("iconButton")
        ack_browse.setFixedSize(38, 34)
        icons.apply(ack_browse, "folder", 16)
        ack_browse.setToolTip("Sound-Datei auswaehlen")
        ack_browse.clicked.connect(self._on_browse_sound)
        ack_row = QHBoxLayout()
        ack_row.setSpacing(GAP_SM)
        ack_row.addWidget(self.ack_path_edit, 1)
        ack_row.addWidget(ack_browse)
        ack_widget = _wrap(ack_row)

        self.confirm_check = QCheckBox("Bestaetigung bei riskanten Aktionen")
        self.permission_combo = QComboBox()
        self.permission_combo.addItems([
            "1 - nur lesen",
            "2 - aendern",
            "3 - alles (volle Rechte)",
        ])
        self.permission_combo.setToolTip(
            "Gilt fuer alle Quellen (PC, Anruf, Handy/Web, Telegram, Satellit). "
            "Eine Bestaetigung hebt diese Stufe nicht auf."
        )
        self.autostart_check = QCheckBox("Jarvis automatisch mit Windows starten")
        self.autolisten_check = QCheckBox("Sprachsteuerung beim Start aktivieren")
        self.downloads_check = QCheckBox(
            "Automatische Downloads erlauben (Stimmen & Sprachmodelle)"
        )
        self.downloads_check.setToolTip(
            "Aus: Jarvis laedt NIE etwas herunter und nutzt nur bereits installierte "
            "Stimmen/Modelle (Fallback: Windows-Stimme)."
        )
        self.history_spin = QSpinBox(); self.history_spin.setRange(4, 100)
        self.steps_spin = QSpinBox(); self.steps_spin.setRange(1, 12)
        self.shutdown_spin = QSpinBox(); self.shutdown_spin.setRange(0, 1440)
        self.shutdown_spin.setSuffix(" min")
        self.shutdown_spin.setSpecialValueText("sofort")
        self.shutdown_spin.setToolTip(
            "Standard-Verzoegerung fuer 'schalte den PC aus' / 'start neu'. "
            "0 = sofort. Jetzt ueber 'schalte in 30 Minuten aus' ueberschreibbar."
        )

        self.wake_word_edit = QLineEdit()
        self.wake_word_edit.setPlaceholderText("jarvis")
        self.wake_thresh_slider = QSlider(Qt.Horizontal)
        self.wake_thresh_slider.setRange(5, 95)
        self.wake_thresh_label = QLabel()
        self.wake_thresh_slider.valueChanged.connect(
            lambda v: self.wake_thresh_label.setText(f"{v / 100:.2f}")
        )
        thresh_layout = QHBoxLayout()
        thresh_layout.setContentsMargins(0, 0, 0, 0)
        thresh_layout.setSpacing(GAP_SM)
        thresh_layout.addWidget(self.wake_thresh_slider, 1)
        thresh_layout.addWidget(self.wake_thresh_label)
        thresh_row = _wrap(thresh_layout)

        interact_labels = [label for _c, label in LANGUAGES]
        interact_wrap, self.interact_lang_combo = _combo(interact_labels)
        self.interact_lang_combo.setProperty("codes", [code for code, _label in LANGUAGES])

        self.idle_anim_check = QCheckBox("Orb-Animation im Standby (sonst fast pausiert)")
        self.hud_check = QCheckBox("Sci-Fi HUD anzeigen (Arc-Reactor + Systemwerte)")
        self.hud_check.setToolTip(
            "Transparentes Desktop-Overlay mit Status-Ring und CPU/RAM/VRAM/GPU-Anzeige."
        )
        self.widget_mode_check = QCheckBox("Mini-Widget in der Taskleiste")
        self.widget_mode_check.setToolTip(
            "An: Klick auf das Tray-Symbol oeffnet ein kleines HUD fuer schnelle "
            "Spracheingaben, das X schliesst nur ins Tray.\n"
            "Aus: Klick oeffnet das Hauptfenster, das X beendet Jarvis."
        )
        self.resource_watch_check = QCheckBox("Hintergrund-Waechter fuer RAM und Temperatur")
        self.resource_watch_check.setToolTip(
            "Prueft im Hintergrund die Auslastung. Ueber der Grenze warnt Jarvis "
            "einmal per Ansage und Tray-Hinweis."
        )
        self.dynamic_bar_check = QCheckBox("Dynamic Bar am oberen Bildschirmrand")
        self.dynamic_bar_check.setToolTip(
            "Animierte Statuskapsel: Zuhören, Verarbeitung, Sprachausgabe, "
            "Lautstärke, App-Starts und lokale Musik. Klick-durchlässig."
        )
        self.dynamic_bar_hide_check = QCheckBox("Dynamic Bar nach Untätigkeit ausblenden")
        self.dynamic_bar_hide_check.setToolTip(
            "An: Die Kapsel erscheint bei Ereignissen und blendet sich nach "
            "der eingestellten Zeit ohne Aktion wieder aus."
        )
        self.dynamic_bar_timeout_spin = QSpinBox()
        self.dynamic_bar_timeout_spin.setRange(3, 120)
        self.dynamic_bar_timeout_spin.setSuffix(" s")
        self.dynamic_bar_timeout_spin.setToolTip(
            "Wartezeit ohne Ereignis, bis sich die Bar im Ruhezustand ausblendet."
        )
        self.dynamic_bar_check.toggled.connect(self.dynamic_bar_hide_check.setEnabled)
        self.dynamic_bar_hide_check.toggled.connect(
            lambda on: self.dynamic_bar_timeout_spin.setEnabled(
                on and self.dynamic_bar_check.isChecked()))
        self.dynamic_bar_check.toggled.connect(
            lambda on: self.dynamic_bar_timeout_spin.setEnabled(
                on and self.dynamic_bar_hide_check.isChecked()))
        self.ram_warn_spin = QSpinBox(); self.ram_warn_spin.setRange(60, 99)
        self.ram_warn_spin.setSuffix(" %")
        self.gpu_warn_spin = QSpinBox(); self.gpu_warn_spin.setRange(60, 100)
        self.gpu_warn_spin.setSuffix(" \u00b0C")
        self.resource_interval_spin = QSpinBox(); self.resource_interval_spin.setRange(10, 600)
        self.resource_interval_spin.setSuffix(" s")
        self.confirm_timeout_spin = QSpinBox(); self.confirm_timeout_spin.setRange(10, 600)
        self.confirm_timeout_spin.setSuffix(" s")
        self.confirm_timeout_spin.setToolTip(
            "Zeit, in der Jarvis auf eine Bestaetigung wartet, bevor die Aktion verfaellt."
        )

        # Reine Kontrollkaesten ueber die volle Breite: in einer
        # QFormLayout bekommen sie sonst eine sehr breite, leere
        # Beschriftungsspalte und wirken linksbuendig verloren.
        # Echte Feld-Paare stehen weiter unten in derselben Liste.
        form.addRow(self.wake_check)
        form.addRow("Wake-Word:", self.wake_word_edit)
        form.addRow("Wake-Empfindlichkeit:", thresh_row)
        form.addRow("Antwort-Sprache:", interact_wrap)
        form.addRow("Antwort-Sound (Wake Word):", ack_widget)
        form.addRow("OCR-Sprache:", ocr_wrap)
        form.addRow(self.confirm_check)
        form.addRow("Jarvis-Rechte (alle Quellen):", self.permission_combo)
        form.addRow("Bestaetigungs-Timeout:", self.confirm_timeout_spin)
        form.addRow(self.idle_anim_check)
        form.addRow(self.hud_check)
        form.addRow(self.widget_mode_check)
        form.addRow(self.dynamic_bar_check)
        form.addRow(self.dynamic_bar_hide_check)
        form.addRow("Ausblenden nach:", self.dynamic_bar_timeout_spin)
        form.addRow(self.resource_watch_check)
        form.addRow("Warnung ab RAM:", self.ram_warn_spin)
        form.addRow("Warnung ab GPU:", self.gpu_warn_spin)
        form.addRow("Waechter-Messabstand:", self.resource_interval_spin)
        form.addRow(self.autostart_check)
        form.addRow(self.autolisten_check)
        form.addRow(self.downloads_check)
        form.addRow("Chat-Verlauf (Nachrichten):", self.history_spin)
        form.addRow("Max. Tool-Schritte:", self.steps_spin)
        form.addRow("Abschalt-Timer (Standard):", self.shutdown_spin)
        return group

    # ------------------------------------------------------------------
    def _build_perf_group(self) -> QGroupBox:
        group = QGroupBox("Leistung & Laptop-Satellit")
        form = QFormLayout(group)
        form.setLabelAlignment(Qt.AlignRight)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setHorizontalSpacing(GAP_MD)
        form.setVerticalSpacing(10)

        self.stream_check = QCheckBox(
            "Antwort tokenweise streamen (erste Worte sofort sichtbar)")
        self.tts_stream_check = QCheckBox(
            "S\u00e4tze schon w\u00e4hrend der Generierung vorlesen")
        self.tool_filter_check = QCheckBox(
            "Nur passende Tools senden (kleinerer Kontext, schneller)")
        self.tool_filter_check.setToolTip(
            "Es werden immer die wichtigsten Kern-Tools mitgeschickt. Greifen "
            "zu wenige Stichworte, kommt automatisch die Vollauswahl.")

        self.satellite_check = QCheckBox(
            "Satelliten-Server aktivieren (Laptop als Mikrofon/Lautsprecher)")
        self.satellite_check.setToolTip(
            "Der Haupt-PC rechnet (Whisper, LLM, Tools, TTS); der Laptop ist nur "
            "Ein-/Ausgabestation. Client: jarvis/net/client/satellite_client.py")
        self.satellite_port_spin = QSpinBox()
        self.satellite_port_spin.setRange(1024, 65535)
        self.satellite_token_edit = QLineEdit()
        self.satellite_token_edit.setEchoMode(QLineEdit.Password)
        self.satellite_token_edit.setToolTip(
            "Optional. Leer = keine Anmeldung - nur im privaten Netz verwenden!")
        self.satellite_tts_check = QCheckBox("TTS-Audio an den Laptop senden")
        self.satellite_suppress_check = QCheckBox(
            "Kein lokales Vorlesen bei Satelliten-Antworten")

        form.addRow(self.stream_check)
        form.addRow(self.tts_stream_check)
        form.addRow(self.tool_filter_check)
        form.addRow(self.satellite_check)
        form.addRow("Satelliten-Port:", self.satellite_port_spin)
        form.addRow("Satelliten-Token:", self.satellite_token_edit)
        form.addRow(self.satellite_tts_check)
        form.addRow(self.satellite_suppress_check)
        return group

    # ------------------------------------------------------------------
    def _load_from_settings(self) -> None:
        s = self._draft
        mode = str(getattr(s, "llm_mode", "api") or "api").strip().lower()
        index = self.mode_combo.findData("local" if mode == "local" else "api")
        self.mode_combo.setCurrentIndex(max(0, index))
        idle_default = int(getattr(Settings, "local_idle_minutes", 10))
        try:
            idle_minutes = int(getattr(s, "local_idle_minutes", idle_default))
        except (TypeError, ValueError):
            idle_minutes = idle_default
        self.local_idle_spin.setValue(max(0, min(240, idle_minutes)))
        self._populate_local_models()
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self._on_mode_changed()

        self.host_edit.setText(s.server_host)
        self.port_spin.setValue(int(s.server_port))
        self.api_url_edit.setText(str(getattr(s, "api_base_url", "") or ""))
        self.api_key_edit.setText(str(getattr(s, "api_key", "") or ""))
        self.vision_edit.setText(str(getattr(s, "vision_model", "") or ""))
        if s.model_name:
            self.model_combo.setCurrentText(s.model_name)
        self.temp_spin.setValue(float(s.temperature))
        self.tokens_spin.setValue(int(s.max_tokens))

        _select_text_value(self.whisper_combo, s.whisper_model)
        _select_text_value(self.device_combo, s.whisper_device)
        _select_text_value(self.compute_combo, s.whisper_compute)
        _select_by_property(self.lang_combo, "codes", s.stt_language)
        self.silence_spin.setValue(float(getattr(s, "silence_after_speech", 2.6)))
        self.barge_in_check.setChecked(bool(getattr(s, "barge_in_enabled", True)))
        self._select_mic(s.mic_device_index)

        self.tts_check.setChecked(bool(s.tts_enabled))
        _select_by_property(self.engine_combo, "values", s.tts_engine)
        _select_by_property(self.piper_combo, "values", s.piper_voice)
        _select_by_property(self.edge_combo, "values", s.tts_edge_voice)
        _select_by_property(self.kokoro_combo, "values", s.kokoro_voice)
        self.volume_slider.setValue(int(round(float(s.tts_volume) * 100)))
        self.volume_label.setText(f"{self.volume_slider.value()} %")
        self.rate_slider.setValue(int(s.tts_rate))
        self.rate_label.setText(f"{int(s.tts_rate)} Wörter/min")
        self.pitch_slider.setValue(int(getattr(s, "tts_pitch", 0)))
        self.pitch_label.setText(_pitch_text(self.pitch_slider.value()))
        self.warmth_slider.setValue(int(getattr(s, "tts_warmth", 0)))
        self.warmth_label.setText(_warmth_text(self.warmth_slider.value()))
        idx = self.voice_combo.findData(s.tts_voice_id)
        self.voice_combo.setCurrentIndex(idx if idx >= 0 else 0)

        ocr_codes = self.ocr_combo.property("codes") or []
        if s.ocr_language in ocr_codes:
            self.ocr_combo.setCurrentIndex(ocr_codes.index(s.ocr_language))
        self.wake_check.setChecked(bool(s.wake_word_enabled))
        self.ack_path_edit.setText(str(s.ack_sound_path or ""))
        self.confirm_check.setChecked(bool(s.require_confirmation))
        try:
            _perm_tier = int(getattr(s, "permission_max_tier", 3))
        except (TypeError, ValueError):
            _perm_tier = 3
        self.permission_combo.setCurrentIndex(max(0, min(2, _perm_tier - 1)))
        self.autostart_check.setChecked(bool(s.autostart))
        self.autolisten_check.setChecked(bool(s.auto_listen_on_start))
        self.downloads_check.setChecked(bool(s.allow_downloads))
        self.wake_word_edit.setText(str(s.wake_word or ""))
        self.wake_thresh_slider.setValue(int(round(float(s.wake_threshold) * 100)))
        self.wake_thresh_label.setText(f"{float(s.wake_threshold):.2f}")
        interact_codes = self.interact_lang_combo.property("codes") or []
        if s.language in interact_codes:
            self.interact_lang_combo.setCurrentIndex(interact_codes.index(s.language))
        self.idle_anim_check.setChecked(bool(s.idle_animation))
        self.hud_check.setChecked(bool(s.hud_enabled))
        self.widget_mode_check.setChecked(bool(getattr(s, "widget_mode", True)))
        self.dynamic_bar_check.setChecked(
            bool(getattr(s, "dynamic_bar_enabled", True)))
        self.dynamic_bar_hide_check.setChecked(
            bool(getattr(s, "dynamic_bar_hide_when_idle", True)))
        self.dynamic_bar_timeout_spin.setValue(
            int(getattr(s, "dynamic_bar_idle_timeout_seconds", 10)))
        self.dynamic_bar_hide_check.setEnabled(
            self.dynamic_bar_check.isChecked())
        self.dynamic_bar_timeout_spin.setEnabled(
            self.dynamic_bar_check.isChecked()
            and self.dynamic_bar_hide_check.isChecked())
        self.resource_watch_check.setChecked(
            bool(getattr(s, "resource_watch_enabled", True)))
        self.ram_warn_spin.setValue(int(getattr(s, "ram_warn_percent", 90)))
        self.gpu_warn_spin.setValue(int(getattr(s, "gpu_warn_temp", 83)))
        self.resource_interval_spin.setValue(
            int(getattr(s, "resource_watch_interval", 60)))
        self.confirm_timeout_spin.setValue(int(s.confirm_timeout))
        self.history_spin.setValue(int(s.history_limit))
        self.steps_spin.setValue(int(s.max_tool_steps))
        self.shutdown_spin.setValue(int(getattr(s, "shutdown_delay_min", 0) or 0))

        # Leistung & Satellit
        self.stream_check.setChecked(bool(getattr(s, "stream_enabled", True)))
        self.tts_stream_check.setChecked(bool(getattr(s, "tts_stream", True)))
        self.tool_filter_check.setChecked(bool(getattr(s, "tool_filter_enabled", True)))
        self.satellite_check.setChecked(bool(getattr(s, "satellite_enabled", False)))
        self.satellite_port_spin.setValue(int(getattr(s, "satellite_port", 8542) or 8542))
        self.satellite_token_edit.setText(str(getattr(s, "satellite_token", "") or ""))
        self.satellite_tts_check.setChecked(bool(getattr(s, "satellite_tts", True)))
        self.satellite_suppress_check.setChecked(
            bool(getattr(s, "satellite_suppress_local_tts", True)))

    # ------------------------------------------------------------------
    def _current_client(self) -> LMStudioClient:
        custom = self.api_url_edit.text().strip()
        if custom:
            base = custom.rstrip("/")
        else:
            base = f"http://{self.host_edit.text().strip() or 'localhost'}:{self.port_spin.value()}/v1"
        return LMStudioClient(
            base,
            self.model_combo.currentText().strip(),
            api_key=self.api_key_edit.text().strip(),
        )

    def _on_test_connection(self) -> None:
        self._start_worker("test")

    def _on_reload_models(self) -> None:
        self._start_worker("models")

    def _set_result(self, text: str, color: str) -> None:
        """Statuszeile unter den Knöpfen: Text + Farbe aus dem Theme."""
        self.test_result.setText(text)
        self.test_result.setStyleSheet(
            f"QLabel {{ color: {color}; font-size: 8.5pt;"
            " background: transparent; }}"
        )

    def _start_worker(self, kind: str) -> None:
        if self._worker is not None:
            return
        self.test_btn.setEnabled(False)
        self.reload_btn.setEnabled(False)
        self._set_result(
            "Verbindung wird geprueft ..." if kind == "test"
            else "Modelle werden geladen ...", C_WARN)
        self._worker = _DialogWorker(kind, self._current_client())
        self._worker.finished.connect(self._on_worker_finished)
        threading.Thread(target=self._worker.run, daemon=True).start()

    def _on_worker_finished(self, kind: str, result) -> None:
        self._worker = None
        self.test_btn.setEnabled(True)
        self.reload_btn.setEnabled(True)
        if kind == "test":
            if isinstance(result, Exception):
                ok, message = False, str(result)
            else:
                ok, message = result
            self._set_result(
                f"{'✓' if ok else '✕'} {message}", C_OK if ok else C_ERR)
            return
        if isinstance(result, Exception):
            self._set_result(f"✕ {result}", C_ERR)
            return
        models: List[str] = list(result)
        if models:
            current = self.model_combo.currentText()
            self.model_combo.clear()
            self.model_combo.addItems(models)
            if current in models:
                self.model_combo.setCurrentText(current)
            self._set_result(f"{len(models)} Modelle geladen", C_TEXT_DIM)
        else:
            self._set_result("Keine Modelle gefunden", C_WARN)

    def _populate_mics(self) -> None:
        self.mic_combo.clear()
        self.mic_combo.addItem("Systemstandard", -1)
        try:
            import sounddevice as sd
            devices = sd.query_devices()
            for index, info in enumerate(devices):
                if int(info.get("max_input_channels", 0)) > 0:
                    name = str(info.get("name", f"Gerät {index}"))
                    self.mic_combo.addItem(f"{index}: {name}", index)
        except Exception as exc:
            log.debug("Mikrofonliste nicht verfuegbar: %s", exc)

    def _select_mic(self, index: int) -> None:
        found = self.mic_combo.findData(int(index))
        self.mic_combo.setCurrentIndex(found if found >= 0 else 0)

    def _on_browse_sound(self) -> None:
        from PySide6.QtWidgets import QFileDialog
        path, _filter = QFileDialog.getOpenFileName(
            self, "Sound-Datei w\u00e4hlen", "",
            "Audio (*.mp3 *.wav *.ogg *.flac);;Alle Dateien (*)",
        )
        if path:
            self.ack_path_edit.setText(path)

    # ------------------------------------------------------------------
    def _on_accept(self) -> None:
        s = self._draft
        s.llm_mode = str(self.mode_combo.currentData() or "api")
        local_file = self.local_combo.currentData()
        if local_file:
            s.local_model_file = str(local_file)
        s.local_idle_minutes = int(self.local_idle_spin.value())
        s.server_host = self.host_edit.text().strip() or "localhost"
        s.server_port = self.port_spin.value()
        s.model_name = self.model_combo.currentText().strip()
        s.api_base_url = normalize_api_base(self.api_url_edit.text().strip())
        s.api_key = self.api_key_edit.text().strip()
        s.vision_model = self.vision_edit.text().strip()
        s.temperature = round(self.temp_spin.value(), 2)
        s.max_tokens = self.tokens_spin.value()

        s.whisper_model = self.whisper_combo.currentText()
        s.whisper_device = self.device_combo.currentText()
        s.whisper_compute = self.compute_combo.currentText()
        codes = self.lang_combo.property("codes") or []
        s.stt_language = codes[self.lang_combo.currentIndex()] if codes else "de"
        s.silence_after_speech = round(self.silence_spin.value(), 1)
        s.barge_in_enabled = self.barge_in_check.isChecked()
        mic_data = self.mic_combo.currentData()
        s.mic_device_index = -1 if mic_data is None else int(mic_data)

        s.tts_enabled = self.tts_check.isChecked()
        engine_values = self.engine_combo.property("values") or []
        s.tts_engine = engine_values[self.engine_combo.currentIndex()] if engine_values else "piper"
        piper_values = self.piper_combo.property("values") or []
        s.piper_voice = (
            piper_values[self.piper_combo.currentIndex()] if piper_values else s.piper_voice
        )
        edge_values = self.edge_combo.property("values") or []
        s.tts_edge_voice = edge_values[self.edge_combo.currentIndex()] if edge_values else s.tts_edge_voice
        kokoro_values = self.kokoro_combo.property("values") or []
        s.kokoro_voice = (
            kokoro_values[self.kokoro_combo.currentIndex()] if kokoro_values else s.kokoro_voice
        )
        s.tts_volume = round(self.volume_slider.value() / 100.0, 2)
        s.tts_rate = self.rate_slider.value()
        s.tts_pitch = self.pitch_slider.value()
        s.tts_warmth = self.warmth_slider.value()
        s.tts_voice_id = str(self.voice_combo.currentData() or "")

        ocr_codes = self.ocr_combo.property("codes") or []
        s.ocr_language = ocr_codes[self.ocr_combo.currentIndex()] if ocr_codes else "deu+eng"
        s.wake_word_enabled = self.wake_check.isChecked()
        s.ack_sound_path = self.ack_path_edit.text().strip()
        s.require_confirmation = self.confirm_check.isChecked()
        s.permission_max_tier = self.permission_combo.currentIndex() + 1
        s.autostart = self.autostart_check.isChecked()
        s.auto_listen_on_start = self.autolisten_check.isChecked()
        s.allow_downloads = self.downloads_check.isChecked()
        s.wake_word = self.wake_word_edit.text().strip() or "jarvis"
        s.wake_threshold = round(self.wake_thresh_slider.value() / 100.0, 2)
        interact_codes = self.interact_lang_combo.property("codes") or []
        s.language = interact_codes[self.interact_lang_combo.currentIndex()] if interact_codes else "de"
        s.idle_animation = self.idle_anim_check.isChecked()
        s.hud_enabled = self.hud_check.isChecked()
        s.widget_mode = self.widget_mode_check.isChecked()
        s.dynamic_bar_enabled = self.dynamic_bar_check.isChecked()
        s.dynamic_bar_hide_when_idle = self.dynamic_bar_hide_check.isChecked()
        s.dynamic_bar_idle_timeout_seconds = self.dynamic_bar_timeout_spin.value()
        s.resource_watch_enabled = self.resource_watch_check.isChecked()
        s.ram_warn_percent = self.ram_warn_spin.value()
        s.gpu_warn_temp = self.gpu_warn_spin.value()
        s.resource_watch_interval = self.resource_interval_spin.value()
        s.confirm_timeout = self.confirm_timeout_spin.value()
        s.history_limit = self.history_spin.value()
        s.max_tool_steps = self.steps_spin.value()
        s.shutdown_delay_min = self.shutdown_spin.value()

        # Leistung & Satellit
        s.stream_enabled = self.stream_check.isChecked()
        s.tts_stream = self.tts_stream_check.isChecked()
        s.tool_filter_enabled = self.tool_filter_check.isChecked()
        s.satellite_enabled = self.satellite_check.isChecked()
        s.satellite_port = self.satellite_port_spin.value()
        s.satellite_token = self.satellite_token_edit.text().strip()
        s.satellite_tts = self.satellite_tts_check.isChecked()
        s.satellite_suppress_local_tts = self.satellite_suppress_check.isChecked()
        if hasattr(s, "normalize"):
            s.normalize()
        self.accept()

    @property
    def result_settings(self) -> Settings:
        return self._draft


# ----------------------------------------------------------------------
def _pitch_text(value: int) -> str:
    """'normal', '-1 Halbton' oder '-3 Halbtöne'."""
    if not value:
        return "normal"
    return f"{value:+d} " + ("Halbton" if abs(value) == 1 else "Halbtöne")


def _warmth_text(value: int) -> str:
    """'neutral', 'warm' oder 'sehr warm'."""
    if value <= 0:
        return "neutral"
    if value < 35:
        return f"{value} % (leicht)"
    if value < 75:
        return f"{value} % (warm)"
    return f"{value} % (sehr warm)"


def _select_text_value(combo: QComboBox, value) -> None:
    text = str(value or "")
    if not text:
        return
    if combo.findText(text) < 0:
        combo.addItem(text)
    combo.setCurrentIndex(combo.findText(text))


def _select_by_property(combo: QComboBox, prop: str, value) -> None:
    text = str(value or "")
    if not text:
        return
    values = [str(v) for v in (combo.property(prop) or [])]
    if text in values:
        combo.setCurrentIndex(values.index(text))
        return
    combo.addItem(text)
    values.append(text)
    combo.setProperty(prop, values)
    combo.setCurrentIndex(combo.count() - 1)


def _wrap(layout) -> QWidget:
    """Kapselt ein Layout in einem transparenten Container.

    Kein eigenes Stylesheet: Qt gibt ein am Widget gesetztes Stylesheet
    an die Kinder weiter, wodurch deren QSS (Rahmen, Hintergrund)
    verloren ginge. Die globale QWidget-Regel reicht fuer 'transparent'.
    """
    holder = QWidget()
    holder.setLayout(layout)
    return holder


def _combo(items) -> Tuple[QWidget, QComboBox]:
    combo = QComboBox()
    combo.addItems(list(items))
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(combo)
    return _wrap(row), combo


def _make_text_edit():
    from PySide6.QtWidgets import QLineEdit
    edit = QLineEdit()
    edit.setPlaceholderText("localhost")
    return edit


def _list_voices_safe():
    try:
        import pyttsx3
        engine = pyttsx3.init()
        voices = [(str(v.id), str(v.name)) for v in engine.getProperty("voices")]
        try:
            engine.stop()
        except Exception:
            pass
        del engine
        return voices
    except Exception as exc:
        log.warning("TTS-Stimmen nicht verfuegbar: %s", exc)
        return []

