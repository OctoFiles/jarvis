"""Tests fuer Schritt 6: maps.

Der alte Skill karten wird zu einem Werkzeug maps mit den Aktionen geocode,
route, nearby und open zusammengefuehrt. Der Alias karten -> maps bleibt
erhalten; die vorhandene OpenStreetMap-/OSRM-/Cache-/Handy-/Wohnort-Logik
wird wiederverwendet. "Wie komme ich zum naechsten Supermarkt?" muss maps
nutzen.
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import urllib.parse

os.environ.setdefault("JARVIS_ROOT", tempfile.mkdtemp(prefix="jarvis_maps_test_"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("JARVIS_NO_CONFIG_WRITE", "1")
sys.path.insert(0, ".")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_maps():
    path = os.path.join(ROOT, "skills", "maps.py")
    spec = importlib.util.spec_from_file_location("maps_skill_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _fake_http(url, params=None):
    params = params or {}
    if "nominatim.openstreetmap.org/search" in url:
        query = str(params.get("q") or "")
        if "Testziel" in query:
            return [{"lat": "52.500000", "lon": "13.400000",
                     "display_name": "Testziel, Teststadt",
                     "name": "Testziel", "category": "place"}]
        if "Teststrasse" in query or "Teststraße" in query:
            return [{"lat": "52.520000", "lon": "13.405000",
                     "display_name": "Teststrasse 1, Teststadt"}]
        if "Edeka" in query:
            return [{"lat": "52.505000", "lon": "13.410000",
                     "name": "Edeka Test",
                     "display_name": "Edeka Test, Teststadt",
                     "category": "shop",
                     "address": {"road": "Hauptstrasse", "city": "Teststadt"}}]
        return []
    if "phone" in url or "routing.openstreetmap.de" in url:
        if "/route/v1/" not in url:
            return {}
    if "router.project-osrm.org" in url or "/route/v1/" in url:
        return {
            "code": "Ok",
            "routes": [{
                "distance": 2200.0,
                "duration": 240.0,
                "geometry": {
                    "type": "LineString",
                    "coordinates": [[13.405, 52.52], [13.402, 52.51],
                                    [13.4, 52.50]],
                },
            }],
        }
    return {}


def test_maps_schema_und_alias_karten() -> None:
    maps = _load_maps()
    assert maps.TOOL["name"] == "maps"
    assert maps.TOOL["parameters"]["action"]["enum"] == [
        "geocode", "route", "nearby", "open"]

    from jarvis.config.settings import Settings
    from jarvis.tools.registry import TOOL_NAME_ALIASES, ToolRegistry

    registry = ToolRegistry(Settings())
    names = set(registry.names)
    assert "maps" in names
    assert "karten" not in names
    assert TOOL_NAME_ALIASES["karten"] == "maps"
    assert registry.get("karten") is registry.get("maps")
    assert registry.resolve_alias("karten", {"action": "route"}) == (
        "maps", "route")

    # Alte karten-Aktionen werden auf die vier maps-Aktionen abgebildet.
    args = {"action": "standort"}
    ok, msg = registry.validate("karten", args)
    assert ok, msg
    assert args["action"] == "geocode" and args["wo"] == "mir"

    args = {"action": "naehe", "was": "Supermarkt", "wo": "mir"}
    ok, msg = registry.validate("karten", args)
    assert ok, msg
    assert args["action"] == "nearby"

    # Die Frage muss maps auswaehlen koennen.
    specs = registry.specs_json(query="Wie komme ich zum nächsten Supermarkt?")
    assert '"name": "maps"' in specs


def test_maps_aktionen_geocode_route_nearby_open(monkeypatch) -> None:
    maps = _load_maps()
    maps._CACHE.clear()
    maps._LAST_NOMINATIM = 0.0
    maps._http_json = _fake_http
    monkeypatch.setattr(maps, "_reverse_geocode",
                        lambda lat, lon: "Teststrasse 1, Teststadt")

    ok, text = maps.run(action="geocode", wo="Teststrasse 1, Teststadt")
    assert ok and "52.520000" in text, text

    ok, text = maps.run(action="route", von="Teststrasse 1, Teststadt",
                        nach="Testziel", modus="auto")
    assert ok and "2,2 km" in text, text
    assert "destination=Testziel" in text and "origin=" in text
    assert "travelmode=driving" in text

    ok, text = maps.run(action="nearby", was="Edeka",
                        wo="Teststrasse 1, Teststadt")
    assert ok and "Edeka Test" in text, text

    # open: Google-Maps-Routenlink im Format destination/origin/travelmode.
    captured = []
    import jarvis.tools.app_control as app_control

    monkeypatch.setattr(
        app_control, "open_url",
        lambda url: captured.append(url) or (True, "geoeffnet"))
    ok, text = maps.run(action="open", von="Teststrasse 1, Teststadt",
                        nach="Testziel", modus="fahrrad")
    assert ok and "Google Maps" in text, text
    assert len(captured) == 1
    url = captured[0]
    assert url.startswith(
        "https://www.google.com/maps/dir/?api=1&destination=Testziel&origin=")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert query["destination"] == ["Testziel"]
    assert query["origin"] == ["Teststrasse 1, Teststadt"]
    assert query["travelmode"] == ["bicycling"]


def test_maps_handy_standort_und_wohnort(monkeypatch) -> None:
    maps = _load_maps()
    maps._CACHE.clear()
    maps._LAST_NOMINATIM = 0.0
    maps._http_json = _fake_http
    monkeypatch.setattr(maps, "_reverse_geocode",
                        lambda lat, lon: "Teststrasse 1, Teststadt")

    from jarvis import phone_location

    monkeypatch.setattr(
        phone_location, "get_phone_location",
        lambda: ({"lat": 52.52, "lon": 13.405, "acc": 20,
                  "age_s": 1, "fresh": True}, ""))
    ok, text = maps.run(action="geocode", wo="mir")
    assert ok and "Handy-Standort" in text and "52.520000" in text, text

    # Handy-Standort als Start fuer open (Google-Maps-Link mit Koordinaten).
    captured = []
    import jarvis.tools.app_control as app_control

    monkeypatch.setattr(
        app_control, "open_url",
        lambda url: captured.append(url) or (True, "geoeffnet"))
    ok, text = maps.run(action="open", von="mir", nach="Edeka", modus="auto")
    assert ok and captured, text
    query = urllib.parse.parse_qs(urllib.parse.urlparse(captured[0]).query)
    assert query["origin"] == ["52.520000,13.405000"]
    assert query["destination"] == ["Edeka"]

    # Wohnort merken ueber geocode + wohnort=true (bestehende _save_home-Logik).
    saved = {}

    def fake_set(name, value):
        saved[name] = value
        return True

    import jarvis.secrets_store as secrets_store

    monkeypatch.setattr(secrets_store, "set_value", fake_set)
    ok, text = maps.run(action="geocode", wo="Teststrasse 1, Teststadt",
                        wohnort=True)
    assert ok and "Wohnort gespeichert" in text, text
    assert saved.get("HOME_ADDRESS") == "Teststrasse 1, Teststadt"


def test_maps_legacy_aufrufe_und_arg_aliase() -> None:
    from jarvis.config.settings import Settings
    from jarvis.tools.registry import ToolRegistry

    registry = ToolRegistry(Settings())
    for raw, action, wo in [
        ({"wo": "Berlin"}, "geocode", "Berlin"),
        ({"von": "Berlin", "nach": "Hamburg"}, "route", None),
        ({"was": "Edeka"}, "nearby", None),
        ({"address": "Berlin"}, "geocode", "Berlin"),
    ]:
        args = dict(raw)
        ok, msg = registry.validate("karten", args)
        assert ok, (raw, msg)
        assert args["action"] == action, (raw, args)
        if wo is not None:
            assert args["wo"] == wo, (raw, args)

    # Arg-Alias hat Vorrang vor dem Live-Standard 'wo=mir'.
    args = {"action": "standort", "address": "Berlin"}
    ok, msg = registry.validate("maps", args)
    assert ok, msg
    assert args["action"] == "geocode" and args["wo"] == "Berlin", args

    args = {"action": "standort"}
    ok, msg = registry.validate("maps", args)
    assert ok, msg
    assert args["action"] == "geocode" and args["wo"] == "mir", args


def test_maps_nachster_bahnhof_und_open_ohne_start(monkeypatch) -> None:
    from jarvis.ai.command_fallback import detect_command

    cmd = detect_command("Wie komme ich zum nächsten Bahnhof?")
    assert cmd is not None and cmd[0] == "maps", cmd
    assert cmd[1]["action"] == "nearby", cmd
    assert cmd[1]["was"].lower() == "bahnhof", cmd
    assert cmd[1]["wo"] == "mir", cmd

    maps = _load_maps()
    maps._CACHE.clear()
    monkeypatch.setattr(maps, "_home_address", lambda: "")

    from jarvis import phone_location

    monkeypatch.setattr(phone_location, "get_phone_location",
                        lambda: (None, "Handy nicht erreichbar"))
    captured = []
    import jarvis.tools.app_control as app_control

    monkeypatch.setattr(
        app_control, "open_url",
        lambda url: captured.append(url) or (True, "geoeffnet"))
    ok, text = maps.run(action="open", von="mir", nach="Edeka")
    assert not ok and "Start" in text, text
    assert captured == [], captured


def test_supermarkt_frage_nutzt_maps() -> None:
    from jarvis.ai.command_fallback import detect_command
    from jarvis.ai import agent as agent_mod

    cmd = detect_command("Wie komme ich zum nächsten Supermarkt?")
    assert cmd is not None and cmd[0] == "maps", cmd
    assert cmd[1]["action"] == "nearby", cmd
    assert cmd[1]["was"].lower() == "supermarkt", cmd
    assert cmd[1]["wo"] == "mir", cmd

    rerouted = agent_mod._reroute_tool_call(
        "Wie komme ich zum nächsten Supermarkt?",
        "open_app", {"name": "Supermarkt"})
    assert rerouted == (
        "maps", {"action": "nearby", "was": "Supermarkt",
                 "wo": "mir", "modus": "auto"}), rerouted

    rerouted = agent_mod._reroute_tool_call(
        "Wo ist mein Standort?", "open_path", {"path": "~/Dokumente"})
    assert rerouted == (
        "maps", {"action": "geocode", "wo": "mir"}), rerouted
