"""Karten & Routen ueber OpenStreetMap (ohne API-Key, ohne Google-Konto).

Google Maps braucht einen API-Key mit Abrechnungskonto. Fuer Fragen wie
"Wie weit ist der naechste Edeka?" reichen freie OpenStreetMap-Dienste:
* Nominatim findet Adressen und Orte (Geocoding + Umkreissuche).
* OSRM berechnet Strecke und Fahrzeit (Auto, Fahrrad, Fuss).

Das Werkzeug ``maps`` vereint diese Logik mit den Aktionen geocode, route,
nearby und open. Jeder Treffer enthaelt zusaetzlich einen Google-Maps-Link;
``open`` oeffnet den Routenlink direkt im Browser. Ergebnisse werden 12 Stunden
im Speicher gehalten (Nominatim bittet um Caching und hoechstens eine Anfrage
pro Sekunde).
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
import urllib.parse
import urllib.request

TOOL = {
    "name": "maps",
    "description": (
        "Karten & Navigation (OpenStreetMap/OSRM): action='geocode' Adresse/Ort aufloesen "
        "('mir'/'hier' = Handy-Standort, 'zuhause' = Wohnort; wohnort=true merkt Adresse); "
        "action='route' Route von->nach (Auto/Fahrrad/Fuss); "
        "action='nearby' naechsten Ort/POI suchen (was, wo); "
        "action='open' Google-Maps-Routenlink im Browser oeffnen (von, nach, modus). "
        "km, Min.; Google-Maps-Links."
    ),
    "parameters": {
        "action": {
            "type": "string",
            "enum": ["geocode", "route", "nearby", "open"],
            "description": "geocode | route | nearby | open",
        },
        "was": {"type": "string",
                "description": "Suchbegriff fuer action='nearby', z.B. 'Edeka' oder 'Apotheke'"},
        "wo": {"type": "string",
               "description": "Adresse, Ort oder 'von mir'/'hier' (Handy-Standort) bzw. 'zuhause' (Wohnort)"},
        "von": {"type": "string", "description": "Startadresse oder 'mir'/'hier'/'zuhause' (route/open)"},
        "nach": {"type": "string", "description": "Zieladresse oder Zielname (route/open)"},
        "modus": {"type": "string", "description": "auto | fahrrad | fuss (Standard: auto)"},
        "radius_km": {"type": "integer", "description": "Suchradius in km (Standard 15)"},
        "anzahl": {"type": "integer", "description": "Wie viele Treffer (1-5, Standard 3)"},
        "wohnort": {"type": "boolean",
                    "description": "Nur action='geocode': Adresse als Wohnort merken (zuhause)"},
    },
    "required": ["action"],
    "tier": 1,
}

_UA = "JarvisAssistant/1.0 (privater Sprachassistent; local@jarvis.local)"
_TIMEOUT = 15
_NOMINATIM = "https://nominatim.openstreetmap.org"
_ROUTERS = {
    "auto": ("https://router.project-osrm.org/route/v1/driving", "Auto"),
    "fahrrad": ("https://routing.openstreetmap.de/routed-bike/route/v1/bike", "Fahrrad"),
    "fuss": ("https://routing.openstreetmap.de/routed-foot/route/v1/foot", "Fussweg"),
}
_MODUS_ALIASES = {
    "auto": "auto", "car": "auto", "driving": "auto", "pkw": "auto",
    "fahrrad": "fahrrad", "bike": "fahrrad", "bicycle": "fahrrad",
    "rad": "fahrrad", "cycling": "fahrrad",
    "fuss": "fuss", "fuß": "fuss", "foot": "fuss", "walk": "fuss",
    "walking": "fuss", "laufen": "fuss", "zu fuss": "fuss", "zu fuß": "fuss",
}
_GOOGLE_TRAVEL = {"auto": "driving", "fahrrad": "bicycling", "fuss": "walking"}
_POI_SKIP_CATEGORIES = frozenset({
    "highway", "place", "boundary", "waterway", "railway", "landuse",
    "natural", "admin", "aeroway",
})

_CACHE = {}
_CACHE_TTL = 12 * 3600
# Platten-Cache (offline-faehig): Geocoding/POI lange, Routen eine Woche.
_DISK_TTL_GEO = 30 * 24 * 3600
_DISK_TTL_ROUTE = 7 * 24 * 3600
_LAST_NOMINATIM = 0.0
_NOM_LOCK = threading.Lock()


def _om():
    """Offline-Karten-Modul (Cache + lokale Kartenansicht), oder None."""
    try:
        from jarvis.tools import offline_maps
        return offline_maps
    except Exception:  # noqa: BLE001 - darf den Skill nie blockieren
        return None
_HOME_SECRET = "HOME_ADDRESS"
_HOME_WORDS = frozenset({
    "zuhause", "zu hause", "home", "mein zuhause", "mein haus", "daheim",
})
_LIVE_WORDS = frozenset({
    "", "mir", "mich", "bei mir", "von mir", "mein standort", "meinen standort",
    "mein aktueller standort", "aktueller standort", "aktuellen standort",
    "standort", "hier", "von hier", "wo ich bin", "wo bin ich",
    "wo befinde ich mich", "mein handy", "handy",
    "handy-standort", "handy standort", "meine position", "position", "mein ort",
})
_SOFT_LIVE_WORDS = frozenset({"", "mir", "mich", "bei mir", "von mir"})


# ---------------------------------------------------------------------------
# Netz & Cache
# ---------------------------------------------------------------------------
def _http_json(url: str, params=None) -> object:
    full = url + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(full, headers={
        "User-Agent": _UA,
        "Accept": "application/json",
        "Accept-Language": "de-DE,de;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        body = resp.read().decode("utf-8", "replace")
    return json.loads(body) if body.strip() else {}


def _disk_get(key: str, max_age: float, allow_stale: bool = False):
    om = _om()
    if om is None:
        return None, 0.0, True
    return om.cache_get(key, max_age=max_age, allow_stale=allow_stale)


def _disk_put(key: str, data) -> None:
    om = _om()
    if om is not None:
        om.cache_put(key, data)


def _nominatim(endpoint: str, params: dict):
    """Nominatim-Abfrage mit RAM- und Platten-Cache, hoechstens 1 Anfrage/s.

    Ist das Netz weg, wird ein gespeicherter Treffer aus dem Platten-Cache
    als Offline-Rueckfall geliefert.
    """
    global _LAST_NOMINATIM
    sorted_params = tuple(sorted((str(k), str(v)) for k, v in params.items()))
    key = ("nom", endpoint, sorted_params)
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1]
    om = _om()
    disk_key = om.cache_key("nom", endpoint, sorted_params) if om else ""
    if om:
        cached, ts, _stale = om.cache_get(disk_key, max_age=_CACHE_TTL,
                                          allow_stale=False)
        if cached is not None:
            _CACHE[key] = (ts or time.time(), cached)
            return cached
    with _NOM_LOCK:
        wait = 1.1 - (time.time() - _LAST_NOMINATIM)
        if wait > 0:
            time.sleep(wait)
        try:
            try:
                data = _http_json(_NOMINATIM + endpoint, params)
            except Exception:
                if om:
                    cached, ts, _stale = om.cache_get(
                        disk_key, max_age=_CACHE_TTL, allow_stale=True)
                    if cached is not None:
                        _CACHE[key] = (ts or time.time(), cached)
                        return cached
                raise
        finally:
            _LAST_NOMINATIM = time.time()
    _CACHE[key] = (time.time(), data)
    _disk_put(disk_key, data)
    return data


# ---------------------------------------------------------------------------
# Adressen & Entfernungen
# ---------------------------------------------------------------------------
def _photon_geocode(text: str):
    """Fuzzy-Fallback ueber Photon (OpenStreetMap), z.B. bei Tippfehlern."""
    key = ("photon", text)
    hit = _CACHE.get(key)
    om = _om()
    disk_key = om.cache_key("photon", text) if om else ""
    if hit and time.time() - hit[0] < _CACHE_TTL:
        data = hit[1]
    else:
        if om:
            data, ts, _stale = om.cache_get(disk_key, max_age=_DISK_TTL_GEO,
                                            allow_stale=False)
            if data is not None:
                _CACHE[key] = (ts or time.time(), data)
                return _photon_result(data, text)
        try:
            data = _http_json("https://photon.komoot.io/api/",
                              {"q": text, "limit": 1, "lang": "de"})
        except Exception:  # noqa: BLE001 - Fallback darf scheitern
            if om:
                data, ts, _stale = om.cache_get(
                    disk_key, max_age=_DISK_TTL_GEO, allow_stale=True)
                if data is not None:
                    _CACHE[key] = (ts or time.time(), data)
                    return _photon_result(data, text)
            return None
        _CACHE[key] = (time.time(), data)
        _disk_put(disk_key, data)
    return _photon_result(data, text)


def _photon_result(data, text=""):
    feats = (data or {}).get("features") if isinstance(data, dict) else None
    if not isinstance(feats, list) or not feats:
        return None
    top = feats[0] if isinstance(feats[0], dict) else {}
    return _photon_feature(top, text)


def _photon_feature(top: dict, text: str):
    coords = (top.get("geometry") or {}).get("coordinates") or []
    props = top.get("properties") if isinstance(top.get("properties"), dict) else {}
    try:
        lon, lat = float(coords[0]), float(coords[1])
    except (IndexError, TypeError, ValueError):
        return None
    street = " ".join(str(x) for x in (props.get("street"), props.get("housenumber")) if x)
    city = str(props.get("city") or props.get("town") or props.get("village") or "")
    tail = " ".join(x for x in (str(props.get("postcode") or ""), city) if x)
    label = (str(props.get("name") or "")
             or ", ".join(x for x in (street, tail) if x) or text)
    return {"lat": lat, "lon": lon, "name": label}


def _home_address() -> str:
    """Gespeicherter Wohnort (fuer 'von mir'/'zuhause')."""
    try:
        from jarvis import secrets_store
        return str(secrets_store.get(_HOME_SECRET) or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def _reverse_geocode(lat: float, lon: float) -> str:
    """Kurze Adresse zu Koordinaten (fuer Anzeige des Handy-Standorts)."""
    key = ("reverse", round(lat, 6), round(lon, 6))
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        data = hit[1]
    else:
        try:
            data = _nominatim("/reverse", {
                "lat": "%.6f" % lat, "lon": "%.6f" % lon, "format": "jsonv2",
                "zoom": 18, "addressdetails": 1, "accept-language": "de",
            })
        except Exception:  # noqa: BLE001 - Adresse ist nur Beiwerk
            data = {}
        _CACHE[key] = (time.time(), data)
    addr = data.get("address") if isinstance(data, dict) else None
    if not isinstance(addr, dict):
        return ""
    road = str(addr.get("road") or addr.get("pedestrian")
               or addr.get("footway") or "").strip()
    number = str(addr.get("house_number") or "").strip()
    street = (road + (" " + number if number else "")).strip()
    city = str(addr.get("city") or addr.get("town") or addr.get("village")
               or addr.get("municipality") or "").strip()
    postcode = str(addr.get("postcode") or "").strip()
    place = " ".join(part for part in (postcode, city) if part)
    return ", ".join(part for part in (street, place) if part)


def _phone_place():
    """Aktuellen Handy-Standort holen -> (center|None, Fehler)."""
    try:
        from jarvis import phone_location
    except Exception as exc:  # noqa: BLE001
        return None, "Standortmodul nicht verfuegbar: %s" % exc
    loc, err = phone_location.get_phone_location()
    if not loc:
        return None, err or "Handy-Standort nicht verfuegbar."
    center = {"lat": loc["lat"], "lon": loc["lon"], "name": "",
              "source": "handy", "accuracy": loc.get("acc"),
              "age_s": loc.get("age_s"), "fresh": loc.get("fresh")}
    center["name"] = _reverse_geocode(center["lat"], center["lon"]) or "aktueller Standort"
    return center, ""


def _place_label(center: dict, fallback: str = "", note: str = "") -> str:
    if center.get("source") != "handy":
        base = str(fallback or "").strip()
        return ("%s (%s)" % (base, note)) if (base and note) else base
    name = str(center.get("name") or "aktueller Standort")
    extras = ["Handy-Standort"]
    acc = center.get("accuracy")
    if isinstance(acc, (int, float)) and acc > 0:
        extras.append("ca. %d m genau" % int(round(acc)))
    if not center.get("fresh", True):
        age = int(center.get("age_s") or 0)
        extras.append("vor %d Min." % max(1, age // 60))
    return "%s (%s)" % (name, ", ".join(extras))


def _resolve_place(text: str, allow_home_fallback: bool = True):
    """Ort fuer Suche/Route aufloesen -> (center|None, label, Fehler, quelle).

    'mir'/'von mir'/'hier'/'mein Standort' holen zuerst den Handy-Standort
    per USB, WLAN oder Tailscale-App. Bei 'mir'/'von mir' und wenn das Handy nicht erreichbar ist,
    gilt der gespeicherte Wohnort als Rueckfall. 'zuhause' nutzt direkt den
    gespeicherten Wohnort.
    """
    raw = str(text or "").strip()
    key = raw.lower()
    if key in _LIVE_WORDS:
        center, err = _phone_place()
        if center:
            return center, _place_label(center), "", "handy"
        soft = key in _SOFT_LIVE_WORDS
        if soft and allow_home_fallback:
            home = _home_address()
            if home:
                hc, herr = _geocode(home)
                if hc:
                    note = "Wohnort; Handy-Standort nicht verfuegbar"
                    return hc, _place_label(hc, home, note), "", "home"
                return None, "", herr, ""
        msg = err or "Handy-Standort nicht verfuegbar."
        if soft and allow_home_fallback:
            msg += (" Einen gespeicherten Wohnort gibt es auch nicht. Bitte "
                    "Adresse nennen oder mit 'Merk dir meinen Wohnort: ...' speichern.")
        return None, "", msg, ""
    if key in _HOME_WORDS:
        home = _home_address()
        if not home:
            return None, "", ("Ich kenne deinen Wohnort noch nicht. Sag mir deine "
                              "Adresse (Strasse, Hausnummer, PLZ, Ort) oder merke "
                              "sie mit 'Merk dir meinen Wohnort: ...'."), ""
        center, err = _geocode(home)
        return center, home, err, "home"
    center, err = _geocode(raw)
    return center, raw, err, "address"


def _offline_geocode(text: str):
    """Adresse aus dem gespeicherten Karten-Cache suchen (ohne Internet).

    Durchsucht alle zwischengespeicherten Nominatim-Suchtreffer nach den
    Stichworten. Robuster Rueckfall, wenn der Kartendienst offline ist.
    """
    om = _om()
    if om is None:
        return None
    query = str(text or "").strip().lower()
    tokens = [t for t in re.findall(r"[a-z0-9\u00e4\u00f6\u00fc\u00df]+", query)
              if len(t) >= 3]
    if not tokens:
        return None
    best = None
    for _key, data, ts in om.cache_iter():
        if not isinstance(data, list):
            continue
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                lat = float(item["lat"])
                lon = float(item["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            hay = (str(item.get("display_name") or "") + " "
                   + str(item.get("name") or "")).lower()
            if not hay.strip():
                continue
            score = sum(1 for token in tokens if token in hay)
            if score <= 0:
                continue
            cand = (score, ts, {
                "lat": lat, "lon": lon,
                "name": str(item.get("display_name") or item.get("name") or text),
                "offline": True,
            })
            if best is None or cand[:2] > best[:2]:
                best = cand
    return best[2] if best else None


def _geocode(place: str):
    """Adresse/Ort -> {"lat", "lon", "name"} oder (None, Fehlertext).

    Erst Nominatim, bei Tippfehlern zusaetzlich Photon als Fuzzy-Fallback.
    "Landkreis X" wird dabei zu "X" vereinfacht. Ist kein Netz da, greifen
    Platten-Cache und gespeicherte Suchtreffer (Offline-Suche).
    """
    text = str(place or "").strip()
    if not text:
        return None, "Keine Adresse angegeben. Bitte Strasse, Hausnummer und Ort nennen."
    cleaned = re.sub(r"\b(?:landkreis|kreis)\s+", "", text, flags=re.IGNORECASE).strip()
    variants = [text] + ([cleaned] if cleaned and cleaned != text else [])
    last_error = ""
    for query in variants:
        try:
            data = _nominatim("/search", {
                "q": query, "format": "jsonv2", "limit": 1,
                "addressdetails": 1, "accept-language": "de",
            })
        except Exception as exc:  # noqa: BLE001 - Netzfehler als Text melden
            last_error = str(exc)
            continue
        if not isinstance(data, list) or not data:
            continue
        top = data[0]
        try:
            return {
                "lat": float(top["lat"]),
                "lon": float(top["lon"]),
                "name": str(top.get("display_name") or query),
            }, ""
        except (KeyError, TypeError, ValueError):
            continue
    # Photon zuerst mit der bereinigten Variante (ohne "Landkreis "), damit
    # der Zusatz nicht zu einem falschen Ort im Landkreis fuehrt.
    for query in reversed(variants):
        fuzzy = _photon_geocode(query)
        if fuzzy:
            return fuzzy, ""
    # Zuletzt: Offline-Suche im Platten-Cache (auch bei abweichendem Wortlaut).
    offline = _offline_geocode(text)
    if offline:
        return offline, ""
    if last_error:
        return None, "Kartendienst nicht erreichbar: %s" % last_error
    return None, ("Adresse '%s' nicht gefunden. Bitte Strasse, Hausnummer, "
                  "PLZ und Ort nennen." % text)


def _save_home(place: str):
    """Wohnort speichern (nach Pruefung per Geocoder)."""
    text = str(place or "").strip()
    if not text:
        return False, "Welche Adresse soll dein Wohnort sein?"
    center, err = _geocode(text)
    if not center:
        return False, err
    try:
        from jarvis import secrets_store
        if not secrets_store.set_value(_HOME_SECRET, text):
            return False, "Konnte den Wohnort nicht speichern."
    except Exception as exc:  # noqa: BLE001
        return False, "Konnte den Wohnort nicht speichern: %s" % exc
    return True, ("Wohnort gespeichert: %s. Bei 'von mir' nutze ich diese Adresse."
                  % text)


def _distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Luftlinie in Kilometern (Haversine)."""
    radius = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * radius * math.asin(min(1.0, math.sqrt(a)))


def _fmt_km(km: float) -> str:
    return ("%.1f km" % km).replace(".", ",")


def _fmt_min(seconds: float) -> str:
    minutes = max(1, int(round(seconds / 60.0)))
    if minutes >= 60:
        hours, rest = divmod(minutes, 60)
        return ("%d Std. %d Min." % (hours, rest)) if rest else ("%d Std." % hours)
    return "ca. %d Min." % minutes


def _normalize_mode(raw) -> tuple:
    text = str(raw or "auto").strip().lower()
    mode = _MODUS_ALIASES.get(text, "auto")
    return mode, _ROUTERS[mode][1]


def _google_maps_dir_url(origin: str, destination: str,
                          modus: str = "auto") -> str:
    """Google-Maps-Routenlink im Format destination/origin/travelmode."""
    mode, _label = _normalize_mode(modus)
    return (
        "https://www.google.com/maps/dir/?api=1&destination=%s&origin=%s&travelmode=%s"
        % (urllib.parse.quote_plus(str(destination or "").strip()),
           urllib.parse.quote_plus(str(origin or "").strip()),
           _GOOGLE_TRAVEL.get(mode, "driving"))
    )


def _address_short(item: dict) -> str:
    """Kurze Adresse aus Nominatim-addressdetails bauen."""
    addr = item.get("address") if isinstance(item.get("address"), dict) else {}
    road = str(addr.get("road") or "").strip()
    number = str(addr.get("house_number") or "").strip()
    street = (road + " " + number).strip() if road else ""
    city = (addr.get("village") or addr.get("city") or addr.get("town")
            or addr.get("municipality") or addr.get("hamlet") or "")
    zipcode = str(addr.get("postcode") or "").strip()
    tail = " ".join(x for x in (zipcode, str(city).strip()) if x)
    return ", ".join(x for x in (street, tail) if x)


def _poi_label(item: dict, fallback: str) -> str:
    name = str(item.get("name") or "").strip()
    if not name:
        name = str(item.get("display_name") or fallback).split(",")[0].strip()
    addr = _address_short(item)
    return "%s (%s)" % (name, addr) if addr else name


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------
def _decode_polyline(encoded: str):
    """OSRM-Polyline (precision 5) -> Liste (lat, lon)."""
    if not encoded:
        return []
    try:
        coords = []
        index = lat = lon = 0
        length = len(encoded)
        while index < length:
            for target in ("lat", "lon"):
                shift = result = 0
                while True:
                    if index >= length:
                        return coords
                    b = ord(encoded[index]) - 63
                    index += 1
                    result |= (b & 0x1F) << shift
                    shift += 5
                    if b < 0x20:
                        break
                delta = ~(result >> 1) if (result & 1) else (result >> 1)
                if target == "lat":
                    lat += delta
                else:
                    lon += delta
            coords.append((lat / 1e5, lon / 1e5))
        return coords
    except Exception:  # noqa: BLE001 - kaputte Geometrie darf Route nicht killen
        return []


def _route_result(data):
    """OSRM-Antwort -> {meters, seconds, geometry, air, offline} oder None."""
    routes = (data or {}).get("routes") or []
    if not routes:
        return None
    rt = routes[0] if isinstance(routes[0], dict) else {}
    try:
        meters = float(rt.get("distance") or 0)
        seconds = float(rt.get("duration") or 0)
    except (TypeError, ValueError):
        return None
    geometry = []
    geo = rt.get("geometry")
    if isinstance(geo, dict):
        coords = geo.get("coordinates")
        if isinstance(coords, list):
            for pair in coords:
                if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                    try:
                        # GeoJSON ist [lon, lat].
                        geometry.append([float(pair[1]), float(pair[0])])
                    except (TypeError, ValueError):
                        continue
    elif isinstance(geo, str) and geo:
        geometry = [[lat, lon] for lat, lon in _decode_polyline(geo)]
    return {"meters": meters, "seconds": seconds,
            "geometry": geometry, "air": False, "offline": False}


def _air_route(a: dict, b: dict):
    """Offline-Rueckfall: Luftlinie + gerade Linie (keine erfundene Fahrzeit)."""
    try:
        meters = _distance_km(float(a["lat"]), float(a["lon"]),
                              float(b["lat"]), float(b["lon"])) * 1000.0
        start = [float(a["lat"]), float(a["lon"])]
        dest = [float(b["lat"]), float(b["lon"])]
    except (KeyError, TypeError, ValueError):
        return None
    return {"meters": meters, "seconds": 0.0,
            "geometry": [start, dest], "air": True, "offline": True}


def _route(a: dict, b: dict, modus: str = "auto"):
    """Strecke a -> b. Rueckgabe: (Routen-Dict, Fehlertext).

    Holt die volle Geometrie (fuer die Offline-Karte) und cached sie auf
    Platte. Ohne Netz: erst Cache (auch aelter), sonst Luftlinie als klar
    gekennzeichneter Offline-Rueckfall.
    """
    mode, _label = _normalize_mode(modus)
    key = ("route", mode, round(a["lat"], 6), round(a["lon"], 6),
           round(b["lat"], 6), round(b["lon"], 6))
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        parsed = _route_result(hit[1])
        if parsed is not None:
            return parsed, ""
    om = _om()
    disk_key = (om.cache_key("route", mode, round(a["lat"], 6),
                              round(a["lon"], 6), round(b["lat"], 6),
                              round(b["lon"], 6)) if om else "")
    if om:
        cached, ts, _stale = om.cache_get(disk_key, max_age=_CACHE_TTL,
                                          allow_stale=False)
        if cached is not None:
            parsed = _route_result(cached)
            if parsed is not None:
                _CACHE[key] = (ts or time.time(), cached)
                return parsed, ""
    base = _ROUTERS[mode][0]
    url = ("%s/%.6f,%.6f;%.6f,%.6f" % (base, a["lon"], a["lat"], b["lon"], b["lat"]))
    data = None
    net_error = ""
    try:
        data = _http_json(url, {"overview": "full", "geometries": "geojson",
                                "alternatives": "false"})
    except Exception as exc:  # noqa: BLE001 - Offline-Rueckfall unten
        net_error = str(exc)
    if data is None:
        # Netz weg: erst aelteren Cache, sonst Luftlinie (ehrlich markiert).
        if om:
            cached, ts, _stale = om.cache_get(disk_key, max_age=_CACHE_TTL,
                                              allow_stale=True)
            if cached is not None:
                parsed = _route_result(cached)
                if parsed is not None:
                    parsed["offline"] = True
                    _CACHE[key] = (ts or time.time(), cached)
                    return parsed, ""
        fallback = _air_route(a, b)
        if fallback is not None:
            return fallback, ""
        return None, "Routendienst nicht erreichbar: %s" % (net_error or "offline")
    _CACHE[key] = (time.time(), data)
    _disk_put(disk_key, data)
    parsed = _route_result(data)
    if parsed is not None:
        return parsed, ""
    routes = (data or {}).get("routes") or []
    if not routes:
        return None, "Keine Route gefunden (%s)." % ((data or {}).get("code") or "unbekannt")
    return None, "Routendienst lieferte unlesbare Daten."


# ---------------------------------------------------------------------------
# Aktionen
# ---------------------------------------------------------------------------
def _offline_poi_search(was: str, center: dict, radius_km: int) -> list:
    """Orte/POIs aus dem Platten-Cache im Umkreis suchen (ohne Internet)."""
    om = _om()
    if om is None:
        return []
    tokens = [t for t in re.findall(r"[a-z0-9\u00e4\u00f6\u00fc\u00df]+",
                                     str(was or "").lower()) if len(t) >= 2]
    if not tokens:
        return []
    hits = []
    seen = set()
    for _key, data, _ts in om.cache_iter():
        if not isinstance(data, list):
            continue
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                lat = float(item["lat"])
                lon = float(item["lon"])
            except (KeyError, TypeError, ValueError):
                continue
            category = str(item.get("category") or item.get("class") or "").lower()
            if category in _POI_SKIP_CATEGORIES:
                continue
            name = str(item.get("name") or "").strip()
            display = str(item.get("display_name") or "").strip()
            hay = (name + " " + display).lower()
            if not name and not display:
                continue
            if not all(token in hay for token in tokens):
                continue
            air = _distance_km(center["lat"], center["lon"], lat, lon)
            if air > radius_km + 0.5:
                continue
            dedupe = (round(lat, 5), round(lon, 5), name.lower())
            if dedupe in seen:
                continue
            seen.add(dedupe)
            hits.append({
                "lat": lat, "lon": lon, "air": air,
                "name": name or display.split(",")[0],
                "display_name": display,
                "address": item.get("address") if isinstance(item.get("address"), dict) else {},
                "offline": True,
            })
    hits.sort(key=lambda x: x["air"])
    return hits


def _poi_search(was: str, center: dict, radius_km: int) -> list:
    dlat = radius_km / 111.0
    dlon = radius_km / (111.0 * max(0.2, math.cos(math.radians(center["lat"]))))
    viewbox = "%.5f,%.5f,%.5f,%.5f" % (
        center["lon"] - dlon, center["lat"] + dlat,
        center["lon"] + dlon, center["lat"] - dlat,
    )
    params = {
        "q": was, "format": "jsonv2", "limit": 25, "viewbox": viewbox,
        "bounded": 1, "addressdetails": 1, "accept-language": "de",
    }
    data = None
    try:
        data = _nominatim("/search", params)
    except Exception:  # noqa: BLE001 - offline: gespeicherte Orte durchsuchen
        data = _offline_poi_search(was, center, radius_km)
    if not isinstance(data, list):
        raise RuntimeError("unerwartete Antwort")
    hits = []
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            lat = float(item["lat"])
            lon = float(item["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        category = str(item.get("category") or item.get("class") or "").lower()
        if category in _POI_SKIP_CATEGORIES:
            continue
        air = _distance_km(center["lat"], center["lon"], lat, lon)
        if air > radius_km + 0.5:
            continue
        hits.append({
            "lat": lat, "lon": lon, "air": air,
            "name": str(item.get("name") or ""),
            "display_name": str(item.get("display_name") or ""),
            "address": item.get("address") if isinstance(item.get("address"), dict) else {},
            "offline": bool(item.get("offline")),
        })
    if not hits:
        hits = _offline_poi_search(was, center, radius_km)
    hits.sort(key=lambda x: x["air"])
    return hits


def _nearby(was: str, wo: str, radius_km: int, anzahl: int, modus: str):
    was = str(was or "").strip()
    if not was:
        return False, "Was soll ich in der Naehe suchen? (z.B. Edeka, Apotheke, Baecker)"
    center, place_label, err, _kind = _resolve_place(wo, allow_home_fallback=True)
    if not center:
        return False, err
    radius = max(1, min(50, int(radius_km or 15)))
    try:
        pois = _poi_search(was, center, radius)
        if not pois and radius < 50:
            radius = min(50, radius * 2)
            pois = _poi_search(was, center, radius)
    except Exception as exc:  # noqa: BLE001
        return False, "Ortssuche nicht verfuegbar: %s" % exc
    if not pois:
        return False, ("Kein Treffer fuer '%s' im Umkreis von %s km um '%s'. "
                       "Nenn bitte einen groesseren Radius oder einen Ort in der Naehe."
                       % (was, radius, place_label))
    limit = max(1, min(5, int(anzahl or 3)))
    mode, mode_label = _normalize_mode(modus)
    candidates = pois[:max(limit + 2, 5)]
    for item in candidates:
        rt, rerr = _route(center, item, mode)
        item["route"] = rt
        item["route_error"] = rerr
    candidates.sort(key=lambda x: ((x.get("route") or {}).get("meters", 1e12), x["air"]))
    lines = []
    markers = [{"lat": center["lat"], "lon": center["lon"],
                "label": place_label or "Start", "kind": "start"}]
    first_link = ""
    any_offline = bool(center.get("offline")) or any(
        (item.get("route") or {}).get("offline") or item.get("offline")
        for item in candidates)
    for index, item in enumerate(candidates[:limit], 1):
        rt = item.get("route")
        if rt:
            if rt.get("air"):
                desc = "Luftlinie %s (offline, keine Fahrzeit)" % _fmt_km(
                    rt["meters"] / 1000.0)
            else:
                desc = "%s: %s, %s (ohne Stau)%s" % (
                    mode_label, _fmt_km(rt["meters"] / 1000.0),
                    _fmt_min(rt["seconds"]),
                    " [aus Speicher]" if rt.get("offline") else "")
        else:
            desc = "Luftlinie %s (Route nicht verfuegbar: %s)" % (
                _fmt_km(item["air"]), item.get("route_error") or "?")
        link = ("https://www.google.com/maps/search/?api=1&query=%.6f,%.6f"
                % (item["lat"], item["lon"]))
        if not first_link:
            first_link = link
        lines.append("%d. %s | %s | Google Maps: %s"
                     % (index, _poi_label(item, was), desc, link))
        markers.append({"lat": item["lat"], "lon": item["lon"],
                        "label": _poi_label(item, was), "kind": "poi"})
    summary = "Naechste Treffer fuer '%s' ab '%s' (%s)" % (
        was, place_label, mode_label)
    map_hint = ""
    om = _om()
    if om is not None:
        try:
            map_id = om.save_map({
                "kind": "pois",
                "title": "Naechste Treffer: %s" % was,
                "summary": summary,
                "offline": any_offline,
                "origin": {"lat": center["lat"], "lon": center["lon"],
                           "label": place_label or "Start"},
                "points": [],
                "markers": markers,
                "google_url": first_link,
                "mode": mode_label,
            })
            map_hint = "\nOffline-Karte: /map/%s" % map_id
        except Exception:  # noqa: BLE001 - Karte ist Zusatz
            map_hint = ""
    return True, ("Naechste Treffer fuer '%s' ab '%s' (%s):\n%s%s"
                  % (was, place_label, mode_label, "\n".join(lines), map_hint))


def _route_action(von: str, nach: str, modus: str):
    von_raw = str(von or "").strip()
    nach_raw = str(nach or "").strip()
    if not nach_raw:
        return False, "Fuer eine Route brauche ich Start ('von') und Ziel ('nach')."
    a, von_label, err, _vkind = _resolve_place(von_raw, allow_home_fallback=True)
    if not a:
        return False, "Start: " + err
    b, nach_label, err, _nkind = _resolve_place(nach_raw, allow_home_fallback=False)
    if not b:
        return False, "Ziel: " + err
    mode, label = _normalize_mode(modus)
    rt, err = _route(a, b, mode)
    if not rt:
        return False, err
    origin = ("%.6f,%.6f" % (a["lat"], a["lon"])) if a.get("source") == "handy" else von_label
    dest = ("%.6f,%.6f" % (b["lat"], b["lon"])) if b.get("source") == "handy" else nach_label
    link = _google_maps_dir_url(origin, dest, mode)
    air = bool(rt.get("air"))
    offline = bool(air or rt.get("offline") or a.get("offline") or b.get("offline"))
    if air:
        summary = "Luftlinie %s (offline, keine Fahrzeit)" % _fmt_km(
            rt["meters"] / 1000.0)
    else:
        summary = "%s: %s, %s (ohne Stau)%s" % (
            label, _fmt_km(rt["meters"] / 1000.0), _fmt_min(rt["seconds"]),
            " [aus Speicher]" if rt.get("offline") else "")
    points = rt.get("geometry") or []
    if len(points) < 2:
        points = [[a["lat"], a["lon"]], [b["lat"], b["lon"]]]
    map_hint = ""
    om = _om()
    if om is not None:
        try:
            map_id = om.save_map({
                "kind": "route",
                "title": "Route: %s -> %s" % (von_label, nach_label),
                "summary": summary,
                "offline": offline,
                "air": air,
                "origin": {"lat": a["lat"], "lon": a["lon"],
                           "label": von_label},
                "destination": {"lat": b["lat"], "lon": b["lon"],
                                "label": nach_label},
                "points": points,
                "markers": [
                    {"lat": a["lat"], "lon": a["lon"],
                     "label": von_label, "kind": "start"},
                    {"lat": b["lat"], "lon": b["lon"],
                     "label": nach_label, "kind": "dest"},
                ],
                "google_url": link,
                "mode": label,
                "distance_m": rt.get("meters"),
                "duration_s": None if air else rt.get("seconds"),
            })
            map_hint = " Offline-Karte: /map/%s." % map_id
        except Exception:  # noqa: BLE001 - Karte ist Zusatz
            map_hint = ""
    return True, ("%s von '%s' nach '%s': %s.%s Route im Browser (Google Maps): %s"
                  % (label, von_label, nach_label, summary, map_hint, link))


def _standort_action():
    """Aktuellen Handy-Standort holen und lesbar zurueckgeben."""
    center, err = _phone_place()
    if not center:
        return False, err
    age = int(center.get("age_s") or 0)
    when = "aktuell" if center.get("fresh") else ("vor %d Min." % max(1, age // 60))
    acc = center.get("accuracy")
    acc_txt = (", Genauigkeit ca. %d m" % int(round(acc))
               if isinstance(acc, (int, float)) and acc > 0 else "")
    link = ("https://www.google.com/maps/search/?api=1&query=%.6f,%.6f"
            % (center["lat"], center["lon"]))
    map_hint = ""
    om = _om()
    if om is not None:
        try:
            map_id = om.save_map({
                "kind": "location",
                "title": "Standort: %s" % center["name"],
                "summary": "Handy-Standort (%.6f, %.6f%s; %s)"
                           % (center["lat"], center["lon"], acc_txt, when),
                "offline": False,
                "markers": [{"lat": center["lat"], "lon": center["lon"],
                             "label": center["name"], "kind": "dest"}],
                "google_url": link,
            })
            map_hint = " Offline-Karte: /map/%s." % map_id
        except Exception:  # noqa: BLE001 - Karte ist Zusatz
            map_hint = ""
    return True, ("Handy-Standort: %s (%.6f, %.6f%s; %s). Google Maps: %s%s"
                  % (center["name"], center["lat"], center["lon"], acc_txt,
                     when, link, map_hint))


def _geocode_action(place: str, wohnort: bool = False):
    raw = str(place or "").strip()
    if not raw:
        return False, "Keine Adresse angegeben. Bitte Strasse, Hausnummer und Ort nennen."
    if wohnort:
        return _save_home(raw)
    key = raw.lower()
    label = raw
    if key in _LIVE_WORDS or key in _HOME_WORDS:
        # Handy-Standort und Wohnort wie bisher ueber _resolve_place nutzen.
        center, label, err, kind = _resolve_place(raw, allow_home_fallback=True)
        if not center:
            return False, err
        if kind == "handy":
            link = ("https://www.google.com/maps/search/?api=1&query=%.6f,%.6f"
                    % (center["lat"], center["lon"]))
            map_hint = ""
            om = _om()
            if om is not None:
                try:
                    map_id = om.save_map({
                        "kind": "location",
                        "title": "Standort: %s" % center["name"],
                        "summary": "Handy-Standort (%.6f, %.6f)"
                                   % (center["lat"], center["lon"]),
                        "offline": False,
                        "markers": [{"lat": center["lat"], "lon": center["lon"],
                                     "label": center["name"], "kind": "dest"}],
                        "google_url": link,
                    })
                    map_hint = " Offline-Karte: /map/%s." % map_id
                except Exception:  # noqa: BLE001 - Karte ist Zusatz
                    map_hint = ""
            return True, ("Handy-Standort: %s -> %.6f, %.6f | Google Maps: %s%s"
                          % (_place_label(center), center["lat"], center["lon"],
                             link, map_hint))
        center = dict(center)
        center["name"] = str(center.get("name") or label or raw)
    else:
        center, err = _geocode(raw)
        if not center:
            return False, err
    link = ("https://www.google.com/maps/search/?api=1&query=%.6f,%.6f"
            % (center["lat"], center["lon"]))
    map_hint = ""
    om = _om()
    if om is not None:
        try:
            map_id = om.save_map({
                "kind": "geocode",
                "title": center["name"],
                "summary": "%.6f, %.6f" % (center["lat"], center["lon"]),
                "offline": bool(center.get("offline")),
                "markers": [{"lat": center["lat"], "lon": center["lon"],
                             "label": center["name"], "kind": "dest"}],
                "google_url": link,
            })
            map_hint = " Offline-Karte: /map/%s." % map_id
        except Exception:  # noqa: BLE001 - Karte ist Zusatz
            map_hint = ""
    return True, ("%s -> %.6f, %.6f | Google Maps: %s%s"
                  % (center["name"], center["lat"], center["lon"], link, map_hint))


def _open_place_label(raw: str, allow_home_fallback: bool = True):
    """Ort fuer den Google-Maps-Link: Handy/Wohnort aufloesen, Adressen roh lassen.

    Rueckgabe: (Label, Fehler). Label ist None, wenn 'mir'/'hier'/'zuhause'
    gemeint ist, aber weder Handy-Standort noch Wohnort verfuegbar sind.
    """
    text = str(raw or "").strip()
    low = text.lower()
    if not text or (low not in _LIVE_WORDS and low not in _HOME_WORDS):
        return text, ""
    center, label, err, _kind = _resolve_place(
        text, allow_home_fallback=allow_home_fallback)
    if not center:
        return None, (err or "Ort '%s' nicht gefunden." % text)
    if center.get("source") == "handy":
        return "%.6f,%.6f" % (center["lat"], center["lon"]), ""
    return (str(label or text).strip() or text), ""


def _open_action(von: str, nach: str, modus: str, wo: str = "",
                 was: str = "") -> tuple:
    """Google-Maps-Routenlink bauen und im Browser oeffnen."""
    von_raw = str(von or "").strip() or "mir"
    dest_raw = str(nach or wo or was or "").strip()
    if not dest_raw:
        return False, ("Fuer action='open' brauche ich ein Ziel ('nach'). "
                       "Beispiel: maps(action='open', von='mir', nach='Edeka').")
    origin, oerr = _open_place_label(von_raw, allow_home_fallback=True)
    if not origin:
        return False, "Start '%s' nicht verfuegbar: %s" % (von_raw, oerr)
    dest, derr = _open_place_label(dest_raw, allow_home_fallback=False)
    if not dest:
        return False, "Ziel '%s' nicht verfuegbar: %s" % (dest_raw, derr)
    url = _google_maps_dir_url(origin, dest, modus)
    try:
        from jarvis.tools import app_control
        ok, msg = app_control.open_url(url)
    except Exception as exc:  # noqa: BLE001 - Fehler ehrlich melden
        return False, ("Google-Maps-Link konnte nicht im Browser geoeffnet "
                       "werden: %s (Link: %s)" % (exc, url))
    if ok:
        return True, "Google Maps im Browser geoeffnet: %s" % url
    return False, ("Google-Maps-Link konnte nicht geoeffnet werden: %s "
                   "(Link: %s)" % (msg, url))


def run(action: str = "", was: str = "", wo: str = "", von: str = "",
        nach: str = "", modus: str = "auto", radius_km: int = 15,
        anzahl: int = 3, wohnort=False, **extra):
    what = str(action or "").strip().lower()
    was = str(was or extra.get("query") or extra.get("suche")
              or extra.get("search") or extra.get("suchbegriff")
              or extra.get("ort") or "").strip()
    wo = str(wo or extra.get("adresse") or extra.get("address")
             or extra.get("standort") or extra.get("location")
             or extra.get("place") or "").strip()
    von = str(von or extra.get("start") or extra.get("herkunft")
              or extra.get("origin") or extra.get("startadresse") or "").strip()
    nach = str(nach or extra.get("ziel") or extra.get("destination")
               or extra.get("zieladresse") or "").strip()
    modus = str(modus or extra.get("verkehrsmittel") or extra.get("mode")
                or extra.get("travelmode") or "auto")
    if isinstance(wohnort, str):
        wohnort = wohnort.strip().lower() in (
            "1", "true", "ja", "an", "ein", "on", "yes")
    else:
        wohnort = bool(wohnort)
    # Kompatible Aktionsnamen der alten karten-Logik auf die vier neuen Aktionen.
    what = {
        "naehe": "nearby", "nähe": "nearby", "poi": "nearby",
        "suche": "nearby", "finden": "nearby",
        "entfernung": "route", "strecke": "route", "navigation": "route",
        "weg": "route", "distanz": "route",
        "adresse": "geocode", "koordinaten": "geocode",
    }.get(what, what)
    if not what:
        if nach or von:
            what = "route"
        elif was:
            what = "nearby"
        else:
            what = "geocode"
    try:
        radius_km = int(radius_km or 15)
    except (TypeError, ValueError):
        radius_km = 15
    try:
        anzahl = int(anzahl or 3)
    except (TypeError, ValueError):
        anzahl = 3
    # Alte karten-Aktionen bleiben direkt aufrufbar (Kompatibilitaet).
    if what in ("standort", "wo bin ich", "wo_ich_bin", "wo befinde ich mich",
                "position", "mein standort", "mein handy", "handy-standort",
                "handy standort", "von hier"):
        return _standort_action()
    if what in ("wohnort", "heimat", "wohne", "adresse_speichern"):
        return _save_home(wo or von or was)
    if what == "nearby":
        return _nearby(was, wo or von, radius_km, anzahl, modus)
    if what == "route":
        return _route_action(von or wo, nach, modus)
    if what == "open":
        return _open_action(von, nach, modus, wo, was)
    if what == "geocode":
        return _geocode_action(wo or von or was or extra.get("query") or "",
                               wohnort=wohnort)
    return False, ("Unbekannte Aktion '%s'. Erlaubt: geocode (Adresse aufloesen), "
                   "route (Entfernung A->B), nearby (naechster Ort), "
                   "open (Google-Maps-Link im Browser oeffnen)." % what)
