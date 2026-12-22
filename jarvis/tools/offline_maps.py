"""Offline-Karten: persistenter Cache und lokale Karten-/Routenansicht.

Der Karten-Skill (``skills/maps.py``) fragt Nominatim/OSRM ueber das Netz.
Damit Jarvis auch am Handy ohne Internet (oder bei gesperrten Diensten)
brauchbare Antworten und eine sichtbare Route liefern kann:

* ``cache_get`` / ``cache_put`` speichern Geocoding-, POI- und Routendaten
  (inkl. Routen-Geometrie) in ``JarvisData/data/karten_cache.json``.
* ``save_map`` / ``get_map`` / ``latest_map`` halten die letzten Karten-
  ergebnisse in ``JarvisData/data/karten_maps.json``.
* ``render_map_html`` erzeugt eine eigenstaendige HTML-Seite mit Inline-SVG
  (kein CDN, kein Internet, keine externe Kartenbibliothek). Sie wird von der
  Web-Bridge unter ``/map/<id>`` ausgeliefert und laeuft im Handy-WebView
  genauso wie im Browser.
"""
from __future__ import annotations

import html
import json
import math
import os
import secrets
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

_LOCK = threading.RLock()
_CACHE_FILE = "karten_cache.json"
_MAPS_FILE = "karten_maps.json"
_CACHE_MAX_ENTRIES = 800
_MAPS_MAX_ENTRIES = 25


# ---------------------------------------------------------------------------
# Datei-Helfer
# ---------------------------------------------------------------------------
def _data_path(name: str) -> str:
    # Import erst hier: settings liest JARVIS_ROOT beim Import. Tests setzen
    # die Umgebungsvariable vor dem Import; so bleibt der Pfad korrekt.
    from jarvis.config.settings import data_dir

    return os.path.join(data_dir(), name)


def _load(name: str, default: Dict[str, Any]) -> Dict[str, Any]:
    try:
        with open(_data_path(name), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return default


def _save(name: str, data: Dict[str, Any]) -> bool:
    path = _data_path(name)
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return False


# ---------------------------------------------------------------------------
# Persistenter Cache
# ---------------------------------------------------------------------------
def cache_key(*parts: Any) -> str:
    """Stabiler Schluessel fuer den Platten-Cache."""
    try:
        return json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        return repr(parts)


def cache_get(key: str, max_age: Optional[float] = None,
              allow_stale: bool = True) -> Tuple[Any, float, bool]:
    """Liefert (data, ts, stale).

    ``allow_stale=False`` verwirft Eintraege aelter als ``max_age``.
    ``allow_stale=True`` liefert sie als Rueckfall und setzt ``stale=True``.
    """
    with _LOCK:
        store = _load(_CACHE_FILE, {"version": 1, "entries": {}})
        entries = store.get("entries")
        entry = entries.get(key) if isinstance(entries, dict) else None
    if not isinstance(entry, dict):
        return None, 0.0, True
    ts = float(entry.get("ts") or 0.0)
    age = max(0.0, time.time() - ts)
    stale = bool(max_age is not None and age > float(max_age))
    if stale and not allow_stale:
        return None, ts, True
    return entry.get("data"), ts, stale


def cache_put(key: str, data: Any) -> None:
    with _LOCK:
        store = _load(_CACHE_FILE, {"version": 1, "entries": {}})
        entries = store.get("entries")
        if not isinstance(entries, dict):
            entries = {}
        entries[key] = {"ts": time.time(), "data": data}
        if len(entries) > _CACHE_MAX_ENTRIES:
            ordered = sorted(
                entries.items(),
                key=lambda kv: float((kv[1] or {}).get("ts") or 0.0),
            )
            for old_key, _ in ordered[: len(entries) - _CACHE_MAX_ENTRIES]:
                entries.pop(old_key, None)
        _save(_CACHE_FILE, {"version": 1, "entries": entries})


def cache_iter(prefix: Optional[str] = None
               ) -> List[Tuple[str, Any, float]]:
    """Alle Eintraege als (key, data, ts) - fuer die Offline-Suche."""
    with _LOCK:
        store = _load(_CACHE_FILE, {"version": 1, "entries": {}})
        entries = store.get("entries")
        items = list(entries.items()) if isinstance(entries, dict) else []
    out: List[Tuple[str, Any, float]] = []
    for key, entry in items:
        if prefix and not str(key).startswith(prefix):
            continue
        if not isinstance(entry, dict):
            continue
        out.append((str(key), entry.get("data"),
                    float(entry.get("ts") or 0.0)))
    return out


# ---------------------------------------------------------------------------
# Karten-Speicher (letzte Routen/Orte)
# ---------------------------------------------------------------------------
def save_map(record: Dict[str, Any]) -> str:
    """Speichert ein Karten-Ergebnis und liefert die kurze Karten-ID."""
    rec = dict(record or {})
    now = time.time()
    rec.setdefault("created", now)
    map_id = str(rec.get("id") or "").strip()
    if not map_id:
        map_id = "m%s%s" % (time.strftime("%y%m%d%H%M%S", time.localtime(now)),
                            secrets.token_hex(2))
        rec["id"] = map_id
    with _LOCK:
        store = _load(_MAPS_FILE, {"version": 1, "maps": {}})
        maps = store.get("maps")
        if not isinstance(maps, dict):
            maps = {}
        maps[map_id] = rec
        if len(maps) > _MAPS_MAX_ENTRIES:
            ordered = sorted(
                maps.items(),
                key=lambda kv: float((kv[1] or {}).get("created") or 0.0),
            )
            for old_id, _ in ordered[: len(maps) - _MAPS_MAX_ENTRIES]:
                maps.pop(old_id, None)
        _save(_MAPS_FILE, {"version": 1, "maps": maps})
    return map_id


def get_map(map_id: str) -> Optional[Dict[str, Any]]:
    key = str(map_id or "").strip()
    if not key:
        return None
    with _LOCK:
        store = _load(_MAPS_FILE, {"version": 1, "maps": {}})
        maps = store.get("maps")
        rec = maps.get(key) if isinstance(maps, dict) else None
    return rec if isinstance(rec, dict) else None


def latest_map(max_age: Optional[float] = None) -> Optional[Dict[str, Any]]:
    with _LOCK:
        store = _load(_MAPS_FILE, {"version": 1, "maps": {}})
        maps = store.get("maps")
        items = list(maps.values()) if isinstance(maps, dict) else []
    entries = [m for m in items if isinstance(m, dict)]
    if not entries:
        return None
    entries.sort(key=lambda m: float(m.get("created") or 0.0), reverse=True)
    rec = entries[0]
    if max_age is not None:
        age = time.time() - float(rec.get("created") or 0.0)
        if age > float(max_age):
            return None
    return rec


# ---------------------------------------------------------------------------
# SVG-/HTML-Renderer (komplett offline, ohne externe Bibliotheken)
# ---------------------------------------------------------------------------
def _marker_points(record: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Sammelt alle Punkte fuer die Kartenansicht (Marker + Linienpunkte)."""
    out: List[Dict[str, Any]] = []
    seen_coords = set()

    def add(lat: Any, lon: Any, label: str, kind: str) -> None:
        try:
            la = float(lat)
            lo = float(lon)
        except (TypeError, ValueError):
            return
        if not (-90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0):
            return
        out.append({"lat": la, "lon": lo, "label": str(label or ""),
                    "kind": kind})

    markers = record.get("markers")
    if isinstance(markers, list) and markers:
        for marker in markers:
            if not isinstance(marker, dict):
                continue
            kind = str(marker.get("kind") or "poi")
            add(marker.get("lat"), marker.get("lon"),
                marker.get("label") or "", kind)
    else:
        origin = record.get("origin")
        dest = record.get("destination")
        if isinstance(origin, dict):
            add(origin.get("lat"), origin.get("lon"),
                origin.get("label") or "Start", "start")
        if isinstance(dest, dict):
            add(dest.get("lat"), dest.get("lon"),
                dest.get("label") or "Ziel", "dest")
    # Doppelte Marker vermeiden (z.B. Start/Ziel zusaetzlich in markers).
    uniq: List[Dict[str, Any]] = []
    for item in out:
        key = (round(item["lat"], 6), round(item["lon"], 6), item["kind"],
               item["label"][:80])
        if key in seen_coords:
            continue
        seen_coords.add(key)
        uniq.append(item)
    return uniq


def _route_points(record: Dict[str, Any]) -> List[Tuple[float, float]]:
    pts: List[Tuple[float, float]] = []
    raw = record.get("points")
    if isinstance(raw, list):
        for pair in raw:
            if isinstance(pair, (list, tuple)) and len(pair) >= 2:
                try:
                    la = float(pair[0])
                    lo = float(pair[1])
                except (TypeError, ValueError):
                    continue
                if -90.0 <= la <= 90.0 and -180.0 <= lo <= 180.0:
                    pts.append((la, lo))
    if len(pts) < 2:
        origin = record.get("origin")
        dest = record.get("destination")
        if isinstance(origin, dict) and isinstance(dest, dict):
            try:
                pts = [(float(origin["lat"]), float(origin["lon"])),
                       (float(dest["lat"]), float(dest["lon"]))]
            except (KeyError, TypeError, ValueError):
                pts = []
    return pts


def _build_svg(record: Dict[str, Any]) -> str:
    markers = _marker_points(record)
    route = _route_points(record)
    coords: List[Tuple[float, float]] = [(m["lat"], m["lon"]) for m in markers]
    coords.extend(route)
    if not coords:
        return ('<svg class="map-svg" viewBox="0 0 800 460" role="img" '
                'aria-label="Keine Kartendaten"><text x="400" y="230" '
                'text-anchor="middle" fill="#9aa0a8" font-size="16">'
                'Keine Kartendaten verfuegbar.</text></svg>')
    lats = [c[0] for c in coords]
    lons = [c[1] for c in coords]
    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)
    lat_span = max(0.002, max_lat - min_lat)
    lon_span = max(0.002, max_lon - min_lon)
    mid_lat = (min_lat + max_lat) / 2.0
    mid_lon = (min_lon + max_lon) / 2.0
    cos_lat = max(0.15, math.cos(math.radians(mid_lat)))
    # Gleicher Massstab in x und y (cos(lat)-Korrektur), zentriert.
    x_span = lon_span * cos_lat
    span = max(x_span, lat_span)
    width, height = 800.0, 460.0
    pad = 58.0
    scale = min((width - 2 * pad) / max(span, 1e-6),
                (height - 2 * pad) / max(span, 1e-6))

    def proj(lat: float, lon: float) -> Tuple[float, float]:
        x = width / 2.0 + (lon - mid_lon) * cos_lat * scale
        y = height / 2.0 - (lat - mid_lat) * scale
        return round(x, 1), round(y, 1)

    grid = []
    step = 80
    for gx in range(step, int(width), step):
        grid.append('<line x1="%d" y1="0" x2="%d" y2="%d"/>' % (gx, gx, int(height)))
    for gy in range(step, int(height), step):
        grid.append('<line x1="0" y1="%d" x2="%d" y2="%d"/>' % (gy, int(width), gy))

    parts = [
        '<svg class="map-svg" viewBox="0 0 800 460" role="img" '
        'aria-label="Karte mit Route">',
        '<rect width="800" height="460" fill="#0b0d10"/>',
        '<g class="map-grid" stroke="#181c22" stroke-width="1">%s</g>'
        % "".join(grid),
    ]
    if len(route) >= 2:
        path = " ".join("%.1f,%.1f" % proj(lat, lon) for lat, lon in route)
        # Linienschein + klare Linie.
        parts.append('<polyline points="%s" fill="none" stroke="rgba(227,165,92,.22)" '
                     'stroke-width="12" stroke-linecap="round" stroke-linejoin="round"/>' % path)
        parts.append('<polyline points="%s" fill="none" stroke="#e3a55c" '
                     'stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round"/>' % path)

    def label_text(x: float, y: float, text: str, fill: str) -> str:
        short = html.escape((text or "").strip()[:42])
        if not short:
            return ""
        # Beschriftung leicht unter den Punkt setzen, mit dunklem Schatten.
        return ('<text x="%.1f" y="%.1f" text-anchor="middle" fill="%s" '
                'font-size="12" font-family="Inter, Segoe UI, sans-serif" '
                'paint-order="stroke" stroke="#08090b" stroke-width="4">%s</text>'
                % (x, y, fill, short))

    for idx, marker in enumerate(markers, 1):
        x, y = proj(marker["lat"], marker["lon"])
        kind = marker["kind"]
        if kind == "start":
            fill, stroke, radius = "#7eb2c7", "#eaf6fb", 9
            text = "A"
            label_color = "#9fc9da"
        elif kind == "dest":
            fill, stroke, radius = "#e3a55c", "#fff3df", 9
            text = "B"
            label_color = "#f0c48d"
        else:
            fill, stroke, radius = "#e3a55c", "#fff3df", 7
            text = str(idx)
            label_color = "#c8cbd0"
        parts.append('<circle cx="%.1f" cy="%.1f" r="%d" fill="%s" stroke="%s" '
                     'stroke-width="2"/>' % (x, y, radius, fill, stroke))
        parts.append('<text x="%.1f" y="%.1f" text-anchor="middle" '
                     'dominant-baseline="central" fill="#12100c" font-size="%d" '
                     'font-weight="700" font-family="Inter, Segoe UI, sans-serif">%s</text>'
                     % (x, y, 11 if kind != "poi" else 9, html.escape(text)))
        parts.append(label_text(x, y + radius + 16,
                                marker.get("label") or "", label_color))

    # Nordpfeil + Offline-Hinweis.
    parts.append('<g transform="translate(760,34)" fill="#9aa0a8" '
                 'font-family="Inter, Segoe UI, sans-serif" font-size="11" '
                 'text-anchor="middle"><path d="M0 -14 L6 6 L0 2 L-6 6 Z" '
                 'fill="#7eb2c7"/><text x="0" y="20">N</text></g>')
    parts.append('</svg>')
    return "".join(parts)


def render_map_html(record: Dict[str, Any]) -> str:
    """Eigenstaendige Offline-HTML fuer ein Karten-/Routenergebnis."""
    rec = record if isinstance(record, dict) else {}
    title = str(rec.get("title") or "Karte")
    summary = str(rec.get("summary") or "")
    offline = bool(rec.get("offline") or rec.get("air"))
    google_url = str(rec.get("google_url") or "").strip()
    if not google_url.lower().startswith(("http://", "https://")):
        google_url = ""

    meta_rows: List[str] = []
    mode = str(rec.get("mode") or "").strip()
    if mode:
        meta_rows.append('<div class="row"><span>Verkehrsmittel</span>'
                         '<strong>%s</strong></div>' % html.escape(mode))
    dist_m = rec.get("distance_m")
    if isinstance(dist_m, (int, float)) and dist_m > 0:
        meta_rows.append('<div class="row"><span>Strecke</span>'
                         '<strong>%s</strong></div>'
                         % html.escape(_fmt_km(float(dist_m))))
    dur_s = rec.get("duration_s")
    if isinstance(dur_s, (int, float)) and dur_s > 0 and not rec.get("air"):
        meta_rows.append('<div class="row"><span>Dauer</span>'
                         '<strong>%s</strong></div>'
                         % html.escape(_fmt_duration(float(dur_s))))

    marker_items = []
    for marker in _marker_points(rec):
        marker_items.append(
            '<li><span class="dot"></span><span>%s</span></li>'
            % html.escape(marker.get("label") or "Punkt"))
    marker_html = ("<ul class=\"places\">%s</ul>" % "".join(marker_items)
                   if marker_items else "")

    notes = []
    if rec.get("air"):
        notes.append("Offline-Ansicht: Es konnte keine Route berechnet werden. "
                     "Die Linie zeigt die Luftlinie zwischen Start und Ziel.")
    elif rec.get("offline"):
        notes.append("Offline-Ansicht: Die Daten stammen aus dem gespeicherten "
                     "Karten-Cache auf diesem PC. Es wurde kein Internet benoetigt.")
    else:
        notes.append("Offline-Ansicht: Diese Seite funktioniert ohne Internet "
                     "(keine externen Kartenkacheln).")
    note_html = "".join("<p class=\"note\">%s</p>" % html.escape(n) for n in notes)

    google_btn = ""
    if google_url:
        google_btn = ('<a class="btn primary" href="%s" target="_blank" '
                      'rel="noopener noreferrer">In Google Maps oeffnen</a>'
                      % html.escape(google_url, quote=True))

    badge = ('<span class="badge offline">Offline</span>' if offline
             else '<span class="badge">Lokal</span>')

    svg = _build_svg(rec)
    return """<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0b0c0e">
<title>%(title)s - Jarvis Karte</title>
<style>
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { min-height: 100%%; }
body {
  font-family: "Inter", "Segoe UI", -apple-system, Roboto, sans-serif;
  background: #08090b; color: #e9eaec; line-height: 1.5;
  padding: calc(14px + env(safe-area-inset-top)) 12px
           calc(18px + env(safe-area-inset-bottom));
}
.page { max-width: 860px; margin: 0 auto; display: flex; flex-direction: column; gap: 12px; }
.top { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.top h1 { font-size: 17px; font-weight: 600; flex: 1 1 220px; word-break: break-word; }
.badge {
  font-size: 10px; font-weight: 700; letter-spacing: 1px; text-transform: uppercase;
  padding: 4px 9px; border-radius: 999px; background: rgba(126,178,199,.16);
  color: #9fc9da; border: 1px solid rgba(126,178,199,.35);
}
.badge.offline { background: rgba(227,165,92,.16); color: #f0c48d;
  border-color: rgba(227,165,92,.4); }
.card {
  background: #111316; border: 1px solid rgba(255,255,255,.09);
  border-radius: 16px; overflow: hidden;
}
.map-svg { display: block; width: 100%%; height: auto; min-height: 220px; background: #0b0d10; }
.info { padding: 14px; display: flex; flex-direction: column; gap: 10px; }
.summary { font-size: 14.5px; color: #d6d9de; white-space: pre-wrap; word-break: break-word; }
.rows { display: flex; flex-direction: column; gap: 6px; }
.row { display: flex; justify-content: space-between; gap: 12px; font-size: 13px;
  border-bottom: 1px solid rgba(255,255,255,.06); padding-bottom: 6px; }
.row span { color: #9aa0a8; }
.row strong { font-weight: 600; text-align: right; }
.places { list-style: none; display: flex; flex-direction: column; gap: 6px; font-size: 13px;
  color: #c8cbd0; }
.places li { display: flex; align-items: baseline; gap: 8px; }
.dot { width: 7px; height: 7px; border-radius: 50%%; background: #e3a55c; flex: 0 0 auto; }
.note { font-size: 12px; color: #9aa0a8; }
.actions { display: flex; gap: 8px; flex-wrap: wrap; padding: 0 14px 14px; }
.btn {
  flex: 1 1 150px; display: inline-flex; align-items: center; justify-content: center;
  padding: 11px 14px; border-radius: 12px; font-size: 13.5px; font-weight: 600;
  text-decoration: none; border: 1px solid rgba(255,255,255,.14);
  background: #16181c; color: #e9eaec; text-align: center;
}
.btn.primary { background: #e3a55c; border-color: #e3a55c; color: #1a1206; }
.btn:active { transform: scale(.98); }
</style>
</head>
<body>
<div class="page">
  <div class="top">
    <h1>%(title)s</h1>
    %(badge)s
  </div>
  <div class="card">
    %(svg)s
    <div class="info">
      %(summary_block)s
      %(rows_block)s
      %(marker_block)s
      %(note_block)s
    </div>
    <div class="actions">
      %(google_btn)s
      <a class="btn" href="/">Zurueck zu Jarvis</a>
    </div>
  </div>
</div>
</body>
</html>
""" % {
        "title": html.escape(title),
        "badge": badge,
        "svg": svg,
        "summary_block": ('<p class="summary">%s</p>' % html.escape(summary)
                          if summary else ""),
        "rows_block": ('<div class="rows">%s</div>' % "".join(meta_rows)
                       if meta_rows else ""),
        "marker_block": marker_html,
        "note_block": note_html,
        "google_btn": google_btn,
    }


def _fmt_km(km: float) -> str:
    return ("%.1f km" % km).replace(".", ",")


def _fmt_duration(seconds: float) -> str:
    minutes = max(1, int(round(seconds / 60.0)))
    if minutes >= 60:
        hours, rest = divmod(minutes, 60)
        return ("%d Std. %d Min." % (hours, rest)) if rest else ("%d Std." % hours)
    return "ca. %d Min." % minutes
