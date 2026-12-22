"""Explizite Ziel-App/Quelle: 'im Browser', 'in Brave', 'in Spotify' sind verbindlich.

Der Nutzer hat gemeldet: Auf 'Oeffne das im Browser' folgte eine Antwort ueber
Spotify, und explizite Angaben wurden durch eine andere App ersetzt. Diese
Tests sichern die Erkennung, die strikte Ausfuehrung in media/app_control und
die Vorrang-Regel im Agenten ab.
"""
import os
import sys

sys.path.insert(0, ".")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from jarvis.ai import agent as agent_module  # noqa: E402
from jarvis.ai.command_fallback import (  # noqa: E402
    detect_command,
    detect_explicit_command,
)
from jarvis.tools import app_control, browser_control, media  # noqa: E402


# ---------------------------------------------------------------------------
# 1) Befehlserkennung: Browser-Angabe wird nie als App-Name missdeutet
# ---------------------------------------------------------------------------
def test_open_in_browser_is_open_url_not_app():
    assert detect_command("Öffne google.com im Browser") == (
        "open_url", {"url": "https://google.com"})
    assert detect_command("Oeffne google.com im Browser") == (
        "open_url", {"url": "https://google.com"})
    assert detect_command("Mach google.de im Browser auf") == (
        "open_url", {"url": "https://google.de"})
    assert detect_command("Kannst du google.de im Browser öffnen?") == (
        "open_url", {"url": "https://google.de"})
    assert detect_command("Zeig mir google.com im Browser") == (
        "open_url", {"url": "https://google.com"})


def test_known_website_in_browser():
    assert detect_command("Öffne Google Maps im Browser") == (
        "open_url", {"url": "https://www.google.com/maps"})
    assert detect_command("Öffne Spotify im Browser") == (
        "open_url", {"url": "https://open.spotify.com"})
    # Ohne 'im Browser' bleibt Spotify die App.
    assert detect_command("Öffne Spotify") == (
        "open_app", {"name": "Spotify"})


def test_named_browser_is_strict():
    assert detect_command("Öffne google.com in Brave") == (
        "browser_control",
        {"action": "open_url", "url": "https://google.com", "title": "Brave"},
    )
    assert detect_command("Öffne spotify.com in Chrome") == (
        "browser_control",
        {"action": "open_url", "url": "https://spotify.com", "title": "Chrome"},
    )


def test_deictic_target_is_not_an_app_name():
    # 'das'/'es' braucht den Gespraechsverlauf -> das Modell loest es auf.
    # Auf keinen Fall darf daraus open_app('im Browser') werden.
    for text in ("Öffne das im Browser", "Öffne es im Browser",
                 "Kannst du es im Browser öffnen?"):
        assert detect_command(text) is None, text
        assert detect_explicit_command(text) is None, text


def test_route_with_explicit_browser_routes_to_maps():
    assert detect_command("Öffne die Edeka Route in Brave") == (
        "maps", {"action": "route", "von": "mir", "nach": "Edeka"})
    assert detect_command("Öffne Route nach Edeka im Browser") == (
        "maps", {"action": "route", "von": "mir", "nach": "Edeka"})
    assert detect_command("Route zum Bäcker in Firefox") == (
        "maps", {"action": "route", "von": "mir", "nach": "Bäcker"})


# ---------------------------------------------------------------------------
# 2) Musik: explizite Quelle wird strikt uebernommen
# ---------------------------------------------------------------------------
def test_play_music_explicit_source_detection():
    assert detect_command("Spiele Shape of You in Spotify") == (
        "play_music", {"query": "Shape of You", "source": "spotify"})
    assert detect_command("Spiele Shape of You auf Spotify ab") == (
        "play_music", {"query": "Shape of You", "source": "spotify"})
    assert detect_command("Spiele Shape of You im Browser") == (
        "play_music", {"query": "Shape of You", "source": "browser"})
    assert detect_command("Spiele Shape of You in Brave") == (
        "play_music", {"query": "Shape of You", "source": "brave"})
    # Kein Song, sondern Wiedergabe-Steuerung.
    assert detect_command("Spiele weiter") == (
        "media_control", {"action": "play_pause"})


def test_media_explicit_spotify_never_falls_back_to_browser(monkeypatch):
    calls = []

    def fake_spotify(query, newest, deadline=None):
        calls.append(("spotify", query))
        return None, "Spotify/Spotube nicht verfuegbar"

    def fake_browser(query, newest, target, note="", deadline=None):
        calls.append(("browser", target))
        return True, "browser"

    monkeypatch.setattr(media, "_play_spotify", fake_spotify)
    monkeypatch.setattr(media, "_play_in_browser", fake_browser)

    ok, msg = media.play_music("Shape of You", "spotify")
    assert ok is False, msg
    assert calls == [("spotify", "Shape of You")], calls
    assert "nichts anderes" in msg


def test_media_explicit_browser_never_uses_spotify(monkeypatch):
    calls = []

    def fake_spotify(query, newest, deadline=None):
        calls.append(("spotify", query))
        return True, "spotify"

    def fake_browser(query, newest, target, note="", deadline=None):
        calls.append(("browser", target))
        return True, "browser"

    monkeypatch.setattr(media, "_play_spotify", fake_spotify)
    monkeypatch.setattr(media, "_play_in_browser", fake_browser)

    ok, msg = media.play_music("Shape of You", "browser")
    assert ok is True, msg
    assert calls == [("browser", "browser")], calls

    calls.clear()
    ok, msg = media.play_music("Shape of You", "in Brave")
    assert ok is True, msg
    assert calls == [("browser", "brave")], calls


def test_normalize_source_understands_browser_phrases():
    assert media._normalize_source("im Browser") == "browser"
    assert media._normalize_source("Standardbrowser") == "browser"
    assert media._normalize_source("in Brave") == "brave"
    assert media._normalize_source("auf Spotify") == "spotify"
    assert media._normalize_source("in YouTube Music") == "youtubemusic"


# ---------------------------------------------------------------------------
# 3) Ausfuehrung: genannter Browser strikt, kein stiller Ausweich-Browser
# ---------------------------------------------------------------------------
def test_open_url_uses_named_browser_and_reports_missing(monkeypatch):
    seen = []

    def fake_open(url, browser):
        seen.append((url, browser))
        return True

    monkeypatch.setattr(media, "_open_in_browser", fake_open)
    ok, msg = app_control.open_url("https://example.com", "Brave")
    assert ok is True and "Brave" in msg, msg
    assert seen == [("https://example.com", "brave")], seen

    monkeypatch.setattr(media, "_open_in_browser", lambda url, browser: False)
    ok, msg = app_control.open_url("https://example.com", "Brave")
    assert ok is False, msg
    assert "keinen anderen Browser" in msg


def test_browser_control_open_url_passes_browser_title(monkeypatch):
    seen = {}

    def fake_open(url, browser=""):
        seen["url"] = url
        seen["browser"] = browser
        return True, "ok"

    monkeypatch.setattr(app_control, "open_url", fake_open)
    ok, _msg = browser_control.browser_control(
        action="open_url", url="https://example.com", title="Chrome")
    assert ok is True
    assert seen == {"url": "https://example.com", "browser": "Chrome"}, seen


# ---------------------------------------------------------------------------
# 4) Agent: Modell-Fehlgriff wird auf die explizite Ziel-App umgebogen
# ---------------------------------------------------------------------------
def test_reroute_overrides_wrong_tool_and_source():
    tool, args = agent_module._reroute_tool_call(
        "Spiele Shape of You in Spotify", "play_music",
        {"query": "Shape of You", "source": "youtube"})
    assert (tool, args) == (
        "play_music", {"query": "Shape of You", "source": "spotify"})

    tool, args = agent_module._reroute_tool_call(
        "Spiele Shape of You im Browser", "play_music",
        {"query": "Shape of You", "source": "spotify"})
    assert (tool, args) == (
        "play_music", {"query": "Shape of You", "source": "browser"})

    tool, args = agent_module._reroute_tool_call(
        "Öffne google.com im Browser", "open_app",
        {"name": "google.com im Browser"})
    assert (tool, args) == ("open_url", {"url": "https://google.com"})

    tool, args = agent_module._reroute_tool_call(
        "Öffne google.com in Brave", "open_url",
        {"url": "https://google.com"})
    assert (tool, args) == (
        "browser_control",
        {"action": "open_url", "url": "https://google.com", "title": "Brave"},
    )

    # Ohne explizite Angabe bleibt die Modell-Wahl unangetastet.
    tool, args = agent_module._reroute_tool_call(
        "Öffne Spotify", "open_app", {"name": "Spotify"})
    assert (tool, args) == ("open_app", {"name": "Spotify"})
