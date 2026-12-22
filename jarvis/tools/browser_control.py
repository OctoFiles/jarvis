"""Browser-Steuerung per Tastenkombinationen und URL-Aufruf (Linux/Windows).

Die vorhandenen Fenster-Tools koennen nur ganze Fenster verschieben oder
schliessen. Fuer Tabs, Video-Wiedergabe und Vollbild braucht das Modell
eigene, klar benannte Aktionen. Tastendruecke laufen unter Wayland ueber
ydotool (input_control.press_key), damit sie im echten aktiven Fenster
ankommen.
"""
from __future__ import annotations

import html as _html
import json as _json
import re
import time
import urllib.parse
import urllib.request
from typing import Optional, Tuple

from jarvis.tools import input_control
from jarvis.utils import platform_compat
from jarvis.utils.logger import log

_BROWSER_HINTS = ("brave", "chrome", "chromium", "firefox", "vivaldi",
                  "edge", "opera", "zen", "librewolf")

# Aktion -> Tastenkombination (ohne "focus" und URL-Aktionen).
_ACTIONS = {
    "close_tab": "ctrl+w",
    "new_tab": "ctrl+t",
    "next_tab": "ctrl+tab",
    "previous_tab": "ctrl+shift+tab",
    "prev_tab": "ctrl+shift+tab",
    "reopen_tab": "ctrl+shift+t",
    "close_window": "alt+f4",
    "back": "alt+left",
    "forward": "alt+right",
    "reload": "ctrl+r",
    "address_bar": "ctrl+l",
    "fullscreen": "f11",
    "play_pause": "k",
    "mute_tab": "m",
}


def _browser_title(title: str = "") -> str:
    text = str(title or "").strip()
    if text:
        return text
    try:
        active = platform_compat.active_window_title() or ""
        if any(h in active.lower() for h in _BROWSER_HINTS):
            return active
        for name in platform_compat.list_windows():
            low = name.lower()
            if any(h in low for h in _BROWSER_HINTS):
                return name
    except Exception:
        pass
    return ""


def _focus(title: str) -> Tuple[bool, str]:
    """Holt das Browser-Fenster nach vorn und prueft das Ergebnis."""
    if not title:
        return False, ("Kein Browser-Fenster gefunden. Bitte Browser oeffnen "
                       "oder title angeben (z.B. 'Brave').")
    try:
        from jarvis.tools import system_tools

        ok, msg = system_tools.focus_window(title)
    except Exception as exc:  # noqa: BLE001
        return False, f"Browser-Fenster konnte nicht aktiviert werden: {exc}"
    if not ok:
        return False, msg
    active = ""
    try:
        active = platform_compat.active_window_title() or ""
    except Exception:
        pass
    # KWin prueft selbst; auf anderen Systemen zusaetzlich grob abgleichen.
    if active and not any(w in active.lower() for w in title.lower().split()):
        if not (platform_compat.IS_LINUX and platform_compat._kwin_dbus_available()):
            return False, (f"Fenster '{title}' ist nicht aktiv "
                           f"(aktiv: '{active}').")
    return True, msg


def _press(combo: str) -> Tuple[bool, str]:
    ok, msg = input_control.press_key(combo)
    if ok:
        time.sleep(0.18)
    return ok, msg


def _windows_snapshot() -> list[str]:
    try:
        return list(platform_compat.list_windows())
    except Exception:
        return []


def _parse_channel_url(channel: str) -> Optional[str]:
    raw = str(channel or "").strip()
    if not raw:
        return None
    low = raw.lower()
    if low.startswith(("http://", "https://")):
        url = raw
        if "/videos" not in url:
            url = url.rstrip("/") + "/videos"
        return url
    handle = raw if raw.startswith("@") else "@" + raw
    # Leerzeichen/Sonderzeichen im Kanalnamen muessen URL-kodiert werden,
    # '@' bleibt erhalten (sonst 404 und "kein Video gefunden").
    return f"https://www.youtube.com/{urllib.parse.quote(handle, safe='@-_')}/videos"


def newest_youtube_video(channel: str) -> Tuple[bool, str, Optional[str]]:
    """Ermittelt neuestes Video einer YouTube-Kanal-Seite (Titel + URL)."""
    url = _parse_channel_url(channel)
    if not url:
        return False, "Kein YouTube-Kanal angegeben.", None
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"),
            "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            page = response.read(2_500_000).decode("utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001
        return False, f"YouTube-Seite konnte nicht geladen werden: {exc}", None
    ids = re.findall(r'"videoId":"([A-Za-z0-9_-]{11})"', page)
    if not ids:
        return False, "Auf der Kanal-Seite wurde kein Video gefunden.", None
    video_id = ids[0]
    title = ""
    # Bevorzugt oEmbed: liefert JSON mit korrektem Titel (Umlaute/Entities).
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        oembed_url = ("https://www.youtube.com/oembed?url="
                      + urllib.parse.quote(watch_url, safe="") + "&format=json")
        oreq = urllib.request.Request(
            oembed_url,
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64)",
                     "Accept": "application/json"},
        )
        with urllib.request.urlopen(oreq, timeout=8) as oresp:
            data = _json.loads(oresp.read().decode("utf-8", errors="replace"))
            title = str(data.get("title") or "").strip()
    except Exception as exc:  # noqa: BLE001
        log.info("YouTube-oEmbed fehlgeschlagen: %s", exc)
    if not title:
        match = re.search(
            r'"videoId":"' + re.escape(video_id) +
            r'".{0,600}?"title":\{"runs":\[\{"text":"([^"]+)"', page, re.S
        )
        if not match:
            match = re.search(
                r'"videoId":"' + re.escape(video_id) +
                r'".{0,600}?"title":\{"simpleText":"([^"]+)"', page, re.S)
        if match:
            raw_title = match.group(1)
            try:
                title = _json.loads('"' + raw_title.replace('"', '\\"') + '"')
            except Exception:
                title = raw_title
            title = _html.unescape(str(title)).strip()
    return True, title, watch_url


def browser_control(action: str = "", title: str = "", url: str = "",
                    tab: Optional[int] = None, channel: str = "") -> Tuple[bool, str]:
    """Steuert den Browser: Tabs, Video, Vollbild, Zurueck/Vor, Adresszeile."""
    act = str(action or "").strip().lower().replace("-", "_").replace(" ", "_")
    act = {
        "leave_fullscreen": "exit_fullscreen",
        "fullscreen_off": "exit_fullscreen",
        "fullscreen_on": "enter_fullscreen",
        "toggle_fullscreen": "fullscreen",
        "pause_video": "play_pause",
        "resume_video": "play_pause",
    }.get(act, act)
    # Fehlende Aktion aus den Parametern ableiten (Modell laesst action weg).
    if not act:
        if str(url or "").strip():
            act = "open_url"
        elif str(channel or "").strip():
            act = "open_newest_video"
        elif str(title or "").strip():
            act = "focus"
        else:
            return False, ("Keine Browser-Aktion angegeben (z.B. close_tab, "
                           "play_pause, exit_fullscreen, open_url, "
                           "open_newest_video).")
    if act in ("open_url", "open", "open_link"):
        if not str(url or "").strip():
            return False, "Keine URL angegeben."
        from jarvis.tools.app_control import open_url

        # Genannter Browser (title='Brave') wird strikt verwendet.
        title_text = str(title or "").strip()
        if title_text:
            return open_url(str(url).strip(), browser=title_text)
        return open_url(str(url).strip())

    if act in ("open_newest_video", "newest_video", "youtube_latest",
               "play_latest", "open_latest_video"):
        channel_name = str(channel or url or title or "").strip()
        ok, info, watch_url = newest_youtube_video(channel_name)
        if not ok or not watch_url:
            return False, info
        from jarvis.tools.app_control import open_url

        opened, opened_msg = open_url(watch_url)
        if not opened:
            return False, opened_msg
        label = f"'{info}'" if info else "das neueste Video"
        return True, (f"{label} wird geoeffnet: {watch_url}. Die Wiedergabe "
                      "startet auf YouTube normalerweise automatisch; Erfolg "
                      "ist nicht bestaetigt.")

    if act in ("focus", "activate"):
        win = _browser_title(title)
        return _focus(win)

    if act == "switch_tab":
        win = _browser_title(title)
        ok, msg = _focus(win)
        if not ok:
            return False, msg
        try:
            number = int(tab or 1)
        except (TypeError, ValueError):
            number = 1
        if number < 1:
            number = 1
        combo = "ctrl+9" if number >= 9 else f"ctrl+{number}"
        ok, pmsg = _press(combo)
        if not ok:
            return False, pmsg
        return True, (f"Tab {number if number < 9 else 'am Ende'} in '{win}' "
                      f"aktiviert ({combo}).")

    if act in ("enter_fullscreen", "exit_fullscreen"):
        win = _browser_title(title)
        ok, msg = _focus(win)
        if not ok:
            return False, msg
        active = platform_compat.active_window_title() or win
        target = active or win
        state = "fullscreen_on" if act == "enter_fullscreen" else "fullscreen_off"
        try:
            done, dmsg = platform_compat.set_window_state(target, state)
        except Exception as exc:  # noqa: BLE001
            return False, f"Vollbild konnte nicht geaendert werden: {exc}"
        if done:
            return True, dmsg or (f"Vollbild in '{target}' "
                                  + ("eingeschaltet." if state == "fullscreen_on" else "ausgeschaltet."))
        # Fallback: F11 senden, aber ehrlich als ungeprueft kennzeichnen.
        ok, pmsg = _press("f11")
        if not ok:
            return False, dmsg or pmsg
        return True, (f"Vollbild-Zustand konnte nicht direkt gesetzt werden ({dmsg}); "
                      f"F11 an '{target}' gesendet - Erfolg nicht bestaetigt.")

    if act == "play_pause":
        win = _browser_title(title)
        ok, msg = _focus(win)
        if not ok:
            return False, msg
        active = platform_compat.active_window_title() or win
        combo = "k" if "youtube" in active.lower() else "space"
        ok, pmsg = _press(combo)
        if not ok:
            return False, pmsg
        return True, (f"Wiedergabe/Play-Pause-Taste in '{active}' gesendet ({combo}); "
                      "Erfolg nicht bestaetigt.")

    combo = _ACTIONS.get(act)
    if combo is None:
        return False, (f"Unbekannte Browser-Aktion '{act}'. Erlaubt: "
                       + ", ".join(sorted(set(list(_ACTIONS) + [
                           "switch_tab", "open_url", "open_newest_video",
                           "focus"]))) + ".")

    win = _browser_title(title)
    if act == "new_tab" and str(url or "").strip():
        from jarvis.tools.app_control import open_url

        return open_url(str(url).strip())
    ok, msg = _focus(win)
    if not ok:
        return False, msg
    before = _windows_snapshot()
    active_before = platform_compat.active_window_title() or win
    if act == "play_pause" and "youtube" in active_before.lower():
        combo = "k"
    ok, pmsg = _press(combo)
    if not ok:
        return False, pmsg
    time.sleep(0.35)
    after = _windows_snapshot()
    active_after = platform_compat.active_window_title() or ""
    if act == "close_tab":
        if len(after) < len(before) and active_before not in after:
            return True, (f"Tab geschlossen; '{active_before}' war der letzte "
                          "Tab und das Fenster ist zu.")
        if active_after and active_after != active_before:
            return True, (f"Tab geschlossen. Jetzt aktiv: '{active_after}'.")
        return False, (f"Tab-Schliessen (Strg+W) an '{active_before}' gesendet, "
                       "aber NICHT bestaetigt: der aktive Fenstertitel ist "
                       "unveraendert. Der Tab ist moeglicherweise noch offen.")
    if act == "close_window":
        if len(after) < len(before) and active_before not in after:
            return True, f"Browser-Fenster '{active_before}' wurde geschlossen."
        return False, (f"Schliessen (Alt+F4) an '{active_before}' gesendet, aber "
                       "das Fenster ist weiterhin offen (nicht bestaetigt).")
    if act == "fullscreen":
        return True, (f"F11 an '{active_before}' gesendet (Vollbild umgeschaltet); "
                      "Zustand nicht bestaetigt. Fuer gezielt an/aus: "
                      "enter_fullscreen/exit_fullscreen nutzen.")
    if act == "new_tab":
        return True, f"Neuer Tab in '{active_before}' geoeffnet."
    if act in ("next_tab", "previous_tab", "prev_tab", "reopen_tab"):
        return True, f"{act} in '{active_before}' ausgefuehrt ({combo})."
    if act in ("back", "forward", "reload"):
        return True, f"{act} in '{active_before}' ausgefuehrt ({combo})."
    if act == "address_bar":
        return True, f"Adresszeile in '{active_before}' fokussiert (Strg+L)."
    if act in ("play_pause", "mute_tab"):
        return True, f"Taste '{combo}' an '{active_before}' gesendet."
    return True, f"Aktion '{act}' in '{active_before}' ausgefuehrt."
