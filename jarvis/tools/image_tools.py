"""Bild-Erkennung: Jarvis analysiert Bilddateien ueber das Cloud-Vision-Modell.

Erkennt Objekte, Text, Stimmung und Kontext auf Bildern (Screenshots, Fotos,
Downloads). Ohne Cloud-Verbindung fallen wir auf lokale Bild-Metadaten
(Format, Groesse, dominante Farben, EXIF-Datum) zurueck.
"""
from __future__ import annotations

import base64
import glob
import os
import time
from pathlib import Path
from typing import Optional, Tuple

from jarvis.config.settings import Settings, screenshots_dir, workspace_dir
from jarvis.tools.safety import is_credential_path, is_dangerous_path
from jarvis.utils import platform_compat
from jarvis.utils.logger import log

# Unterstuetzte Formate -> MIME-Typ
_IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
}

# Ordner, in denen nach Bildern gesucht wird (Reihenfolge = Prioritaet)
_SEARCH_DIRS = (
    screenshots_dir(),
    os.path.join(os.path.expanduser("~"), "Downloads"),
    os.path.join(os.path.expanduser("~"), "Pictures"),
    os.path.join(os.path.expanduser("~"), "Bilder"),
    os.path.join(os.path.expanduser("~"), "Desktop"),
    os.path.join(os.path.expanduser("~"), "Schreibtisch"),
    os.path.join(os.path.expanduser("~"), "OneDrive", "Bilder"),
    os.path.join(os.path.expanduser("~"), "OneDrive", "Pictures"),
)

_MAX_BYTES = 4 * 1024 * 1024   # groessere Bilder verkleinern/vorher komprimieren


def _find_latest_image(folder: str) -> Optional[str]:
    """Neueste Bilddatei in einem Ordner finden."""
    best = None
    best_time = -1.0
    for ext in _IMAGE_MIME:
        for path in glob.glob(os.path.join(folder, "*" + ext)):
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                continue
            if mtime > best_time:
                best_time = mtime
                best = path
    return best


def find_image_file(name: str) -> Optional[str]:
    """Sucht ein Bild anhand eines Namens-Bestandteils in den Standardordnern.

    Gross-/Kleinschreibung egal; der Name muss als Teil des Dateinamens
    vorkommen. Bei mehreren Treffern gewinnt die neueste Datei.
    """
    needle = (name or "").strip().lower()
    if not needle:
        return None
    candidates = []
    for folder in _SEARCH_DIRS:
        if not os.path.isdir(folder):
            continue
        for ext in _IMAGE_MIME:
            candidates.extend(glob.glob(os.path.join(folder, "*" + ext)))
    matches = [p for p in candidates
               if needle in os.path.basename(p).lower()]
    if not matches:
        return None
    return max(matches, key=os.path.getmtime)


def _take_fresh_screenshot() -> Optional[str]:
    """Macht einen Screenshot des Hauptbildschirms (fuer 'Was ist jetzt zu sehen?')."""
    try:
        from datetime import datetime

        from jarvis.config.settings import medal_thumbnails_dir
        try:
            os.makedirs(medal_thumbnails_dir(), exist_ok=True)
            folder = medal_thumbnails_dir()
        except OSError:
            folder = screenshots_dir()
        path = os.path.join(
            folder, f"vision_{datetime.now():%Y%m%d_%H%M%S}.png")
        if platform_compat.IS_LINUX:
            # Linux/Wayland: spectacle/grim statt mss (mss liest nur X11).
            if platform_compat.grab_screen_to_file(path):
                return path
            log.warning("Frischer Screenshot fehlgeschlagen (kein Bildschirm-Werkzeug)")
            return None
        import mss
        import mss.tools

        with mss.mss() as sct:
            shot = sct.grab(sct.monitors[1])
            mss.tools.to_png(shot.rgb, shot.size, output=path)
        return path
    except Exception:
        log.exception("Frischer Screenshot fehlgeschlagen")
        return None


def _allowed_roots() -> list:
    roots = []
    extra = []
    try:
        from jarvis.config.settings import medal_thumbnails_dir
        extra.append(medal_thumbnails_dir())
    except Exception:
        pass
    for folder in list(_SEARCH_DIRS) + extra:
        try:
            roots.append(Path(folder).resolve())
        except OSError:
            continue
    try:
        roots.append(Path(workspace_dir()).resolve())
    except Exception:
        pass
    return roots


def _is_allowed_image_path(raw: str) -> bool:
    try:
        resolved = Path(raw).resolve()
    except (OSError, RuntimeError):
        return False
    if resolved.suffix.lower() not in _IMAGE_MIME:
        return False
    if is_dangerous_path(str(resolved)) or is_credential_path(str(resolved)):
        return False
    for root in _allowed_roots():
        if resolved == root or root in resolved.parents:
            return True
    return False


def _resolve_path(pfad: str) -> Tuple[Optional[str], str]:
    """Bildpfad auflösen: direkt, per Name suchen oder aktueller Bildschirm."""
    raw = (pfad or "").strip().strip('"')
    if raw and os.path.isfile(raw):
        if _is_allowed_image_path(raw):
            return raw, ""
        return None, (
            f"Diesen Pfad lese ich aus Sicherheitsgruenden nicht: '{raw}'. "
            "Erlaubt sind nur Bilddateien aus Downloads, Bilder, Schreibtisch, "
            "Screenshots oder dem Arbeitsverzeichnis."
        )
    if raw:
        hit = find_image_file(os.path.splitext(os.path.basename(raw))[0])
        if hit and _is_allowed_image_path(hit):
            return hit, ""
        # Auch ohne Endung als Volltext probieren ("bild urlaub.png").
        hit = find_image_file(raw)
        if hit and _is_allowed_image_path(hit):
            return hit, ""
        return None, (f"Ich konnte kein Bild mit dem Namen '{raw}' finden "
                      "(gesucht in Downloads, Bilder, Schreibtisch und Screenshots).")
    # Kein Pfad: frischen Screenshot vom aktuellen Bildschirm nehmen.
    fresh = _take_fresh_screenshot()
    if fresh and _is_allowed_image_path(fresh):
        return fresh, ""
    latest = _find_latest_image(screenshots_dir())
    if latest is None:
        # Notfalls das neueste Bild aus Downloads/Bilder/Desktop.
        for folder in _SEARCH_DIRS[1:]:
            latest = _find_latest_image(folder)
            if latest:
                break
    if latest is None:
        return None, "Ich konnte kein aktuelles Bild finden."
    if not _is_allowed_image_path(latest):
        return None, "Ich konnte kein zulaessiges Bild finden."
    return latest, ""


def _encode_image(path: str) -> Tuple[str, str, int]:
    """Bild als Data-URL kodieren; zu grosse Bilder vorher verkleinern."""
    from PIL import Image
    import io

    ext = os.path.splitext(path)[1].lower()
    mime = _IMAGE_MIME.get(ext, "image/png")
    size_bytes = os.path.getsize(path)

    if size_bytes <= _MAX_BYTES and mime != "image/gif":
        with open(path, "rb") as fh:
            data = fh.read()
    else:
        img = Image.open(path)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        max_side = 1600
        scale = min(1.0, max_side / max(img.size))
        if scale < 1.0:
            img = img.resize(
                (max(1, int(img.size[0] * scale)),
                 max(1, int(img.size[1] * scale))),
                Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        data = buf.getvalue()
        mime = "image/jpeg"

    b64 = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{b64}", mime, len(data)


def _local_description(path: str) -> str:
    """Fallback ohne Cloud: Metadaten + dominante Farben."""
    from PIL import Image
    img = Image.open(path)
    width, height = img.size
    fmt = img.format or os.path.splitext(path)[1].lstrip(".").upper()
    kb = os.path.getsize(path) // 1024
    taken = ""
    try:
        exif = img.getexif()
        dt = exif.get(306) or exif.get(36867)  # DateTime / DateTimeOriginal
        if dt:
            taken = f", aufgenommen {dt}"
    except Exception:
        pass
    small = img.convert("RGB").resize((64, 64))
    colors = sorted(small.getcolors(64 * 64) or [], reverse=True)[:3]
    names = []
    for _count, rgb in colors:
        r, g, b = rgb
        if max(r, g, b) > 200 and min(r, g, b) > 180:
            name = "hell/weiss"
        elif max(r, g, b) < 60:
            name = "dunkel/schwarz"
        elif abs(r-g) < 30 and abs(g-b) < 30:
            name = "grau"
        elif r > g and r > b:
            name = "rot/orange" if g > b else "rot/magenta"
        elif g >= r and g >= b:
            name = "gruen"
        else:
            name = "blau"
        names.append(name)
    farben = ", ".join(dict.fromkeys(names)) if names else "unbekannt"
    orientation = "Querformat" if width >= height else "Hochformat"
    return (
        f"Bild: {os.path.basename(path)} ({fmt}, {width}x{height} Pixel, "
        f"{kb} KB, {orientation}{taken}). Dominante Farben: {farben}. "
        "Eine detaillierte Bildanalyse ist gerade nicht moeglich "
        "(Cloud-Vision nicht erreichbar)."
    )


def _local_description_safe(path: str) -> Tuple[bool, str]:
    try:
        return True, _local_description(path)
    except Exception:
        log.exception("Lokale Bildbeschreibung fehlgeschlagen")
        return False, "Das Bild konnte nicht ausgewertet werden (Datei beschädigt oder unlesbar)."


def analyze_image(pfad: str = "", frage: str = "") -> Tuple[bool, str]:
    """Analysiert ein Bild (Dateipfad, Bildname oder letzter Screenshot).

    Nutzt das Vision-Modell der konfigurierten Cloud-API; bei Fehlern eine
    lokale Beschreibung (Metadaten/Farben).
    """
    path, err = _resolve_path(pfad)
    if path is None:
        log.info("Bild-Analyse: %s", err)
        return False, err

    try:
        data_url, _mime, _n = _encode_image(path)
    except Exception as exc:
        log.exception("Bild konnte nicht gelesen werden")
        return False, f"Das Bild konnte nicht gelesen werden: {exc}"

    settings = Settings.load()
    question = (frage or "").strip() or (
        "Beschreibe dieses Bild genau auf Deutsch: Was ist zu sehen "
        "(Objekte, Personen, Text, Umgebung)? Falls Text im Bild steht, "
        "gib ihn vollstaendig wieder.")

    from jarvis.ai.lm_studio_client import LMStudioClient, LMStudioError
    # Lokaler Betrieb: eigenes Bild-Modell, wenn das Hauptmodell nur Text kann.
    local = bool(getattr(settings, "is_local_mode", False))
    if local:
        from jarvis.ai import local_server

        if (not local_server.main_model_supports_vision(settings)
                and local_server.vision_model_available(settings)):
            try:
                answer = local_server.vision_answer(settings, data_url, question)
            except Exception as exc:
                log.warning("Lokales Bild-Modell fehlgeschlagen (%s) - "
                            "lokale Beschreibung", exc)
            else:
                answer = (answer or "").strip()
                if answer:
                    return True, f"Zur Datei {os.path.basename(path)}: {answer}"
            return _local_description_safe(path)

    ensure_server = None
    keepalive = None
    model_name = settings.model_name
    vision_model = getattr(settings, "vision_model", "")
    if local:
        # Hauptmodell kann selbst Bilder sehen (VL als Standardmodell).
        # Lokal gilt der Alias des laufenden Servers - settings.model_name
        # kann beim Wechsel der GGUF-Datei oder Speichern der Einstellungen
        # davon abweichen (dann scheitert die Bild-Anfrage am Modellnamen).
        from jarvis.ai.local_server import get_local_server

        server = get_local_server(settings)
        model_name = server.model_id() or settings.model_name
        vision_model = ""
        ensure_server = server.ensure_ready
        keepalive = server.touch
    client = LMStudioClient(
        settings.base_url,
        model_name,
        api_key="" if local else settings.api_key,
        timeout=120,
        vision_model=vision_model,
        reasoning_effort="" if local else getattr(settings, "reasoning_effort", ""),
        ensure_server=ensure_server,
        keepalive=keepalive,
    )
    try:
        answer = client.chat_vision(data_url, question)
    except LMStudioError as exc:
        log.warning("Vision fehlgeschlagen (%s) - lokaler Fallback", exc)
        return _local_description_safe(path)
    except Exception as exc:
        log.exception("Unerwarteter Fehler bei der Bild-Analyse")
        return _local_description_safe(path)

    answer = (answer or "").strip()
    if not answer:
        return _local_description_safe(path)
    return True, f"Zur Datei {os.path.basename(path)}: {answer}"


def analyze_last_screenshot(frage: str = "") -> Tuple[bool, str]:
    """Analysiert den letzten Screenshot (Bequemlichkeits-Wrapper)."""
    return analyze_image("", frage)
