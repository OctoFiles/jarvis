"""ffmpeg-Hilfen: finden, Tonhoehe und Waerme anpassen.

Jarvis bringt ffmpeg nicht mit. Ist es nicht im PATH, wird das von
``imageio-ffmpeg`` mitgelieferte Binary genutzt (pip-Abhaengigkeit). Damit
funktioniert Edge TTS (MP3 -> WAV) auch ohne Systeminstallation, und der Klang
laesst sich fuer jede Engine nachtraeglich bearbeiten.

Beides (Tonhoehe und Waerme) passiert in **einem** ffmpeg-Durchlauf, damit die
Stimme nicht mehrfach neu berechnet wird.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import wave

from jarvis.utils.logger import log

_cached_ffmpeg = None


def find_ffmpeg() -> str:
    """Pfad zu ffmpeg.exe oder "" wenn keins gefunden wurde."""
    global _cached_ffmpeg
    if _cached_ffmpeg is not None:
        return _cached_ffmpeg
    exe = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    if not exe:
        try:
            import imageio_ffmpeg

            exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            exe = ""
    if exe and not os.path.isfile(exe):
        exe = ""
    _cached_ffmpeg = exe or ""
    if not _cached_ffmpeg:
        log.warning("ffmpeg nicht gefunden - Edge TTS und Klang-Anpassung "
                    "sind deaktiviert (pip install imageio-ffmpeg).")
    return _cached_ffmpeg


def process_audio(src: str, dst: str, semitones: float = 0.0,
                  warmth: int = 0) -> bool:
    """Tonhoehe und/oder Waerme der WAV-Datei ``src`` anpassen.

    ``semitones`` verschiebt die Tonhoehe in Halbtoenen (negativ = tiefer),
    das Tempo bleibt gleich. ``warmth`` (0..100) hebt die Grundtoene an,
    daempft die harten Hoehen und verdichtet den Klang leicht - das macht eine
    Stimme weicher und weniger "kalt".
    """
    semitones = float(semitones or 0.0)
    w = max(0, min(int(warmth or 0), 100)) / 100.0
    if (not semitones and w <= 0.0) or not os.path.isfile(src):
        return False
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return False
    try:
        with wave.open(src, "rb") as fh:
            rate = fh.getframerate() or 22050
        filters = []
        if semitones:
            ratio = 2.0 ** (semitones / 12.0)
            tempo = max(0.5, min(2.0, 1.0 / ratio))
            filters += [
                f"asetrate={int(round(rate * ratio))}",
                f"aresample={rate}",
                f"atempo={tempo:.6f}",
            ]
        if w > 0.0:
            filters += [
                # Mehr Koerper / Bruststimme (Low-Shelf).
                f"lowshelf=f=200:g={6.0 * w:.2f}",
                # Etwas weniger "Nase"/Mulm.
                f"equalizer=f=500:t=q:w=1.1:g={-2.0 * w:.2f}",
                # Harte Mitten zuruecknehmen.
                f"equalizer=f=3000:t=q:w=1.4:g={-3.0 * w:.2f}",
                # Hoehen daempfen: nimmt die "Kaelte"/Schaerfe raus.
                f"highshelf=f=4200:g={-5.0 * w:.2f}",
                # Sanfte Kompression: gleichmaessiger, runder Klang.
                "acompressor=threshold=0.2:ratio=2:attack=15:"
                "release=250:knee=3:makeup=1.0",
                "alimiter=limit=0.95",
            ]
        tmp = dst + ".proc.wav"
        subprocess.run(
            [ffmpeg, "-y", "-i", src, "-af", ",".join(filters), "-ac", "1",
             "-c:a", "pcm_s16le", tmp],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=30, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if os.path.isfile(tmp) and os.path.getsize(tmp) > 100:
            os.replace(tmp, dst)
            return True
        _safe_remove(tmp)
        return False
    except Exception as exc:  # noqa: BLE001 - Klang ist optional
        _safe_remove(dst + ".proc.wav")
        log.warning("Klang-Anpassung fehlgeschlagen: %s", exc)
        return False


def pitch_shift(src: str, dst: str, semitones: float) -> bool:
    """Nur die Tonhoehe verschieben (Tempo bleibt gleich)."""
    return process_audio(src, dst, semitones=semitones, warmth=0)


def add_warmth(src: str, dst: str, warmth: int) -> bool:
    """Nur die Waerme anpassen (0..100)."""
    return process_audio(src, dst, semitones=0.0, warmth=warmth)


def _safe_remove(path: str) -> None:
    try:
        if path and os.path.isfile(path):
            os.remove(path)
    except OSError:
        pass
