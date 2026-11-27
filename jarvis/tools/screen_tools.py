"""Screenshot, Bildschirm-OCR, Zwischenablage und aktives Fenster."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from datetime import datetime
from typing import Optional, Tuple

import mss
import pyperclip

from jarvis.config.settings import screenshots_dir
from jarvis.utils.helpers import LazyModule
from jarvis.utils.logger import log

# pyautogui erst bei erster Nutzung laden (schnellerer App-Start).
pyautogui = LazyModule("pyautogui")


# ---------------------------------------------------------------------------
# Bildschirmhelligkeit ueber WMI (native API; Monitore inkl. externer)
# ---------------------------------------------------------------------------
def _wmi_brightness() -> Optional[int]:
    """Liest die Bildschirmhelligkeit ueber WMI (namespace root\\WMI) aller Monitore.

    Rueckgabe: Helligkeit (0-100) oder None, wenn WMI nicht verfuegbar ist.
    """
    try:
        import win32com.client  # pywin32: WMI ueber COM (WbemScripting) erreichbar
        locator = win32com.client.Dispatch("WbemScripting.SWbemLocator")
        conn = locator.ConnectNamespace(r"\\.\root\wmi")
        results = conn.ExecQuery("SELECT * FROM WmiMonitor")
        brightness: Optional[int] = None
        for item in results:
            current: Optional[int] = None
            maximum: Optional[int] = None
            try:
                maximum = int(getattr(item, "MaxBrightness", 0) or 0)
            except Exception:
                maximum = None
            try:
                current = int(getattr(item, "Brightness", 0) or 0)
            except Exception:
                current = None
            if current is None:
                current = maximum
            if current is None:
                return None
            brightness = max(0, min(int(current), int(maximum or 100)))
        return brightness
    except Exception as exc:
        log.warning("WMI-Brightness-Lesefehler: %s", exc)
        return None


def _wmi_set_brightness(level: int) -> bool:
    """Setzt die Bildschirmhelligkeit ueber WMI (namespace root\\WMI)."""
    try:
        import win32com.client  # pywin32: WMI ueber COM (WbemScripting) erreichbar
        locator = win32com.client.Dispatch("WbemScripting.SWbemLocator")
        conn = locator.ConnectNamespace(r"\\.\root\wmi")
        results = conn.ExecQuery("SELECT * FROM WmiMonitor")
        for item in results:
            setter = getattr(item, "SetBrightness", None)
            if callable(setter):
                setter(int(level))
                return True
        return False
    except Exception as exc:
        log.warning("WMI-Brightness-Satzfehler: %s", exc)
        return False


def get_brightness() -> Tuple[bool, str]:
    """Liest die Bildschirmhelligkeit aller Monitore via WMI (0-100%)."""
    level = _wmi_brightness()
    if level is None:
        return False, (
            "Bildschirmhelligkeit konnte nicht gelesen werden (WMI nicht verfuegbar)."
        )
    return True, f"Bildschirmhelligkeit (WMI): {level}%"


# ---------------------------------------------------------------------------
# Bildschirmhelligkeit ueber Twinkle Tray (DDC/CI, auch externe Monitore)
# ---------------------------------------------------------------------------
def _find_twinkletray_exe() -> "str | None":
    """Findet die Twinkle-Tray-Executable an ueblichen Installationspfaden."""
    candidates = [
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\twinkle-tray\Twinkle Tray.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Twinkle Tray\Twinkle Tray.exe"),
        os.path.expandvars(r"%ProgramFiles%\Twinkle Tray\Twinkle Tray.exe"),
        os.path.expandvars(r"%ProgramFiles%\twinkle-tray\Twinkle Tray.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\twinkle-tray\Twinkle-Tray.exe"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    on_path = shutil.which("TwinkleTray.exe") or shutil.which("Twinkle-Tray.exe")
    return on_path


def _ensure_twinkletray_running(exe: str) -> None:
    """Twinkle Tray muss laufen, damit die CLI-Befehle an die Instanz gehen."""
    name = os.path.basename(exe).lower()
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"IMAGENAME eq {name}"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.lower()
        if name in out:
            return
    except Exception:
        pass
    try:
        subprocess.Popen(
            [exe],
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        time.sleep(2.5)
    except Exception as exc:
        log.warning("Twinkle Tray konnte nicht gestartet werden: %s", exc)


def set_brightness(level: int) -> Tuple[bool, str]:
    """Setzt die Helligkeit aller Monitore (0-100) ueber WMI; Fallback Twinkle Tray."""
    level = max(0, min(100, int(level)))
    if _wmi_set_brightness(level):
        return True, f"Bildschirmhelligkeit (WMI) auf {level}% gesetzt."
    exe = _find_twinkletray_exe()
    if not exe:
        return False, (
            "Twinkle Tray ist nicht installiert. Bitte Twinkle Tray "
            "(kostenlos, https://twinkletray.com) installieren – damit kann ich die "
            "Bildschirmhelligkeit auch externer Monitore ueber DDC/CI steuern."
        )
    _ensure_twinkletray_running(exe)
    try:
        res = subprocess.run(
            [exe, "--All", f"--Set={level}"], timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode not in (0, None):
            return False, f"Twinkle Tray meldete Fehler (Code {res.returncode})."
        return True, f"Bildschirmhelligkeit ueber Twinkle Tray auf {level}% gesetzt."
    except Exception as exc:
        return False, f"Helligkeit konnte nicht gesetzt werden: {exc}"


def adjust_brightness(delta: int) -> Tuple[bool, str]:
    """Aendert die Helligkeit relativ (+/- Prozent) ueber WMI; Fallback Twinkle Tray."""
    delta = int(delta)
    current = _wmi_brightness()
    if current is not None:
        new_level = max(0, min(100, current + delta))
        if _wmi_set_brightness(new_level):
            word = "erhoeht" if delta >= 0 else "verringert"
            return True, f"Bildschirmhelligkeit (WMI) um {abs(delta)}% {word} auf {new_level}%."
    exe = _find_twinkletray_exe()
    if not exe:
        return False, (
            "Twinkle Tray ist nicht installiert. Bitte Twinkle Tray "
            "(https://twinkletray.com) installieren, um die Helligkeit zu steuern."
        )
    _ensure_twinkletray_running(exe)
    try:
        delta = int(delta)
        res = subprocess.run(
            [exe, "--All", f"--Offset={delta}"], timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode not in (0, None):
            return False, f"Twinkle Tray meldete Fehler (Code {res.returncode})."
        word = "erhoeht" if delta >= 0 else "verringert"
        return True, f"Helligkeit ueber Twinkle Tray um {abs(delta)}% {word}."
    except Exception as exc:
        return False, f"Helligkeit konnte nicht angepasst werden: {exc}"


def take_screenshot() -> Tuple[bool, str]:
    # Screenshots landen in den Medal-Thumbnails (Fallback: Screenshot-Ordner).
    from jarvis.config.settings import medal_thumbnails_dir
    folder = screenshots_dir()
    try:
        os.makedirs(medal_thumbnails_dir(), exist_ok=True)
        folder = medal_thumbnails_dir()
    except OSError:
        pass
    path = os.path.join(folder, f"screenshot_{datetime.now():%Y%m%d_%H%M%S}.png")
    try:
        with mss.mss() as sct:
            monitor = sct.monitors[1]
            shot = sct.grab(monitor)
            mss.tools.to_png(shot.rgb, shot.size, output=path)
        from jarvis.tools import latest_item
        latest_item.remember_item(os.path.basename(path), path)
        return True, f"Screenshot wurde gespeichert: {path}"
    except Exception as exc:
        log.exception("Screenshot fehlgeschlagen")
        return False, f"Screenshot fehlgeschlagen: {exc}"


def grab_screen_image():
    """Erstellt ein PIL-Bild des Hauptbildschirms."""
    from PIL import Image

    with mss.mss() as sct:
        monitor = sct.monitors[1]
        shot = sct.grab(monitor)
        return Image.frombytes("RGB", shot.size, shot.rgb)


def _local_vision_describe(path: str, question: str) -> str:
    """Screenshot vom lokalen Bild-Modell beschreiben lassen (Text-Antwort).

    Im lokalen Betrieb ist das Hauptmodell ein reines Textmodell (Werkzeuge).
    Das Bild geht deshalb an ein separates kleines Vision-Modell; dessen
    Antwort wird als Text an das Hauptmodell zurueckgegeben.
    """
    from jarvis.config.settings import Settings
    from jarvis.ai import local_server

    settings = Settings.load()
    client = local_server.get_vision_server(settings)
    client.ensure_ready()
    from jarvis.tools.image_tools import _encode_image

    data_url, _mime, _n = _encode_image(path)
    prompt = (question or "").strip() or "Beschreibe den Bildschirminhalt."
    if "deutsch" not in prompt.lower():
        prompt += "\nAntworte auf Deutsch, kurz und sachlich."
    return local_server.vision_answer(settings, data_url, prompt)


def capture_for_vision(question: str = "") -> Tuple[bool, str]:
    """Screenshot fuer das Vision-Modell verkleinern und als Marker zurueckgeben.

    Der Agent ersetzt den Marker durch eine Multimodal-Nachricht (Base64-Bild),
    wenn ein Vision-Modell (z.B. qwen2.5-vl) geladen ist. Im lokalen Betrieb
    mit reinem Textmodell beschreibt stattdessen das Bild-Modell den Inhalt -
    die Antwort kommt als normaler Text zurueck.
    """
    try:
        image = grab_screen_image()
    except Exception as exc:
        return False, f"Screenshot fehlgeschlagen: {exc}"
    try:
        # Fuer Vision-Modelle auf max. ~1152 px Breite skalieren (schneller,
        # weniger Tokens, bleibt gut lesbar).
        max_width = 1152
        if image.width > max_width:
            ratio = max_width / float(image.width)
            image = image.resize((max_width, int(image.height * ratio)))
        path = os.path.join(
            screenshots_dir(), f"vision_{datetime.now():%Y%m%d_%H%M%S}.jpg"
        )
        # Auch Vision-Screenshots gehoeren in die Medal-Thumbnails.
        try:
            from jarvis.config.settings import medal_thumbnails_dir
            os.makedirs(medal_thumbnails_dir(), exist_ok=True)
            path = os.path.join(
                medal_thumbnails_dir(),
                f"vision_{datetime.now():%Y%m%d_%H%M%S}.jpg")
        except OSError:
            pass
        image.save(path, "JPEG", quality=80)
        q = (question or "Beschreibe den Bildschirminhalt.").strip()

        # Lokal: Bild-Modell beschreibt, das Textmodell antwortet.
        local_vision = False
        try:
            from jarvis.config.settings import Settings
            from jarvis.ai import local_server

            settings = Settings.load()
            local_vision = (
                settings.is_local_mode
                and not local_server.main_model_supports_vision(settings)
                and local_server.vision_model_available(settings)
            )
            if local_vision:
                log.info("Bildschirm-Frage -> lokales Bild-Modell.")
                answer = _local_vision_describe(path, q)
                if (answer or "").strip():
                    return True, answer.strip()
        except Exception as exc:
            log.warning("Lokales Bild-Modell fehlgeschlagen (%s)", exc)
            if local_vision:
                return True, ("Ich konnte den Bildschirm gerade nicht ansehen "
                              "(Bild-Modell nicht bereit). Bitte gleich nochmal fragen.")

        return True, f"[VISION_IMAGE] {path}\n{q}"
    except Exception as exc:
        log.exception("Vision-Screenshot fehlgeschlagen")
        return False, f"Bild konnte nicht vorbereitet werden: {exc}"


def read_screen_text(ocr_reader) -> Tuple[bool, str]:
    # Bevorzugt lokales Tesseract-OCR ...
    if ocr_reader is not None and ocr_reader.available():
        try:
            image = grab_screen_image()
        except Exception as exc:
            return False, f"Screenshot fuer OCR fehlgeschlagen: {exc}"
        try:
            text = ocr_reader.read_image(image)
        except Exception as exc:
            return False, str(exc)
        text = text.strip()
        if not text:
            return True, "(Auf dem Bildschirm wurde kein lesbarer Text erkannt.)"
        if len(text) > 3500:
            text = text[:3500] + " ... [gekuerzt]"
        return True, text
    # ... sonst Cloud-Vision (liest Text auch ohne installiertes Tesseract).
    from jarvis.tools import image_tools
    return image_tools.analyze_image(
        pfad="",
        frage="Transkribiere ALLEN auf dem Bildschirm sichtbaren Text "
              "vollstaendig und strukturiert (pro Fenster/Bereich). Gib nur "
              "den Text wieder, keine Bildbeschreibung.",
    )


def read_clipboard() -> Tuple[bool, str]:
    try:
        text = pyperclip.paste()
    except Exception as exc:
        return False, f"Zwischenablage nicht verfuegbar: {exc}"
    if not text or not text.strip():
        return True, "(Die Zwischenablage ist leer.)"
    text = text.strip()
    if len(text) > 3500:
        text = text[:3500] + " ... [gekuerzt]"
    return True, text


def copy_text(text: str) -> Tuple[bool, str]:
    """Kopiert Text in die Zwischenablage."""
    try:
        import pyperclip

        pyperclip.copy(str(text or ""))
        preview = str(text or "")[:120]
        return True, f"In die Zwischenablage kopiert: {preview!r}"
    except Exception as exc:  # noqa: BLE001
        return False, f"Kopieren fehlgeschlagen: {exc}"


def active_window_title() -> Tuple[bool, str]:
    try:
        import pygetwindow as gw

        window = gw.getActiveWindow()
        title = window.title if window else None
        return True, title if title else "(unbekanntes Fenster)"
    except Exception:
        return True, "(unbekanntes Fenster)"


def verify_screen_state(
    expected: str,
    ocr_reader=None,
    check_window_title: bool = False,
) -> Tuple[bool, str]:
    """Prueft, ob ein erwarteter Zustand auf dem Bildschirm sichtbar ist.

    Job 4.4: Screenshot-/Aktions-Verifikation. Nutzung von
    ``grab_screen_image`` (in-memory) + ``read_screen_text`` (OCR) bzw.
    ``active_window_title`` (Fenstertitel). Es werden KEINE
    Screenshots dauerhaft gespeichert (Datenschutz).

    Zurueck: (bestaetigt_ok, zustand) mit zustand in
    {"ok", "fehler", "nicht_erkennbar", "nicht_verifizierbar"}.

    - (True, "ok"): erwarteter Zustand wurde gefunden -> Bestaetigung.
    - (False, "nicht_erkennbar"): Bildschirm-Inhalt nicht eindeutig nachweisbar.
    - (False, "nicht_verifizierbar"): keine verifizierbare Datenquelle.
    - (False, "fehler"): technischer Fehler beim Lesen/Pruefen.
    """
    exp = (expected or "").strip().lower()
    if not exp:
        return False, "nicht_verifizierbar"
    try:
        if check_window_title:
            wok, wtitle = active_window_title()
            if not wok:
                return False, "fehler"
            if exp in (wtitle or "").lower():
                return True, "ok"
            return False, "nicht_erkennbar"
        ok, text = read_screen_text(ocr_reader)
        if not ok:
            return False, "nicht_verifizierbar"
        hay = (text or "").lower()
        if exp in hay:
            return True, "ok"
        words = [w for w in re.split(r"[^a-z0-9\u00e4\u00f6\u00fc\u00df]+", exp) if len(w) > 2]
        if words and all(w in hay for w in words):
            return True, "ok"
        return False, "nicht_erkennbar"
    except Exception as exc:
        log.exception("Screen-Verifikation fehlgeschlagen")
        return False, "fehler"
