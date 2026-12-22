"""Tests: Offline-Karten, persistenter Cache und Handy-Kartenansicht.

Lauf als eigenstaendiges Skript:
  venv-linux/bin/python tests/test_karten_handy.py
oder mit pytest (Funktionen test_*).

Geprueft wird:
- Geocoding/Route werden auf Platte gecacht (auch ohne Netz nutzbar).
- Ohne Netz und ohne Cache liefert die Route ehrlich die Luftlinie.
- "Route von mir nach X" mit Handy-Standort erzeugt eine lokale /map/<id>.
- /map/<id> und /api/maps/last liefern die Offline-Karte (SVG, kein CDN)
  und sind durch die Web-Auth geschuetzt.
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import tempfile
import time
import urllib.error

os.environ.setdefault("JARVIS_ROOT", tempfile.mkdtemp(prefix="jarvis_karten_test_"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, ".")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _isolate_root() -> str:
    """Eigene Daten-Wurzel pro Testfall (kein Schreiben in echte JarvisData)."""
    import jarvis.config.settings as settings

    root = tempfile.mkdtemp(prefix="jarvis_karten_case_")
    settings.JARVIS_ROOT = root
    return root


def _load_skill():
    path = os.path.join(ROOT, "skills", "maps.py")
    spec = importlib.util.spec_from_file_location("maps_skill_test", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _fake_http_factory():
    def fake_http(url, params=None):
        params = params or {}
        if "nominatim.openstreetmap.org/search" in url:
            query = str(params.get("q") or "")
            if "Testziel" in query:
                return [{"lat": "52.500000", "lon": "13.400000",
                         "display_name": "Testziel, Teststadt",
                         "name": "Testziel",
                         "category": "place"}]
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
        if "router.project-osrm.org" in url or "/route/v1/" in url:
            return {
                "code": "Ok",
                "routes": [{
                    "distance": 2200.0,
                    "duration": 240.0,
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[13.405, 52.52], [13.402, 52.51],
                                        [13.40, 52.50]],
                    },
                }],
            }
        if "photon.komoot.io" in url:
            return {"features": []}
        return {}

    return fake_http


def _offline_http(url, params=None):
    raise urllib.error.URLError("kein Netz (Test)")


def test_karten_cache_und_offline_route() -> None:
    _isolate_root()
    karten = _load_skill()
    from jarvis.tools import offline_maps

    karten._CACHE.clear()
    karten._http_json = _fake_http_factory()

    # 1) Online: Adresse und Route holen -> landet im Platten-Cache.
    center, err = karten._geocode("Teststrasse 1, Teststadt")
    assert center and err == "", (center, err)
    assert abs(center["lat"] - 52.52) < 1e-6
    goal, err = karten._geocode("Testziel")
    assert goal and err == "", (goal, err)

    a = {"lat": 52.52, "lon": 13.405}
    b = {"lat": 52.50, "lon": 13.40}
    route, err = karten._route(a, b, "auto")
    assert route and err == "", (route, err)
    assert not route.get("air") and len(route.get("geometry") or []) == 3
    assert route["seconds"] == 240.0

    # 2) Netz weg, RAM-Cache leer: Disk-Cache muss weiterhelfen.
    #    Eintraege kuenstlich altern lassen, damit der echte Offline-Fallback
    #    (nicht der frische Cache-Treffer) geprueft wird.
    import json as _json
    cache_path = offline_maps._data_path(offline_maps._CACHE_FILE)
    with open(cache_path, "r", encoding="utf-8") as fh:
        raw_cache = _json.load(fh)
    old_ts = time.time() - 8 * 24 * 3600
    for entry in (raw_cache.get("entries") or {}).values():
        entry["ts"] = old_ts
    with open(cache_path, "w", encoding="utf-8") as fh:
        _json.dump(raw_cache, fh, ensure_ascii=False)
    karten._http_json = _offline_http
    karten._CACHE.clear()
    cached_center, err = karten._geocode("Teststrasse 1, Teststadt")
    assert cached_center and err == "", (cached_center, err)
    assert abs(cached_center["lat"] - 52.52) < 1e-6

    cached_route, err = karten._route(a, b, "auto")
    assert cached_route and err == "", (cached_route, err)
    assert cached_route.get("offline") is True
    assert len(cached_route.get("geometry") or []) == 3
    assert cached_route["seconds"] == 240.0

    # 3) Unbekannte Strecke ohne Netz: Luftlinie, keine erfundene Fahrzeit.
    air_route, err = karten._route(a, {"lat": 52.60, "lon": 13.50}, "auto")
    assert air_route and err == "", (air_route, err)
    assert air_route.get("air") is True and air_route.get("offline") is True
    assert air_route["meters"] > 5000
    assert air_route["seconds"] == 0.0
    assert len(air_route["geometry"]) == 2

    # 4) Offline-Umkreissuche nutzt gespeicherte Treffer.
    karten._http_json = _fake_http_factory()
    pois = karten._poi_search("Edeka", a, 15)
    assert pois and pois[0]["name"] == "Edeka Test", pois
    karten._http_json = _offline_http
    karten._CACHE.clear()
    offline_pois = karten._offline_poi_search("Edeka", a, 15)
    assert offline_pois and offline_pois[0]["name"] == "Edeka Test", offline_pois

    # 5) Karten-Datei liegt wirklich auf Platte.
    assert os.path.isfile(os.path.join(offline_maps._data_path(offline_maps._CACHE_FILE)))


def test_handy_route_offline_karte() -> None:
    _isolate_root()
    karten = _load_skill()
    from jarvis import phone_location
    from jarvis.tools import offline_maps

    karten._CACHE.clear()
    karten._http_json = _fake_http_factory()
    # Ziel einmal online aufloesen, damit es offline im Cache liegt.
    goal, err = karten._geocode("Testziel")
    assert goal and err == "", (goal, err)

    # Handy-Standort (wie von der Jarvis-App im WebView gesendet).
    old_adb, old_http = phone_location._get_via_adb, phone_location._get_via_http
    phone_location.clear_web_location()
    ok, err = phone_location.store_web_location(52.52, 13.405, 20)
    assert ok, err
    phone_location._get_via_adb = lambda: (None, "")
    phone_location._get_via_http = lambda: (None, "")
    try:
        # Route online einmal cachen (liefert Geometrie).
        a = {"lat": 52.52, "lon": 13.405}
        b = {"lat": 52.50, "lon": 13.40}
        online_route, err = karten._route(a, b, "auto")
        assert online_route and len(online_route["geometry"]) == 3, (online_route, err)

        # Jetzt komplett offline: "Route von mir nach Testziel".
        # Routen-Cache altern lassen -> echter Offline-Rueckfall.
        import json as _json
        cache_path = offline_maps._data_path(offline_maps._CACHE_FILE)
        with open(cache_path, "r", encoding="utf-8") as fh:
            raw_cache = _json.load(fh)
        old_ts = time.time() - 8 * 24 * 3600
        for entry in (raw_cache.get("entries") or {}).values():
            entry["ts"] = old_ts
        with open(cache_path, "w", encoding="utf-8") as fh:
            _json.dump(raw_cache, fh, ensure_ascii=False)
        karten._http_json = _offline_http
        karten._CACHE.clear()
        ok, text = karten.run(action="route", von="mir", nach="Testziel",
                              modus="auto")
        assert ok, text
        match = re.search(r"/map/([A-Za-z0-9_-]+)", text)
        assert match, text
        map_id = match.group(1)
        record = offline_maps.get_map(map_id)
        assert record is not None
        assert record["kind"] == "route"
        assert record["offline"] is True
        assert len(record["points"]) == 3
        assert record["origin"]["lat"] == 52.52
        assert "google.com/maps" in record["google_url"]
        assert "Testziel" in (record["destination"]["label"] or "")

        # Karten-Ansicht: eigenstaendiges HTML/SVG, kein CDN/Leaflet.
        page = offline_maps.render_map_html(record)
        assert "<svg" in page and "polyline" in page
        assert "Route:" in page and "Testziel" in page
        assert "cdn" not in page.lower()
        assert "leaflet" not in page.lower()
        assert "/map/" not in page or "Zurueck zu Jarvis" in page
        assert "Google Maps" in page
    finally:
        phone_location._get_via_adb, phone_location._get_via_http = old_adb, old_http
        phone_location.clear_web_location()


def test_web_bridge_karten_routen() -> None:
    _isolate_root()
    from jarvis.config.settings import Settings
    from jarvis.bridge.web_bridge import WebBridge
    from jarvis.tools import offline_maps

    map_id = offline_maps.save_map({
        "kind": "route",
        "title": "Route: Start -> Ziel",
        "summary": "Auto: 2,2 km, ca. 4 Min. (ohne Stau)",
        "offline": True,
        "origin": {"lat": 52.52, "lon": 13.405, "label": "Start"},
        "destination": {"lat": 52.50, "lon": 13.40, "label": "Ziel"},
        "points": [[52.52, 13.405], [52.51, 13.402], [52.50, 13.40]],
        "google_url": "https://www.google.com/maps/dir/?api=1&destination=52.5,13.4",
        "mode": "Auto",
        "distance_m": 2200.0,
        "duration_s": 240.0,
    })

    class _FakeAgent:
        is_busy = False

    class _FakeWindow:
        def __init__(self) -> None:
            self.agent = _FakeAgent()

    bridge = WebBridge(Settings(), _FakeWindow())
    bridge._register_routes()
    client = bridge._app.test_client()
    r = client.get("/api/maps/last?max_age=300")
    assert r.status_code == 200, r.status_code
    data = r.get_json()
    assert data["ok"] is True and data["map"]["id"] == map_id, data
    r = client.get("/map/" + map_id)
    assert r.status_code == 200, r.status_code
    text = r.get_data(as_text=True)
    assert "<svg" in text and "polyline" in text and "Ziel" in text
    r = client.get("/api/maps/" + map_id)
    assert r.status_code == 200 and r.get_json()["map"]["id"] == map_id
    r = client.get("/api/maps/gibt_es_nicht")
    assert r.status_code == 404
    r = client.get("/map/gibt_es_nicht")
    assert r.status_code == 404

    # Passwortschutz: ohne Login kein Zugriff auf Karte/API.
    b2 = WebBridge(Settings(), _FakeWindow())
    b2.settings.web_password = "testpass123"
    b2.password = "testpass123"
    b2._register_routes()
    c2 = b2._app.test_client()
    phone = {"environ_base": {"REMOTE_ADDR": "192.168.1.50"}}
    assert c2.get("/api/maps/last", **phone).status_code == 401
    assert c2.get("/map/" + map_id, **phone).status_code == 401


def test_static_ui_und_skill_spiegel() -> None:
    app_js = open(os.path.join(ROOT, "jarvis", "bridge", "static", "app.js"),
                  encoding="utf-8").read()
    style = open(os.path.join(ROOT, "jarvis", "bridge", "static", "style.css"),
                 encoding="utf-8").read()
    assert "appendLinkedText" in app_js
    assert "addMapAction" in app_js
    assert "/api/maps/last" in app_js
    assert "bubble-map-btn" in style and "bubble-link" in style

    # Der Skill im JarvisData-Ordner ist ein identischer Spiegel.
    with open(os.path.join(ROOT, "skills", "maps.py"), "rb") as fh:
        source = fh.read()
    with open(os.path.join(ROOT, "JarvisData", "data", "skills", "maps.py"),
              "rb") as fh:
        mirror = fh.read()
    assert source == mirror, "JarvisData/data/skills/maps.py weicht ab"


if __name__ == "__main__":
    test_karten_cache_und_offline_route()
    test_handy_route_offline_karte()
    test_web_bridge_karten_routen()
    test_static_ui_und_skill_spiegel()
    print("ALL KARTEN/OFFLINE HANDY TESTS OK")
