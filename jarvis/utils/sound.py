"""Kleine Soundeffekt-Wiedergabe (MP3/WAV) ohne die GUI zu blockieren."""
from __future__ import annotations

import os
import time
from typing import Optional

from PySide6.QtCore import QObject, QUrl, Signal

from jarvis.utils.logger import log

PLAYING_CONFIRM_MS = 500

_PLAYER: Optional["SoundPlayer"] = None


def get_player() -> Optional["SoundPlayer"]:
    """Liefert den zentralen SoundPlayer (GUI-Thread) - wird von main_window gesetzt."""
    return _PLAYER


def set_player(player: Optional["SoundPlayer"]) -> None:
    """Setzt den zentralen SoundPlayer (GUI-Thread, wird von main_window beim Start gemacht)."""
    global _PLAYER
    _PLAYER = player


class SoundPlayer(QObject):
    # Medieninformationen der lokalen Wiedergabe (QMediaPlayer). Nur der
    # lokale Player liefert echte Metadaten; Spotify/YouTube bleiben aussen vor.
    track_changed = Signal(str, str, int)        # Titel, Interpret, Dauer (ms)
    playback_state_changed = Signal(str)         # "playing"|"paused"|"stopped"
    position_changed = Signal(int, int)          # Position, Dauer (ms)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._player = None
        self._duration_ms = 0
        self._current_path = ""
        self._last_position_emit = 0.0
        self._audio = None
        self._playlist: list = []
        self._index: int = 0
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
            self._player = QMediaPlayer(self)
            self._audio = QAudioOutput(self)
            self._player.setAudioOutput(self._audio)
            self._audio.setVolume(1.0)
            self._player.errorOccurred.connect(self._on_player_error)
            self._player.playbackStateChanged.connect(self._on_playback_state_changed)
            self._player.mediaStatusChanged.connect(self._on_media_status)
            self._player.metaDataChanged.connect(self._emit_metadata)
            self._player.positionChanged.connect(self._on_position_changed)
            self._player.durationChanged.connect(self._on_duration_changed)
        except Exception as exc:
            log.warning("QtMultimedia nicht verfuegbar, Sounds deaktiviert: %s", exc)
            self._player = None

    def _on_player_error(self, error, message: str = "") -> None:
        log.warning("Sound-Wiedergabefehler (%s): %s", error, message)

    # ------------------------------------------------------------------
    # Medien-Signale fuer die Dynamic Bar (nur echte Player-Daten)
    # ------------------------------------------------------------------
    def _on_playback_state_changed(self, state) -> None:
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            if state == QMediaPlayer.PlaybackState.PlayingState:
                name = "playing"
            elif state == QMediaPlayer.PlaybackState.PausedState:
                name = "paused"
            else:
                name = "stopped"
        except Exception:
            return
        if name == "playing":
            self._emit_metadata()
        self.playback_state_changed.emit(name)

    def _on_media_status(self, status) -> None:
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            if status in (QMediaPlayer.MediaStatus.LoadedMedia,
                          QMediaPlayer.MediaStatus.BufferedMedia):
                self._emit_metadata()
        except Exception:
            pass

    @staticmethod
    def _meta_text(meta, *keys: str) -> str:
        """Liest den ersten vorhandenen Metadaten-Text (Qt6-Schluessel)."""
        if not meta:
            return ""
        try:
            from PySide6.QtMultimedia import QMediaMetaData
        except Exception:
            return ""
        for key in keys:
            try:
                enum_key = getattr(QMediaMetaData.Key, key)
                value = meta.value(enum_key)
            except Exception:
                continue
            if value:
                return str(value).strip()
        return ""

    def _emit_metadata(self) -> None:
        """Sendet Titel/Interpret der lokalen Datei (Dateiname als Fallback)."""
        title = ""
        artist = ""
        try:
            meta = self._player.metaData() if self._player is not None else None
            title = self._meta_text(meta, "Title")
            artist = self._meta_text(meta, "ContributingArtist", "AlbumArtist",
                                     "LeadPerformer", "Author")
        except Exception:
            pass
        if not title and self._current_path:
            title = os.path.splitext(os.path.basename(self._current_path))[0]
        if not title:
            return
        self.track_changed.emit(title, artist, int(self._duration_ms))

    def _on_duration_changed(self, duration) -> None:
        self._duration_ms = max(0, int(duration or 0))
        self.position_changed.emit(0, self._duration_ms)

    def _on_position_changed(self, position) -> None:
        now = time.monotonic()
        if now - self._last_position_emit < 0.25:
            return
        self._last_position_emit = now
        self.position_changed.emit(int(position or 0), int(self._duration_ms))

    @property
    def available(self) -> bool:
        return self._player is not None

    def is_playing(self) -> bool:
        if self._player is None:
            return False
        try:
            from PySide6.QtMultimedia import QMediaPlayer
            return self._player.playbackState() == QMediaPlayer.PlayingState
        except Exception:
            return False

    def _confirm_playing(self, timeout_ms: int = PLAYING_CONFIRM_MS) -> bool:
        """Wartet asynchron darauf, dass die Wiedergabe wirklich startet.

        Wird ueber ``mediaStatusChanged`` signalisiert - kein ``processEvents()``
        und kein Pollen. Ein verschachtelter Event-Loop im GUI-Thread (wie
        frueher) verursachte Re-Entrancy: zeitgleich ausgeloeste Ereignisse
        wurden mitten in der laufenden Wake-Behandlung verarbeitet, was
        sporadisch zu Abstuerzen und Haengern fuehrte.
        """
        from PySide6.QtCore import QEventLoop, QTimer
        from PySide6.QtMultimedia import QMediaPlayer

        state = self._player.playbackState()
        if state == QMediaPlayer.PlayingState:
            return True
        if self._player.error() != QMediaPlayer.Error.NoError:
            log.warning("Sound-Wiedergabe fehlgeschlagen: %s",
                        self._player.errorString())
            return False

        # Eigenen Loop nur fuer dieses Warten starten. Der Rest der
        # Event-Verarbeitung laeuft normal weiter (der Loop ist eine
        # QEventLoop, keine processEvents()-Rekursion).
        loop = QEventLoop()
        done = {"ok": False}

        def _finished(status) -> None:  # noqa: N802
            if status == QMediaPlayer.MediaStatus.PlayingStatus:
                done["ok"] = True
                loop.quit()

        self._player.mediaStatusChanged.connect(_finished)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        try:
            timeout.start(max(1, int(timeout_ms)))
            loop.exec()
        finally:
            timeout.stop()
            try:
                self._player.mediaStatusChanged.disconnect(_finished)
            except (RuntimeError, TypeError):
                pass

        if done["ok"]:
            return True
        if self._player.error() != QMediaPlayer.Error.NoError:
            log.warning("Sound-Wiedergabe fehlgeschlagen: %s",
                        self._player.errorString())
            return False
        log.warning("Sound-Wiedergabe nicht gestartet (Zeitlimit)")
        return False

    def _start(self, path: str) -> bool:
        """Startet eine Wiedergabe fuer den gegebenen Pfad (ohne Playlist-Reset)."""
        if not path or not os.path.isfile(path):
            return False
        self._current_path = os.path.abspath(path)
        self._duration_ms = 0
        self._last_position_emit = 0.0
        if self._player is None:
            if path.lower().endswith(".wav"):
                try:
                    import winsound
                    result = winsound.PlaySound(
                        path, winsound.SND_FILENAME | winsound.SND_ASYNC
                    )
                    if result is None or result:
                        return True
                    log.warning("winsound meldete einen Fehler fuer %s", path)
                    return False
                except Exception:
                    return False
            return False
        try:
            self._player.stop()
            self._player.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
            self._player.play()
        except Exception as exc:
            log.warning("Sound konnte nicht abgespielt werden: %s", exc)
            return False
        return True

    def play(self, path: str) -> bool:
        """Spielt eine Datei ab (MP3/WAV o.ae.) und setzt die Playlist auf diese Datei."""
        if not self._start(path):
            return False
        self._playlist = [str(path)]
        self._index = 0
        return self._confirm_playing()

    def play_file(self, path: str) -> bool:
        """Abwaertskompatibel: spielt eine Sound-Datei ab (Playlist wird gesetzt)."""
        return self.play(path)

    def pause(self) -> bool:
        """Musik (bzw. Sound) pausieren."""
        if self._player is None:
            return False
        try:
            self._player.pause()
        except Exception as exc:
            log.warning("Sound konnte nicht pausiert werden: %s", exc)
            return False
        return True

    def resume(self) -> bool:
        """Fortsetzen der Wiedergabe (Play nach Pause)."""
        if self._player is None:
            return False
        try:
            self._player.play()
        except Exception as exc:
            log.warning("Sound konnte nicht fortgesetzt werden: %s", exc)
            return False
        return True

    def stop(self) -> bool:
        """Wiedergabe stoppen."""
        if self._player is None:
            return False
        try:
            self._player.stop()
        except Exception as exc:
            log.warning("Sound konnte nicht gestoppt werden: %s", exc)
            return False
        return True

    def next(self) -> bool:
        """Naechsten Titel in der Playlist abspielen; False bei Ende/Nix-Playlist."""
        if not self._playlist:
            return False
        self._index += 1
        if self._index >= len(self._playlist):
            self.stop()
            return False
        if not self._start(self._playlist[self._index]):
            return False
        return self._confirm_playing()
