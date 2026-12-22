"""Musik-Wiedergabe: Songs automatisch abspielen ohne API-Key/Account-Zwang.

Strategie (immer mit Ziel 'sofort Autoplay'):
0. Linux: Spotube (AppImage) statt Spotify. Suchfeld oeffnen, Song suchen,
   ersten Treffer anklicken und Wiedergabe ueber MPRIS pruefen.
1. Anonymer Web-Player-Token von Spotify -> Track per Web-API suchen ->
   'spotify:track:<id>' oeffnen. Ist die Desktop-App noch nicht gestartet,
   wird sie vorher gestartet und gewartet - sonst oeffnet sie den Song
   nur pausiert.
2. Falls das scheitert: erstes YouTube-Ergebnis direkt oeffnen (spielt sofort).
3. Letzter Fallback (manueller Klick noetig): YouTube-Music-Suche bzw.
   Spotify-Suche in der App.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
import urllib.parse
import webbrowser
from typing import Optional, Tuple

import requests

from jarvis.utils import platform_compat
from jarvis.utils.logger import log
from jarvis.utils.sound import get_player

TOKEN_URL = "https://open.spotify.com/get_access_token?reason=transport&productType=web_player"
SEARCH_URL = "https://api.spotify.com/v1/search"
YOUTUBE_SEARCH_URL = "https://www.youtube.com/results"
YT_SORT_NEWEST = "CAI="  # YouTube-Filter: Nach Upload-Datum sortieren
RECENCY_RE = re.compile(
    r"\b(neueste[rns]?|neuste[rns]?|neuen|neues|neue|aktuellste[rns]?|latest|newest)\b",
    re.IGNORECASE,
)
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "*/*",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}
REQUEST_TIMEOUT = 6
PLAY_BUDGET = 45.0


def _clean_query(query: str) -> str:
    text = str(query or "").strip()
    text = re.sub(r"\b(spiel(e|t)?|abspiel(en)|music|musik|song|lied|track|auf|spotify|spotube|bitte|mal)\b",
                  " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(neueste[rns]?|neuste[rns]?|aktuellste[rns]?|latest|newest|videos?)\b",
                  " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(mir|dir|ab|jetzt|das|den|ein|eine|einen|hier)\b",
                  " ", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def _get_access_token() -> Optional[str]:
    try:
        response = requests.get(TOKEN_URL, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        data = response.json()
        token = data.get("accessToken") or ""
        return token or None
    except Exception as exc:
        log.info("Anonymer Spotify-Token nicht verfuegbar: %s", exc)
        return None


def _search_track(query: str) -> Optional[Tuple[str, str, str]]:
    """Gibt (uri, titel, kuenstler) des besten Treffers zurueck."""
    token = _get_access_token()
    if not token:
        return None
    try:
        response = requests.get(
            SEARCH_URL,
            headers={"Authorization": f"Bearer {token}", **HEADERS},
            params={"q": query, "type": "track", "limit": 1},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
        items = response.json().get("tracks", {}).get("items", [])
        if not items:
            return None
        track = items[0]
        uri = track.get("uri", "")
        title = track.get("name", "")
        artists = ", ".join(a.get("name", "") for a in track.get("artists", [])[:2])
        if not uri.startswith("spotify:track:"):
            return None
        return uri, title, artists
    except Exception as exc:
        log.info("Spotify-Suche fehlgeschlagen: %s", exc)
        return None


def _spotify_installed() -> bool:
    # Auch als verfuegbar werten, wenn die App gerade laeuft (exe-Pfad
    # kann z.B. bei Store-Installationen abweichen).
    if _spotify_running():
        return True
    if shutil.which("spotify"):
        return True
    if platform_compat.IS_LINUX:
        # Linux: AppImage/Flatpak/native Installation -> .desktop-Eintrag
        return bool(platform_compat.find_desktop_entries("spotify"))
    local = os.path.join(os.environ.get("APPDATA", ""), "Spotify", "Spotify.exe")
    return os.path.isfile(local)


def _spotify_exe() -> str:
    local = os.path.join(os.environ.get("APPDATA", ""), "Spotify", "Spotify.exe")
    if os.path.isfile(local):
        return local
    found = shutil.which("spotify")
    return found or ""


def _spotify_running() -> bool:
    try:
        import psutil

        for proc in psutil.process_iter(["name"]):
            name = (proc.info.get("name") or "").lower()
            if name in ("spotify.exe", "spotify"):
                return True
    except Exception as exc:
        log.debug("Prozess-Check fehlgeschlagen: %s", exc)
    return False


def _launch_spotify() -> bool:
    if platform_compat.IS_LINUX:
        for entry in platform_compat.find_desktop_entries("spotify"):
            if platform_compat.launch_desktop_entry(entry):
                log.info("Spotify wird gestartet: %s", entry.name)
                return True
        try:
            platform_compat.open_uri("spotify:")
            return True
        except OSError:
            return False
    exe = _spotify_exe()
    if not exe:
        return False
    try:
        proc = subprocess.Popen(  # noqa: S603,S606
            [exe],
            cwd=os.path.dirname(exe),
            shell=False,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
        )
        rc = proc.poll()
        if rc is None or rc == 0:
            log.info("Spotify wird gestartet: %s", exe)
            return True
        log.warning("Spotify-Prozess beendete sich sofort (Code %s)", rc)
    except Exception as exc:
        log.warning("Spotify konnte nicht gestartet werden: %s", exc)
    try:
        platform_compat.open_uri("spotify:")
        return True
    except OSError:
        return False


def _ensure_spotify_ready(max_wait: float = 25.0) -> bool:
    """Startet Spotify falls noetig und wartet, bis die App bereit ist."""
    deadline = time.monotonic() + max(0.5, float(max_wait))
    was_running = _spotify_running()
    if not was_running and not _launch_spotify():
        return False
    while time.monotonic() < deadline:
        if _spotify_running():
            # Kurze Schonfrist, damit die UI die Track-URIs verarbeiten kann.
            rest = max(0.0, deadline - time.monotonic())
            grace = min(1.5 if was_running else 4.0, rest)
            if grace > 0:
                time.sleep(grace)
            return True
        time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
    log.warning("Spotify ist nach %.0f s nicht gestartet", max_wait)
    return False


def _extract_video_id(html: str) -> Optional[str]:
    for pattern in (
        r'"videoRenderer":\s*\{\s*"videoId":"([\w-]{11})"',
        r'"richItemRenderer":\s*\{.{0,80}?"videoRenderer":\s*\{\s*"videoId":"([\w-]{11})"',
        r'"watchEndpoint":\s*\{\s*"videoId":"([\w-]{11})"',
        r'"videoId":"([\w-]{11})"',
    ):
        match = re.search(pattern, html)
        if match:
            return match.group(1)
    return None


def _extract_channel_id(html: str) -> Optional[str]:
    match = re.search(r'"browseId":"(UC[\w-]{22})"', html)
    return match.group(1) if match else None


def _channel_newest_video(channel_id: str) -> Optional[str]:
    """Neuestes Video via Kanal-RSS-Feed (immer neuesten-first, kein Consent-Wall)."""
    try:
        response = requests.get(
            f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}",
            headers=HEADERS,
            timeout=8,
        )
        response.raise_for_status()
        match = re.search(r"<yt:videoId>([\w-]{11})</yt:videoId>", response.text)
        if match:
            return match.group(1)
    except Exception as exc:
        log.info("Kanal-Feed fehlgeschlagen: %s", exc)
    return None


def _youtube_watch_url(query: str, newest: bool = False,
                       deadline: Optional[float] = None) -> Optional[str]:
    """Findet ein YouTube-Ergebnis (keyless, autoplayfaehig).

    newest=True: holt zuerst das tatsaechlich neueste Video des treffenden
    Kanals ('Videos'-Tab ist neuesten-first); faellt sonst auf die
    Sortierung 'Nach Upload-Datum' und zuletzt auf Relevanz zurueck.
    """

    def _search_html(sort_newest: bool) -> str:
        params = {"search_query": query}
        if sort_newest:
            params["sp"] = YT_SORT_NEWEST
        try:
            response = requests.get(
                YOUTUBE_SEARCH_URL,
                params=params,
                headers=HEADERS,
                timeout=8,
            )
            response.raise_for_status()
            return response.text
        except Exception as exc:
            log.info("YouTube-Suche fehlgeschlagen: %s", exc)
            return ""

    def _budget_left() -> bool:
        return deadline is None or time.monotonic() < deadline

    html = ""
    if newest:
        relevance_html = _search_html(False)
        channel_id = (_extract_channel_id(relevance_html)
                      if relevance_html and _budget_left() else None)
        if channel_id:
            video_id = _channel_newest_video(channel_id)
            if video_id:
                return f"https://www.youtube.com/watch?v={video_id}"
        html = (_search_html(True) if _budget_left() else "") or relevance_html
    else:
        html = _search_html(False)

    video_id = _extract_video_id(html) if html else None
    return f"https://www.youtube.com/watch?v={video_id}" if video_id else None


def _open_spotify_uri(uri: str) -> bool:
    try:
        platform_compat.open_uri(uri)
        return True
    except OSError as exc:
        log.warning("Spotify-URI konnte nicht geoeffnet werden: %s", exc)
        return False


BROWSER_EXES = {
    "brave": [
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    ],
    "chrome": [
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ],
    "chromium": [
        r"%LOCALAPPDATA%\Chromium\Application\chrome.exe",
        r"C:\Program Files\Chromium\Application\chrome.exe",
    ],
    "edge": [
        r"%PROGRAMFILES(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe",
    ],
    "firefox": [
        r"%PROGRAMFILES%\Mozilla Firefox\firefox.exe",
    ],
    "opera": [
        r"%LOCALAPPDATA%\Programs\Opera\launcher.exe",
        r"C:\Program Files\Opera\launcher.exe",
    ],
    "vivaldi": [
        r"%LOCALAPPDATA%\Vivaldi\Application\vivaldi.exe",
    ],
}


_BROWSER_LABELS = {
    "brave": "Brave", "chrome": "Chrome", "chromium": "Chromium",
    "edge": "Edge", "firefox": "Firefox", "opera": "Opera",
    "vivaldi": "Vivaldi",
}


def _normalize_source(source):
    """Ordnet den gesprochenen Zielnamen einer bekannten Quelle zu."""
    if not source:
        return None
    s = str(source).strip().lower()
    s = re.sub(r"^(in|im|auf|mit|über|ueber|durch)\s+(?:dem\s+|der\s+|den\s+)?", "", s)
    aliases = {
        "spotify": "spotify", "spotube": "spotify",
        "browser": "browser", "standardbrowser": "browser",
        "standard browser": "browser", "standard-browser": "browser",
        "web": "browser", "internet": "browser", "web browser": "browser",
        "brave": "brave", "brave browser": "brave", "brave-browser": "brave",
        "chrome": "chrome", "google chrome": "chrome", "chrom": "chrome",
        "chromium": "chromium",
        "edge": "edge", "microsoft edge": "edge",
        "firefox": "firefox", "mozilla": "firefox", "mozilla firefox": "firefox",
        "opera": "opera", "opera browser": "opera",
        "vivaldi": "vivaldi",
        "youtube": "youtube", "yt": "youtube",
        "youtube music": "youtubemusic", "youtubemusic": "youtubemusic",
        "ytmusic": "youtubemusic", "yt music": "youtubemusic",
    }
    return aliases.get(s)


# Linux-Browsernamen im PATH (Nobara/CachyOS installieren sie unter diesen Namen).
_LINUX_BROWSERS = {
    "brave": ("brave-browser", "brave"),
    "chrome": ("google-chrome-stable", "google-chrome", "chrome"),
    "chromium": ("chromium", "chromium-browser"),
    "edge": ("microsoft-edge-stable", "microsoft-edge"),
    "firefox": ("firefox"),
    "opera": ("opera"),
    "vivaldi": ("vivaldi-stable", "vivaldi"),
}


def _browser_exe(browser):
    for tmpl in BROWSER_EXES.get(browser, []):
        path = os.path.expandvars(tmpl)
        if os.path.isfile(path):
            return path
    for name in _LINUX_BROWSERS.get(browser, ()):
        found = shutil.which(name)
        if found:
            return found
    return None


def _open_in_browser(url, browser):
    exe = _browser_exe(browser)
    if exe:
        try:
            proc = subprocess.Popen(  # noqa: S603,S606
                [exe, url],
                shell=False,
                creationflags=getattr(subprocess, "DETACHED_PROCESS", 0),
            )
            rc = proc.poll()
            if rc is None or rc == 0:
                return True
            log.warning("Browser %s beendete sich sofort (Code %s)", browser, rc)
        except Exception as exc:  # noqa: BLE001
            log.warning("Browser %s konnte nicht gestartet werden: %s", browser, exc)
    return False


def _spotube_active() -> bool:
    try:
        return "spotube" in (platform_compat.active_window_title() or "").lower()
    except Exception:
        return False


def _focus_spotube(deadline: float) -> Tuple[bool, str]:
    """Startet Spotube falls noetig und holt das Fenster zuverlaessig nach vorn."""
    from jarvis.tools import app_control

    started_fresh = False
    if not app_control.spotube_running():
        ok, message = app_control.launch_spotube()
        if not ok:
            return False, message
        started_fresh = True
    # Auf Prozess und Fenster warten.
    while time.monotonic() < deadline:
        if app_control.spotube_running():
            try:
                titles = platform_compat.list_windows()
            except Exception:
                titles = []
            if any("spotube" in str(t).lower() for t in titles):
                break
        time.sleep(0.4)
    else:
        return False, "Spotube-Fenster ist nicht erschienen."
    for _attempt in range(4):
        if time.monotonic() >= deadline:
            break
        platform_compat.focus_window("Spotube")
        time.sleep(0.4)
        if _spotube_active():
            if started_fresh:
                # Kalter Start: Oberflaeche (Sidebar/Suche) braucht einen Moment.
                time.sleep(2.5)
            return True, ""
    return False, "Spotube konnte nicht in den Vordergrund geholt werden."


def _spotube_click(rect, rel_x: float, rel_y: float, *, off_x: int = 0,
                   off_y: int = 0):
    """Klickt relativ zur Fenstergroesse plus festem Pixel-Offset."""
    from jarvis.tools import input_control

    x = int(round(rect["x"] + rect["width"] * rel_x + off_x))
    y = int(round(rect["y"] + rect["height"] * rel_y + off_y))
    return input_control.click(x, y)


def _play_spotube(query: str, deadline: Optional[float] = None):
    """Spielt einen Song in Spotube ueber dessen Suchseite ab."""
    from jarvis.tools import input_control

    if deadline is None:
        deadline = time.monotonic() + PLAY_BUDGET
    ok, message = _focus_spotube(deadline)
    if not ok:
        return False, message
    try:
        before = platform_compat.mpris_player_info("spotube")
    except Exception:
        before = None
    rect = None
    for _attempt in range(4):
        rect = platform_compat.window_geometry("Spotube")
        if rect:
            break
        time.sleep(0.3)
    if not rect:
        return False, "Spotube-Fensterposition konnte nicht gelesen werden."
    if not _spotube_active():
        ok, message = _focus_spotube(deadline)
        if not ok:
            return False, message
    # 1) Links in der Sidebar den Menuepunkt "Search" anklicken
    #    (die Suche ist eine eigene Seite, kein Feld auf der Startseite).
    clicked, click_msg = _spotube_click(rect, 0.0, 0.0, off_x=64, off_y=145)
    if not clicked:
        return False, f"Spotube-Suche-Button nicht erreichbar: {click_msg}"
    time.sleep(1.0)
    if not _spotube_active():
        return False, "Spotube hat den Fokus verloren - keine Eingabe gesendet."
    # 2) Auf der Suchseite das Suchfeld oben anklicken.
    rect = platform_compat.window_geometry("Spotube") or rect
    clicked, click_msg = _spotube_click(rect, 0.47, 0.0, off_y=70)
    if not clicked:
        return False, f"Spotube-Suchfeld nicht erreichbar: {click_msg}"
    time.sleep(0.6)
    if not _spotube_active():
        return False, "Spotube hat den Fokus verloren - keine Eingabe gesendet."
    input_control.press_key("ctrl+a")
    time.sleep(0.15)
    typed, type_msg = input_control.type_text(query)
    if not typed:
        return False, f"Suchbegriff konnte nicht eingegeben werden: {type_msg}"
    # Auf Suchergebnisse warten.
    wait_until = min(deadline, time.monotonic() + 4.0)
    while time.monotonic() < wait_until:
        time.sleep(0.2)
    if not _spotube_active():
        return False, "Spotube hat den Fokus verloren - kein Treffer angeklickt."
    rect = platform_compat.window_geometry("Spotube") or rect
    # Titelbereich der ersten Zeile anklicken (nicht das Cover-Bild: das
    # waehlt den Titel nur aus, ohne ihn zu starten).
    clicked, click_msg = _spotube_click(rect, 0.45, 0.266)
    if not clicked:
        return False, f"Erster Spotube-Treffer nicht erreichbar: {click_msg}"
    words = [w for w in re.findall(r"[\wäöüß]+", query.lower()) if len(w) >= 3]

    def _matches(info) -> bool:
        if not info:
            return False
        haystack = f"{info.get('title', '')} {info.get('artist', '')}".lower()
        changed = bool(before and info.get("title") != before.get("title"))
        return changed or any(word in haystack for word in words)

    def _poll(seconds: float):
        end = time.monotonic() + seconds
        info = None
        while True:
            try:
                info = platform_compat.mpris_player_info("spotube")
            except Exception:
                info = None
            if info and info.get("status") == "Playing" and _matches(info):
                return info
            if time.monotonic() >= end:
                return info
            time.sleep(0.4)

    # Spotube braucht nach dem Klick zum Laden manchmal ein paar Sekunden.
    after = _poll(3.5)
    if (not after or after.get("status") != "Playing") and _matches(after):
        # Titel wurde ausgewaehlt, aber nicht gestartet -> Leertaste (Spotube:
        # Play/Pause) druecken und laenger auf den Start warten.
        if _spotube_active():
            input_control.press_key("space")
            after = _poll(5.0)
    confirmed = bool(after and after.get("status") == "Playing" and _matches(after))
    if confirmed:
        title = after.get("title") or query
        artist = after.get("artist") or ""
        suffix = f" von {artist}" if artist else ""
        return True, f"'{title}'{suffix} wird auf Spotube abgespielt."
    return True, (
        f"Spotube-Suche fuer '{query}' geoeffnet und ersten Treffer angeklickt "
        "(Wiedergabe nicht bestaetigt)."
    )


def _play_spotify(query, newest, deadline: Optional[float] = None):
    # Linux: Spotube (AppImage) ist der Ersatz fuer Spotify.
    if platform_compat.IS_LINUX:
        from jarvis.tools import app_control

        if app_control.spotube_available():
            ok, message = _play_spotube(query, deadline=deadline)
            return (True, message) if ok else (None, message)
    if not _spotify_installed():
        return None, "Spotify ist nicht installiert"
    if deadline is None:
        deadline = time.monotonic() + PLAY_BUDGET
    # 1) Konkreten Track ueber die anonyme Web-API suchen (spielt direkt).
    track = _search_track(query)
    if track:
        remaining = max(1.0, deadline - time.monotonic())
        ready = _ensure_spotify_ready(max_wait=min(25.0, remaining))
        uri, title, artist = track
        if _open_spotify_uri(uri):
            # Frisch gestartete Apps verarbeiten die erste URI manchmal
            # nur als Vorauswahl - ein zweiter Aufruf startet die Wiedergabe.
            if not ready:
                pause = min(2.0, max(0.0, deadline - time.monotonic()))
                if pause > 0:
                    time.sleep(pause)
                _open_spotify_uri(uri)
            suffix = f" von {artist}" if artist else ""
            return True, f"'{title}'{suffix} wird auf Spotify abgespielt."
    # 2) Fallback: Suche direkt in der (laufenden) Spotify-App oeffnen.
    try:
        search_uri = f"spotify:search:{urllib.parse.quote(query)}"
        if _open_spotify_uri(search_uri):
            # Suche oeffnen und automatisch Enter/Play senden, statt den Nutzer
            # druecken zu lassen. Ergebnis wird ehrlich als ungeprueft gemeldet.
            time.sleep(1.6)
            try:
                from jarvis.tools import input_control
                input_control.press_key("enter")
                time.sleep(0.9)
                platform_compat.media_action("play")
            except Exception as exc:  # noqa: BLE001
                log.info("Spotify Auto-Play fehlgeschlagen: %s", exc)
            return True, (
                f"Spotify-Suche fuer '{query}' ist geoeffnet; Enter/Play wurde "
                "gesendet (Wiedergabe nicht bestaetigt)."
            )
    except Exception as exc:  # noqa: BLE001
        log.warning("Spotify-Suche-URI konnte nicht geoeffnet werden: %s", exc)
    return None, "Spotify nicht verfuegbar"


def _play_in_browser(query, newest, target, note="", deadline: Optional[float] = None):
    watch_url = _youtube_watch_url(query, newest=newest, deadline=deadline)
    if not watch_url:
        if not webbrowser.open(
                "https://music.youtube.com/search?q=" + urllib.parse.quote(query)):
            return False, f"Der Browser konnte nicht geoeffnet werden.{note}"
        return True, (
            f"YouTube-Music-Suche fuer '{query}' geoeffnet "
            f"(kein direktes Video gefunden).{note}"
        )
    url = watch_url
    if target == "youtubemusic":
        url = url.replace("https://www.youtube.com", "https://music.youtube.com", 1)
    if target in BROWSER_EXES:
        # Ausdruecklich genannter Browser: nie still auf einen anderen
        # Browser oder Spotify ausweichen.
        if not _open_in_browser(url, target):
            return False, (
                f"Browser '{target}' ist nicht installiert oder konnte nicht "
                f"gestartet werden. Ich habe keinen anderen Browser geoeffnet.{note}"
            )
        browser_label = target
    else:
        if not webbrowser.open(url):
            return False, f"Der Browser konnte nicht geoeffnet werden.{note}"
        if target == "browser":
            browser_label = "Browser"
        else:
            browser_label = "YouTube Music" if target == "youtubemusic" else "YouTube"
    label = "das neueste Video" if newest else f"'{query}'"
    return True, f"{label} wird in {browser_label} abgespielt.{note}"


def _play_default(query, newest, deadline: Optional[float] = None):
    ok, msg = _play_spotify(query, newest, deadline=deadline)
    if ok:
        return ok, msg
    return _play_in_browser(query, newest, "youtube", deadline=deadline)


def play_music(query: str, source: str = None) -> Tuple[bool, str]:
    """Spielt einen Song ab. 'source' waehlt das Ziel: 'spotify', ein
    Browsername ('brave', 'chrome', 'edge', 'firefox', 'opera', 'vivaldi'),
    'browser' (Standardbrowser) oder 'youtube'/'youtube music'. Eine explizite
    Angabe ist verbindlich; ohne Angabe wird automatisch gewaehlt."""
    query_raw = str(query or "")
    newest = bool(RECENCY_RE.search(query_raw))
    query = _clean_query(query_raw)
    if not query:
        return False, (
            "Kein Song angegeben. Sage zum Beispiel: "
            "'Spiele Shape of You auf Spotify' oder 'Spiele Paparazzi in Brave'."
        )

    deadline = time.monotonic() + PLAY_BUDGET
    target = _normalize_source(source)
    if target == "spotify":
        # Ausdruecklicher Wunsch 'in Spotify': nicht still auf YouTube/Browser
        # ausweichen. Scheitert Spotify/Spotube, wird das ehrlich gemeldet.
        ok, msg = _play_spotify(query, newest, deadline=deadline)
        if ok:
            return ok, msg
        reason = str(msg or "Spotify/Spotube ist nicht verfuegbar").strip()
        return False, (
            f"{reason}. Der Wunsch war Spotify/Spotube - ich habe nichts anderes "
            "geoeffnet."
        )
    if target in BROWSER_EXES or target in ("browser", "youtube", "youtubemusic"):
        return _play_in_browser(query, newest, target, deadline=deadline)
    return _play_default(query, newest, deadline=deadline)


# ---------------------------------------------------------------------------
# Einfache lokale Musiksteuerung (Job 6.2 + einfache Musiksteuerung, QMediaPlayer)
# ---------------------------------------------------------------------------
def play_local_music(path: str) -> Tuple[bool, str]:
    """Spielt eine lokale Musikdatei (MP3/WAV) auf dem PC ueber QMediaPlayer ab."""
    player = get_player()
    if player is None:
        return False, "Lokale Musikwiedergabe ist nicht verfuegbar."
    path = str(path or "").strip()
    if not path:
        return False, "Keine Musikdatei angegeben."
    if not os.path.isfile(path):
        return False, f"Musikdatei nicht gefunden: {path}"
    if not player.play(path):
        return False, f"Musikdatei konnte nicht abgespielt werden: {path}"
    return True, f"Spiele Musik: {os.path.basename(path)}"


def pause_local_music() -> Tuple[bool, str]:
    """Pausiert die lokale Musikwiedergabe."""
    player = get_player()
    if player is None:
        return False, "Lokale Musikwiedergabe ist nicht verfuegbar."
    if not player.pause():
        return False, "Keine Wiedergabe aktiv."
    return True, "Musik pausiert."


def resume_local_music() -> Tuple[bool, str]:
    """Fortsetzt die lokale Musikwiedergabe."""
    player = get_player()
    if player is None:
        return False, "Lokale Musikwiedergabe ist nicht verfuegbar."
    if not player.resume():
        return False, "Keine Wiedergabe aktiv."
    return True, "Musik wird fortgesetzt."


def stop_local_music() -> Tuple[bool, str]:
    """Stoppt die lokale Musikwiedergabe."""
    player = get_player()
    if player is None:
        return False, "Lokale Musikwiedergabe ist nicht verfuegbar."
    if not player.stop():
        return False, "Keine Wiedergabe aktiv."
    return True, "Musik gestoppt."


def next_local_music() -> Tuple[bool, str]:
    """Naechsten Titel in der Playlist der lokalen Musik abspielt."""
    player = get_player()
    if player is None:
        return False, "Lokale Musikwiedergabe ist nicht verfuegbar."
    if not player.next():
        return False, "Kein weiterer Titel in der Playlist."
    return True, "Naechster Titel."
