"""Natuerliche Microsoft-Neural-Stimmen ueber Edge TTS (kostenlos, braucht Internet).

Edge TTS synthetisiert ueber den Microsoft-Sprachdienst -> klingt fast wie ein
echter Mensch (deutlich natuerlicher als Piper). Ausgabe ist MP3 und wird mit
ffmpeg nach WAV konvertiert, damit winsound / die Web-Bridge es weiter abspielen
und streamen koennen. Bei Fehlern (z.B. offline) faellt Jarvis auf Piper zurueck.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import tempfile
import threading

from jarvis.utils.logger import log
from jarvis.tts.ffmpeg_util import find_ffmpeg

DEFAULT_VOICE = "de-DE-FlorianMultilingualNeural"
SYNTH_TIMEOUT = 15.0  # Sekunden; danach Fallback (verhindert Haenger bei Netzproblemen)
FFMPEG_TIMEOUT = 15.0
_missing_warned = False

# Verfuegbare deutsche Edge-TTS-Stimmen (Name, Beschreibung).
EDGE_VOICES = [
    ("de-DE-FlorianMultilingualNeural", "Florian – Jarvis-Stimme, männlich, warm"),
    ("de-DE-ConradNeural", "Conrad – männlich, tief (klassisch)"),
    ("de-DE-ChristophNeural", "Christoph – männlich, ruhig"),
    ("de-DE-KillianNeural", "Killian – männlich, klar"),
    ("de-DE-TanjaNeural", "Tanja – weiblich, freundlich"),
    ("de-DE-KatjaNeural", "Katja – weiblich, natürlich"),
    ("de-DE-AmalaNeural", "Amala – weiblich, multilingual"),
    ("de-AT-JonasNeural", "Jonas – österreichisch, männlich"),
    ("de-AT-IngridNeural", "Ingrid – österreichisch, weiblich"),
    ("de-CH-JanNeural", "Jan – schweizerisch, männlich"),
    ("de-CH-LeniNeural", "Leni – schweizerisch, weiblich"),
]


def available() -> bool:
    """Prueft, ob das edge-tts-Paket installiert ist."""
    global _missing_warned
    try:
        import edge_tts  # noqa: F401

        return True
    except ImportError:
        if not _missing_warned:
            _missing_warned = True
            log.warning("Paket 'edge-tts' fehlt - Edge TTS bleibt deaktiviert.")
        return False


class EdgeTTS:
    def __init__(self, voice: str = DEFAULT_VOICE) -> None:
        self.voice = voice or DEFAULT_VOICE

    def synthesize_to_wav(
        self, text: str, out_path: str, rate: int = 185,
        on_progress=None,
    ) -> bool:
        """Erzeugt eine WAV-Datei ueber Edge TTS. True bei Erfolg."""
        if not text or not available():
            return False

        def _notify(msg: str) -> None:
            if on_progress:
                try:
                    on_progress(msg)
                except Exception:
                    pass

        # rate (Wörter/min, Standard 185) -> Prozentabweichung fuer Edge.
        pct = int(round((rate - 185) * 0.6))
        pct = max(-60, min(100, pct))
        mp3_path = out_path + ".mp3"
        outcome: dict = {}

        async def _run() -> None:
            import edge_tts

            com = edge_tts.Communicate(text or "", self.voice, rate=f"{pct:+d}%")
            await com.save(mp3_path)

        def _runner() -> None:
            try:
                asyncio.run(asyncio.wait_for(_run(), SYNTH_TIMEOUT))
                outcome["ok"] = True
            except Exception as exc:  # noqa: BLE001
                outcome["err"] = exc
            finally:
                if outcome.pop("abandoned", False):
                    try:
                        if os.path.isfile(mp3_path):
                            os.remove(mp3_path)
                    except OSError:
                        pass

        try:
            runner = threading.Thread(target=_runner, daemon=True, name="edge-tts")
            runner.start()
            runner.join(timeout=SYNTH_TIMEOUT + 5.0)
            if runner.is_alive():
                outcome["abandoned"] = True
                _notify("Edge TTS hat das Zeitlimit überschritten - nutze Fallback.")
                return False
            if isinstance(outcome.get("err"), TimeoutError):
                _notify("Edge TTS hat das Zeitlimit überschritten - nutze Fallback.")
                return False
            if outcome.get("err"):
                raise outcome["err"]
            if not outcome.get("ok"):
                _notify("Edge TTS hat keine Audiodaten geliefert.")
                return False
            if not (os.path.isfile(mp3_path) and os.path.getsize(mp3_path) > 1000):
                _notify("Edge TTS hat keine Audiodaten geliefert.")
                return False

            ffmpeg = find_ffmpeg()
            if not ffmpeg:
                _notify("ffmpeg fehlt - Edge TTS nicht verfuegbar.")
                return False
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                subprocess.run(
                    [ffmpeg, "-y", "-i", mp3_path, "-ar", "22050", "-ac", "1",
                     "-f", "wav", out_path],
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    timeout=FFMPEG_TIMEOUT, check=True, creationflags=creationflags,
                )
            except Exception as exc:  # noqa: BLE001
                stderr = getattr(exc, "stderr", None)
                if isinstance(stderr, (bytes, bytearray)):
                    detail = stderr.decode("utf-8", "replace").strip()[-400:]
                else:
                    detail = str(stderr or "").strip()[-400:]
                if detail:
                    log.warning("ffmpeg Konvertierung fehlgeschlagen: %s", detail)
                _notify(f"Edge TTS fehlgeschlagen: {exc}")
                return False

            return os.path.isfile(out_path) and os.path.getsize(out_path) > 100
        finally:
            try:
                if os.path.isfile(mp3_path):
                    os.remove(mp3_path)
            except OSError:
                pass


def synth_test(voice: str = DEFAULT_VOICE) -> str:
    """Kurzer Funktionstest (fuer Debug/Setup-Meldungen)."""
    out = os.path.join(tempfile.gettempdir(), "jarvis_edge_test.wav")
    ok = EdgeTTS(voice).synthesize_to_wav("Hallo, ich bin Jarvis.", out, rate=185)
    if ok:
        size = os.path.getsize(out)
        try:
            os.remove(out)
        except OSError:
            pass
        return f"Edge TTS ok ({voice}, {size} Bytes)"
    return f"Edge TTS nicht erreichbar ({voice})"