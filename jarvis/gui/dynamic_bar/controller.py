"""Anbindung der Dynamic Bar an echte Jarvis-Signale.

Der Controller ist die einzige Stelle, die weiss, welches Jarvis-Signal
welchen Bar-Zustand ausloest. Er lebt im GUI-Thread und nimmt Ereignisse
ueber ``eventPosted`` entgegen - damit sind auch Aufrufe aus Worker-Threads
(Qt-QueuedConnection) sicher.

Echte Quellen:

* ``Agent.thinking_changed`` / ``tool_started`` / ``tool_finished`` /
  ``error_occurred``
* ``VoiceController.state_changed`` / ``level_updated``
* ``TTSEngine.speaking_changed`` / ``level_updated``
* ``SoundPlayer.track_changed`` / ``playback_state_changed`` /
  ``position_changed`` (lokale Musik via QMediaPlayer)

Nicht erfunden: Medieninformationen von Spotify/YouTube stehen nicht zur
Verfuegung, deshalb zeigt die Bar fuer diese Quellen keinen MUSIC-Zustand.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from jarvis.gui.dynamic_bar.bar import DynamicBar
from jarvis.gui.dynamic_bar.events import BarEvent, EventKind, view_for
from jarvis.gui.dynamic_bar.state import BarState, BarStateMachine, BarView
from jarvis.utils.logger import log


def _clip(text: str, limit: int = 300) -> str:
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        value = value[: limit - 1].rstrip() + "…"
    return value


class DynamicBarController(QObject):
    """Uebersetzt Jarvis-Signale in Dynamic-Bar-Zustaende."""

    # Ereignis-Eingang: immer ueber dieses Signal posten, damit auch
    # Aufrufe aus Fremd-Threads im GUI-Thread landen.
    eventPosted = Signal(object)
    # Ergebnis des asynchronen Lautstaerke-Lesens.
    volumeRead = Signal(object)

    # Werkzeuge, deren Ergebnis die SYSTEM-Masterlautstaerke veraendert.
    _SYSTEM_VOLUME_TOOLS = frozenset({"set_system_volume", "mute_system"})
    _APP_VOLUME_TOOLS = frozenset({
        "set_app_volume", "set_active_window_volume", "mute_app",
    })
    _APP_TOOLS = frozenset({"open_app"})
    _APP_LAUNCH_ACTIONS = frozenset({"open", "start"})
    _MEDIA_CONTROL_ACTIONS = frozenset({
        "play_pause", "play", "pause", "stop", "next", "previous",
        "forward", "back", "volume_up", "volume_down", "mute",
    })
    _MEDIA_VOLUME_ACTIONS = frozenset({"volume_up", "volume_down", "mute"})
    _MEDIA_GROUP_ACTIONS = _MEDIA_CONTROL_ACTIONS | frozenset({
        "play_music", "play_local", "pause_local", "resume_local",
        "stop_local", "next_local", "seek",
    })
    _WINDOW_SUCCESS_ACTIONS = frozenset({
        "focus", "maximize", "minimize", "restore", "close",
        "move_to_monitor", "move_resize", "move_windows_to_monitor",
        "always_on_top", "fullscreen", "switch_window", "show_desktop",
    })
    # Gruppen-Action -> Verhalten/Titel des alten Einzel-Tools.
    _GROUP_ACTION_EQUIV = {
        ("app", "open_url"): "open_url",
        ("app", "open_path"): "open_path",
        ("files", "copy"): "copy_file",
        ("files", "rename"): "rename_file",
        ("files", "recycle"): "move_to_recycle_bin",
        ("files", "zip"): "zip_files",
        ("files", "unzip"): "unzip_file",
        ("files", "create_folder"): "create_folder",
        ("files", "write"): "write_file",
        ("files", "append"): "append_file",
        ("memory", "take_note"): "take_note",
        ("system", "power"): "power_action",
        ("system", "lock"): "lock_computer",
        ("system", "wallpaper"): "set_wallpaper",
        ("system", "theme"): "set_theme",
        ("screen", "screenshot"): "screenshot",
        ("screen", "set_brightness"): "set_brightness",
        ("screen", "adjust_brightness"): "adjust_brightness",
    }
    _ACTION_TOOLS = frozenset({
        "open_url", "open_path", "play_music", "screenshot", "type_text",
        "press_key", "click", "move_mouse", "scroll", "window_control",
        "copy_file", "rename_file", "move_to_recycle_bin", "zip_files",
        "unzip_file", "create_folder", "write_file", "append_file",
        "take_note", "set_focus_mode", "power_action", "lock_computer",
        "set_wallpaper", "set_theme", "set_brightness", "adjust_brightness",
    })
    _TOOL_TITLES = {
        "open_url": "Webseite geöffnet",
        "open_path": "Pfad geöffnet",
        "play_music": "Wiedergabe gestartet",
        "screenshot": "Screenshot gespeichert",
        "type_text": "Text eingegeben",
        "press_key": "Taste gedrückt",
        "click": "Klick ausgeführt",
        "move_mouse": "Maus bewegt",
        "scroll": "Gescannt",
        "window_control": "Fenster angepasst",
        "copy_file": "Datei kopiert",
        "rename_file": "Datei umbenannt",
        "move_to_recycle_bin": "In den Papierkorb verschoben",
        "zip_files": "ZIP erstellt",
        "unzip_file": "ZIP entpackt",
        "create_folder": "Ordner erstellt",
        "write_file": "Datei geschrieben",
        "append_file": "Datei ergänzt",
        "take_note": "Notiz gespeichert",
        "set_focus_mode": "Fokusmodus gesetzt",
        "power_action": "Systemaktion ausgeführt",
        "lock_computer": "PC gesperrt",
        "set_wallpaper": "Hintergrund geändert",
        "set_theme": "Theme geändert",
        "set_brightness": "Helligkeit gesetzt",
        "adjust_brightness": "Helligkeit gesetzt",
    }

    def __init__(self, bar: Optional[DynamicBar] = None, settings=None,
                 parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._bar = bar
        self._settings = settings
        self._machine = BarStateMachine()
        self._enabled = True

        self._listening = False
        self._listening_detail = ""
        self._processing = False
        self._processing_detail = ""
        self._speaking = False
        self._speaking_detail = ""

        self._music: Optional[BarView] = None
        self._music_meta: Dict[str, Any] = {}
        self._music_playing = False

        # FIFO je Werkzeugname: parallele Gruppenaufrufe (z.B. zweimal
        # "files" mit verschiedenen Aktionen) behalten ihre Argumente.
        self._last_args: Dict[str, List[Dict[str, Any]]] = {}
        self._volume_seq = 0
        self._last_position_ts = 0.0
        self._user_text = ""
        self._known_volume: Optional[tuple] = None
        self._volume_watch_warned = False

        self._expiry = QTimer(self)
        self._expiry.setSingleShot(True)
        self._expiry.timeout.connect(self._on_expiry)

        # Systemlautstaerke auch bei Medien-Tasten und fremden Apps bemerken.
        # Nur mit echtem Fenster starten (offscreen-Tests brauchen kein COM).
        self._volume_watch = QTimer(self)
        self._volume_watch.setInterval(2000)
        self._volume_watch.timeout.connect(self._watch_system_volume)
        if self._bar is not None:
            self._volume_watch.start()

        self.eventPosted.connect(self.handle_event, Qt.ConnectionType.QueuedConnection)
        self.volumeRead.connect(self._on_volume_read, Qt.ConnectionType.QueuedConnection)

        if self._bar is not None:
            self._bar.apply(self._machine.current())

    # ------------------------------------------------------------------
    # Oeffentliche Schnittstelle
    # ------------------------------------------------------------------
    @property
    def bar(self) -> Optional[DynamicBar]:
        return self._bar

    @property
    def state(self) -> BarState:
        return self._machine.current().state

    @property
    def view(self) -> BarView:
        return self._machine.current()

    def post(self, event: BarEvent) -> None:
        """Thread-sicher: Ereignis in den GUI-Thread einreihen."""
        if not self._enabled:
            return
        self.eventPosted.emit(event)

    def notify(self, title: str, text: str = "") -> None:
        """Kurze Benachrichtigung (z. B. Guardian-Warnung)."""
        self.flash(BarView(BarState.NOTIFICATION, title=title, detail=text,
                           icon="info"))

    def flash(self, view: BarView, ttl_ms: Optional[int] = None) -> None:
        """Kurzzustand anzeigen; danach kehrt die Bar zum Basisbild zurueck."""
        if not self._enabled:
            return
        self._machine.flash(view, ttl_ms=ttl_ms)
        self._expiry.start(max(120, self._machine.remaining_ms()))
        self._refresh()

    def reset(self) -> None:
        self._listening = False
        self._processing = False
        self._speaking = False
        self._user_text = ""
        self._music = None
        self._music_meta = {}
        self._music_playing = False
        self._machine.clear()
        self._expiry.stop()
        self._recompute_base()

    # ------------------------------------------------------------------
    # Gespraechszustaende
    # ------------------------------------------------------------------
    @Slot(bool)
    def set_listening(self, active: bool, detail: str = "") -> None:
        if not self._enabled:
            return
        active = bool(active)
        if self._listening == active and (not detail or detail == self._listening_detail):
            return
        self._listening = active
        if detail:
            self._listening_detail = detail
        if active:
            # Neue Spracheingabe: den Text der vorherigen Frage verwerfen.
            self._user_text = ""
            self._listening_detail = detail or ""
            # Neue Gespraechsaktivitaet hat Vorrang vor einem Kurzbild
            # (z. B. App-Start), sonst bliebe die Listening-Anzeige verdeckt.
            self._clear_transient()
        self._recompute_base()

    @Slot(bool)
    def set_processing(self, active: bool, detail: str = "") -> None:
        if not self._enabled:
            return
        active = bool(active)
        if self._processing == active and (not detail or detail == self._processing_detail):
            return
        was_active = self._processing
        self._processing = active
        if detail:
            self._processing_detail = detail
        if not active:
            self._processing_detail = ""
        else:
            # Neuer Auftrag: nicht den gesprochenen Text des vorherigen zeigen.
            if not was_active and not detail:
                self._user_text = ""
            self._clear_transient()
        self._recompute_base()

    @Slot(bool)
    def set_speaking(self, speaking: bool, detail: str = "") -> None:
        if not self._enabled:
            return
        speaking = bool(speaking)
        if self._speaking == speaking and (not detail or detail == self._speaking_detail):
            return
        self._speaking = speaking
        self._speaking_detail = detail or ""
        if speaking:
            self._clear_transient()
        self._recompute_base()

    @Slot(str)
    def on_voice_state(self, state: str) -> None:
        state = str(state or "")
        if state == "listening":
            self.set_processing(False)
            self.set_listening(True)
        elif state == "transcribing":
            self.set_listening(False)
            self.set_processing(True, "Transkribiere …")
        else:
            self.set_listening(False)
            self.set_processing(False)

    @Slot(str)
    def on_user_transcript(self, text: str) -> None:
        """Zeigt den erkannten gesprochenen Text waehrend der Verarbeitung."""
        if not self._enabled:
            return
        text = _clip(text, 240)
        if not text:
            return
        self._user_text = text
        if self._processing:
            self._processing_detail = f"\u201e{text}\u201c"
            self._recompute_base()
        elif self._listening:
            self._listening_detail = f"\u201e{text}\u201c"
            self._recompute_base()
        else:
            # Kein Gespraechszustand aktiv (z. B. sehr schneller Befehl):
            # den Text trotzdem kurz sichtbar machen.
            self.flash(BarView(BarState.NOTIFICATION, title="Du hast gesagt",
                               detail=text, icon="mic"))

    @Slot(float)
    def push_input_level(self, level: float) -> None:
        if self._bar is not None and self._enabled:
            self._bar.set_input_level(level)

    @Slot(float)
    def push_output_level(self, level: float) -> None:
        if self._bar is not None and self._enabled:
            self._bar.set_output_level(level)

    # ------------------------------------------------------------------
    # Werkzeuge
    # ------------------------------------------------------------------
    @staticmethod
    def _action_of(args: Dict[str, Any]) -> str:
        return str((args or {}).get("action") or "").strip().lower()

    @classmethod
    def _is_app_launch(cls, name: str, args: Dict[str, Any]) -> bool:
        name = str(name or "")
        return name in cls._APP_TOOLS or (
            name == "app" and cls._action_of(args) in cls._APP_LAUNCH_ACTIONS)

    @classmethod
    def _is_system_volume_change(cls, name: str, args: Dict[str, Any]) -> bool:
        name = str(name or "")
        if name in cls._SYSTEM_VOLUME_TOOLS:
            return True
        return name == "volume" and cls._action_of(args) in ("set_volume", "mute")

    @classmethod
    def _action_equiv(cls, name: str, args: Dict[str, Any]) -> str:
        """Altes Einzel-Tool fuer Gruppen-Actions (sonst der Name selbst)."""
        name = str(name or "")
        action = cls._action_of(args)
        if name == "window":
            return "window_control" if action in cls._WINDOW_SUCCESS_ACTIONS else name
        return cls._GROUP_ACTION_EQUIV.get((name, action), name)

    @Slot(str, dict)
    def on_tool_started(self, name: str, arguments: dict) -> None:
        if not self._enabled:
            return
        args = dict(arguments or {})
        self._last_args.setdefault(str(name), []).append(args)
        if self._is_app_launch(str(name), args):
            app = self._app_name(args)
            self.flash(BarView(
                BarState.APP_LAUNCH, title=app or "Anwendung",
                detail="Wird gestartet …", icon="open",
                meta={"app": app}, ttl_ms=12000,
            ))

    @Slot(str, bool, str)
    def on_tool_finished(self, name: str, ok: bool, detail: str) -> None:
        if not self._enabled:
            return
        name = str(name or "")
        pending_args = self._last_args.get(name)
        args = pending_args.pop(0) if pending_args else {}
        if pending_args is not None and not pending_args:
            self._last_args.pop(name, None)
        text = _clip(detail)
        action = self._action_of(args)

        if self._is_app_launch(name, args):
            app = self._app_name(args) or "Anwendung"
            if ok:
                self.flash(BarView(
                    BarState.APP_LAUNCH, title=app,
                    detail=text or "Gestartet", icon="open",
                    meta={"app": app},
                ))
            else:
                self.flash(BarView(
                    BarState.ERROR, title="Start fehlgeschlagen",
                    detail=text or f"{app} konnte nicht geöffnet werden.",
                    icon="info",
                ))
            return

        if self._is_system_volume_change(name, args):
            if ok:
                self._request_system_volume()
            else:
                self.flash(BarView(
                    BarState.ERROR, title="Lautstärke",
                    detail=text or "Lautstärke konnte nicht geändert werden.",
                    icon="info",
                ))
            return

        if name == "media_control" or (
                name == "media" and action in self._MEDIA_GROUP_ACTIONS):
            if action in self._MEDIA_VOLUME_ACTIONS:
                if ok:
                    self._request_system_volume()
                else:
                    self.flash(BarView(
                        BarState.ERROR, title="Lautstärke", detail=text,
                        icon="info"))
                return
            if ok:
                title = ("Wiedergabe gestartet"
                         if action in ("play_music", "play_local", "resume_local")
                         else "Wiedergabe gesteuert")
                self.flash(BarView(
                    BarState.SUCCESS, title=title, detail=text, icon="play"))
            else:
                title = ("Wiedergabe fehlgeschlagen"
                         if action in ("play_music", "play_local")
                         else "Mediensteuerung fehlgeschlagen")
                self.flash(BarView(
                    BarState.ERROR, title=title,
                    detail=text, icon="info"))
            return

        if name == "notify":
            if ok:
                title = str(args.get("title") or "Hinweis")
                body = str(args.get("text") or "")
                self.flash(BarView(
                    BarState.NOTIFICATION, title=title, detail=body,
                    icon="info"))
            return

        if name == "play_music":
            if ok:
                self.flash(BarView(
                    BarState.SUCCESS, title="Wiedergabe gestartet",
                    detail=text, icon="play"))
            else:
                self.flash(BarView(
                    BarState.ERROR, title="Wiedergabe fehlgeschlagen",
                    detail=text, icon="info"))
            return

        if not ok:
            self.flash(BarView(
                BarState.ERROR, title="Aktion fehlgeschlagen",
                detail=text or name, icon="info"))
            return

        # Lesende Werkzeuge bleiben ruhig; sichtbare Aktionen bestaetigen kurz.
        # Gruppen-Actions werden wie ihr altes Einzel-Tool behandelt.
        equiv = self._action_equiv(name, args)
        if equiv in self._ACTION_TOOLS:
            self.flash(BarView(
                BarState.SUCCESS,
                title=self._TOOL_TITLES.get(
                    equiv, equiv.replace("_", " ").title()),
                detail=text, icon="check",
            ))

    @Slot(str)
    def on_agent_error(self, message: str) -> None:
        self.flash(BarView(
            BarState.ERROR, title="Jarvis-Fehler",
            detail=_clip(message), icon="info"))

    # ------------------------------------------------------------------
    # Musik (lokaler QMediaPlayer in jarvis.utils.sound)
    # ------------------------------------------------------------------
    @Slot(str, str, int)
    def on_track_changed(self, title: str, artist: str,
                         duration_ms: int) -> None:
        if not self._enabled:
            return
        self._music_meta = {
            "title": str(title or ""),
            "artist": str(artist or ""),
            "duration_ms": max(0, int(duration_ms or 0)),
            "position_ms": 0,
        }
        self._music_playing = True
        self._refresh_music(force=True)

    @Slot(str)
    def on_playback_state(self, state: str) -> None:
        if not self._enabled:
            return
        state = str(state or "")
        if state == "playing":
            self._music_playing = True
            self._refresh_music(force=True)
        elif state == "paused":
            self._music_playing = False
            self._refresh_music(force=True)
        else:
            self.clear_music()

    @Slot(int, int)
    def on_position_changed(self, position_ms: int, duration_ms: int) -> None:
        if not self._enabled or not self._music_meta:
            return
        self._music_meta["position_ms"] = max(0, int(position_ms or 0))
        if duration_ms:
            self._music_meta["duration_ms"] = max(0, int(duration_ms))
        # QMediaPlayer meldet sehr oft; 4 Anzeigen pro Sekunde genuegen.
        now = time.monotonic()
        if now - self._last_position_ts < 0.25:
            return
        self._last_position_ts = now
        self._refresh_music()

    def clear_music(self) -> None:
        if self._music is None and not self._music_meta:
            return
        self._music = None
        self._music_meta = {}
        self._music_playing = False
        self._recompute_base()

    def _refresh_music(self, force: bool = False) -> None:
        title = str(self._music_meta.get("title") or "").strip()
        if not title:
            # Ohne echte Metadaten keinen MUSIC-Zustand vortaeuschen.
            if self._music is not None:
                self.clear_music()
            return
        duration = int(self._music_meta.get("duration_ms", 0) or 0)
        position = int(self._music_meta.get("position_ms", 0) or 0)
        progress = (position / duration) if duration > 0 else 0.0
        self._music = BarView(
            BarState.MUSIC,
            title=title,
            detail=str(self._music_meta.get("artist") or ""),
            progress=max(0.0, min(1.0, progress)),
            icon="play" if self._music_playing else "stop",
            meta={
                "playing": self._music_playing,
                "position_ms": position,
                "duration_ms": duration,
            },
        )
        self._recompute_base()

    # ------------------------------------------------------------------
    # Systemlautstaerke (echter Wert, asynchron gelesen)
    # ------------------------------------------------------------------
    def _request_system_volume(self, watch: bool = False) -> None:
        self._volume_seq += 1
        seq = self._volume_seq
        threading.Thread(
            target=self._read_system_volume, args=(seq, watch), daemon=True,
            name="JarvisBarVolume",
        ).start()

    @Slot()
    def _watch_system_volume(self) -> None:
        self._request_system_volume(watch=True)

    def _read_system_volume(self, seq: int, watch: bool = False) -> None:
        event: Optional[BarEvent]
        try:
            # Tastendruecke greifen kurz versetzt; COM pro Thread initialisieren.
            time.sleep(0.16)
            try:
                import comtypes
                comtypes.CoInitialize()
            except Exception:
                pass
            from jarvis.tools.app_control_extra import get_system_volume

            ok, message = get_system_volume()
            match = re.search(r"(\d{1,3})\s*%", str(message or ""))
            if not ok or match is None:
                raise RuntimeError(str(message or "kein Messwert"))
            value = max(0, min(100, int(match.group(1))))
            muted = "stumm" in str(message or "").lower()
            event = BarEvent.volume(value, muted=muted)
            event.meta["watch"] = bool(watch)
            self._volume_watch_warned = False
        except Exception as exc:
            event = None
            if watch:
                # Die Ueberwachung darf das Log nicht alle 2 s fluten.
                if not self._volume_watch_warned:
                    self._volume_watch_warned = True
                    log.info("Dynamic Bar: Lautstärke-Überwachung inaktiv: %s", exc)
            else:
                log.info("Dynamic Bar: Systemlautstärke nicht lesbar: %s", exc)
                event = BarEvent.notification(
                    "Lautstärke",
                    "Die Systemlautstärke konnte nicht gelesen werden.",
                )
        finally:
            try:
                import comtypes
                comtypes.CoUninitialize()
            except Exception:
                pass
        if seq == self._volume_seq and event is not None:
            self.volumeRead.emit(event)

    @Slot(object)
    def _on_volume_read(self, event: object) -> None:
        if not isinstance(event, BarEvent):
            return
        key = (int(round(float(event.value))), bool(event.muted))
        watch = bool(event.meta.get("watch"))
        if watch:
            # Erstmessung nur als Vergleichswert merken, nicht einblenden.
            if self._known_volume is None:
                self._known_volume = key
                return
            if key == self._known_volume:
                return
        self._known_volume = key
        self.post(event)

    # ------------------------------------------------------------------
    # Intern
    # ------------------------------------------------------------------
    @Slot(object)
    def handle_event(self, event: object) -> None:
        if not self._enabled or not isinstance(event, BarEvent):
            return
        kind = event.kind
        if kind == EventKind.IDLE:
            self.reset()
        elif kind == EventKind.LISTENING:
            self.set_listening(bool(event.meta.get("active", True)), event.detail)
        elif kind == EventKind.PROCESSING:
            self.set_processing(bool(event.meta.get("active", True)), event.detail)
        elif kind == EventKind.SPEAKING:
            self.set_speaking(bool(event.meta.get("active", True)), event.detail)
        elif kind == EventKind.MUSIC:
            if event.meta.get("active", True) and event.title:
                self._music_meta = {
                    "title": event.title,
                    "artist": event.detail,
                    "duration_ms": int(event.meta.get("duration_ms", 0) or 0),
                    "position_ms": int(event.meta.get("position_ms", 0) or 0),
                }
                self._music_playing = bool(event.meta.get("playing", True))
                self._refresh_music(force=True)
            else:
                self.clear_music()
        else:
            self.flash(view_for(event))

    def _on_expiry(self) -> None:
        if self._machine.expire():
            self._refresh()

    def _clear_transient(self) -> None:
        """Kurzbild beenden, wenn eine neue Gespraechsaktivitaet beginnt."""
        self._machine.clear()
        try:
            self._expiry.stop()
        except RuntimeError:
            pass

    def _recompute_base(self) -> None:
        if self._speaking:
            view = BarView(BarState.SPEAKING, title="Jarvis spricht",
                           detail=self._speaking_detail)
        elif self._processing:
            detail = self._processing_detail or (
                f"\u201e{self._user_text}\u201c" if self._user_text else "")
            view = BarView(BarState.PROCESSING, title="Verarbeite …",
                           detail=detail)
        elif self._listening:
            view = BarView(BarState.LISTENING, title="Höre zu",
                           detail=self._listening_detail)
        elif self._music is not None:
            view = self._music
        else:
            view = BarView(BarState.IDLE, title="Jarvis")
        self._machine.set_base(view)
        self._refresh()

    def _refresh(self) -> None:
        if self._bar is not None and self._enabled:
            self._bar.apply(self._machine.current())

    # ------------------------------------------------------------------
    @staticmethod
    def _app_name(args: Dict[str, Any]) -> str:
        for key in ("name", "app", "application", "program", "target", "path"):
            value = args.get(key)
            if value:
                return str(value).strip()
        return ""

    def set_hide_when_idle(self, value: bool) -> None:
        if self._bar is not None:
            self._bar.set_hide_when_idle(bool(value))

    def shutdown(self) -> None:
        """Verbindungen stilllegen und Fenster schliessen."""
        self._enabled = False
        try:
            self._expiry.stop()
            self._volume_watch.stop()
        except RuntimeError:
            pass
        if self._bar is not None:
            try:
                self._bar.shutdown()
            except RuntimeError:
                pass
