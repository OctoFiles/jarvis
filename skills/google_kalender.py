"""Google Kalender: Termine eintragen und lesen (OAuth 2.0 Device Flow).

Der Ablauf ist so gebaut, dass der Nutzer sich EINMAL anmeldet und danach nie
wieder etwas eintippen muss:

1. Einmalig in der Google Cloud Console einen OAuth-Client vom Typ
   "TVs and Limited Input devices" anlegen und die Google-Calendar-API
   aktivieren. Das geht nicht automatisch - Google verlangt diese Registrierung
   fuer jeden Zugriff auf private Kalender.
2. Client-ID und Client-Secret in den Tresor (GOOGLE_CLIENT_ID,
   GOOGLE_CLIENT_SECRET). Fehlen sie, fordert das Werkzeug sie selbst per
   Eingabefeld an (jarvis.secrets_store.request).
3. action="login": zeigt einen Code und eine Adresse (google.com/device).
   Nach der Bestaetigung liegt ein Refresh-Token im Tresor - dauerhaft.
4. action="termin" / action="liste" arbeiten danach ohne Nachfrage.

Wichtig: Steht der OAuth-Client bei Google auf "Testing", laeuft das
Refresh-Token nach 7 Tagen ab. In der Console auf "In production" stellen,
dann bleibt es gueltig (erneutes login ist sonst noetig).
"""
import datetime as _dt
import glob
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from jarvis import secrets_store

TOOL = {
    "name": "google_kalender",
    "description": (
        "Echter Google Kalender: action='termin' traegt einen Termin ein "
        "(titel, start, dauer_minuten), action='liste' zeigt kommende Termine, "
        "action='login' meldet sich einmalig per Google-Code an, "
        "action='status' sagt, was noch fehlt."
    ),
    "parameters": {
        "action": {"type": "string", "description": "status | login | termin | liste"},
        "titel": {"type": "string", "description": "Titel des Termins (action=termin)"},
        "start": {"type": "string", "description": "Beginn, z.B. '2026-11-30 06:00', 'morgen 8 Uhr' oder ISO mit Offset"},
        "startzeit": {"type": "string", "description": "Beginn (Alias fuer start), auch '2026-11-30T17:00:00+01:00'"},
        "beginn": {"type": "string", "description": "Beginn (Alias fuer start)"},
        "von": {"type": "string", "description": "Beginn (Alias fuer start)"},
        "endzeit": {"type": "string", "description": "Ende (optional), z.B. '2026-11-30T18:00:00+01:00' oder '18 Uhr'"},
        "ende": {"type": "string", "description": "Ende (Alias fuer endzeit)"},
        "bis": {"type": "string", "description": "Ende (Alias fuer endzeit)"},
        "dauer": {"type": "integer", "description": "Dauer in Minuten (Alias fuer dauer_minuten)"},
        "zeit": {"type": "string", "description": "Beginn (Alias fuer start), z.B. '30.11.2026 12:00' oder 'morgen 8 Uhr'"},
        "datum": {"type": "string", "description": "Nur Datum, z.B. '30.11.2026' (wird mit uhrzeit kombiniert)"},
        "uhrzeit": {"type": "string", "description": "Nur Uhrzeit, z.B. '08:00' oder '8 Uhr'"},
        "dauer_minuten": {"type": "integer", "description": "Dauer in Minuten (Standard 60)"},
        "tage": {"type": "integer", "description": "action=liste: wie viele Tage voraus (Standard 7)"},
        "client_json": {
            "type": "string",
            "description": (
                "action=login: Pfad zur heruntergeladenen "
                "client_secret_*.json aus der Google Cloud Console. Client-ID "
                "und Secret werden daraus uebernommen - kein Abtippen."
            ),
        },
    },
    "required": [],
    "tier": 2,
}

# Beim Device-Flow (Typ "TVs and Limited Input devices") akzeptiert Google nur
# bestimmte Scopes: calendar.events wird mit "Invalid device flow scope"
# abgelehnt, der Vollzugriff "calendar" (lesen + schreiben) geht.
SCOPES = "https://www.googleapis.com/auth/calendar"
_DEVICE_URL = "https://oauth2.googleapis.com/device/code"
_TOKEN_URL = "https://oauth2.googleapis.com/token"
_API = "https://www.googleapis.com/calendar/v3"
_TIMEOUT = 20

_LOCK = threading.Lock()
_TOKEN_CACHE = {"access": "", "expires": 0.0}
_LOGIN = {"running": False, "until": 0.0, "last": ""}


# ---------------------------------------------------------------------------
# Netz (eine Stelle, damit Tests sie ersetzen koennen)
# ---------------------------------------------------------------------------
def _request(method, url, payload=None, headers=None):
    """HTTP-Aufruf -> (status, dict). Wirft nicht, sondern liefert Fehlertext."""
    data = None
    hdrs = {"Accept": "application/json", "User-Agent": "Jarvis/1.0"}
    hdrs.update(headers or {})
    if payload is not None:
        data = urllib.parse.urlencode(payload).encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(body) if body.strip() else {})
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(body) if body.strip() else {}
        except ValueError:
            parsed = {"raw": body[:500]}
        return exc.code, parsed
    except Exception as exc:  # Netz weg, DNS, Timeout
        return 0, {"error": "netz", "error_description": str(exc)}


def _client() -> tuple:
    return (secrets_store.get("GOOGLE_CLIENT_ID").strip(),
            secrets_store.get("GOOGLE_CLIENT_SECRET").strip())


def _token() -> str:
    """Gueltiges Access-Token (aus dem Refresh-Token), sonst leer."""
    with _LOCK:
        if _TOKEN_CACHE["access"] and _TOKEN_CACHE["expires"] > time.time() + 30:
            return _TOKEN_CACHE["access"]
    refresh = secrets_store.get("GOOGLE_REFRESH_TOKEN").strip()
    client_id, client_secret = _client()
    if not (refresh and client_id and client_secret):
        return ""
    status, data = _request("POST", _TOKEN_URL, {
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh,
        "grant_type": "refresh_token",
    })
    access = str(data.get("access_token") or "")
    if status == 200 and access:
        with _LOCK:
            _TOKEN_CACHE["access"] = access
            _TOKEN_CACHE["expires"] = time.time() + float(data.get("expires_in") or 3000)
        return access
    return ""


def _api(method, path, body=None, params=None):
    """Aufruf der Calendar-API mit einem frischen Access-Token."""
    token = _token()
    if not token:
        return 401, {"error": "kein_token"}
    url = _API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    data = None
    headers = {"Authorization": "Bearer " + token}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except ValueError:
            parsed = {"raw": raw[:400]}
        return exc.code, parsed
    except Exception as exc:
        return 0, {"error": "netz", "error_description": str(exc)}


# ---------------------------------------------------------------------------
# Anmeldung (Device Flow)
# ---------------------------------------------------------------------------
def _poll_login(device_code, interval, expires_in):
    interval = max(3, int(interval or 5))
    until = time.time() + float(expires_in or 600)
    with _LOCK:
        _LOGIN.update({"running": True, "until": until, "last": ""})
    client_id, client_secret = _client()
    while time.time() < until:
        time.sleep(interval)
        status, data = _request("POST", _TOKEN_URL, {
            "client_id": client_id,
            "client_secret": client_secret,
            "device_code": device_code,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        })
        if status == 200 and data.get("refresh_token"):
            secrets_store.set_value("GOOGLE_REFRESH_TOKEN", data["refresh_token"])
            secrets_store.set_value("GOOGLE_SCOPES", SCOPES)
            with _LOCK:
                _LOGIN.update({"running": False, "until": 0.0, "last": "ok"})
                _TOKEN_CACHE["access"] = str(data.get("access_token") or "")
                _TOKEN_CACHE["expires"] = time.time() + float(data.get("expires_in") or 3000)
            return
        err = str(data.get("error") or "")
        if err == "slow_down":
            interval += 5
        elif err not in ("authorization_pending", ""):
            with _LOCK:
                _LOGIN.update({"running": False, "until": 0.0,
                               "last": err or "fehler"})
            return
    with _LOCK:
        _LOGIN.update({"running": False, "until": 0.0, "last": "abgelaufen"})


def _find_client_json(raw: str) -> str:
    """Findet die client_secret-*.json (Pfad, Dateiname oder ~/Downloads)."""
    candidates = []
    for base in (raw, os.path.join(os.path.expanduser("~"), "Downloads", raw)):
        p = os.path.expandvars(os.path.expanduser(str(base)))
        if os.path.isfile(p):
            return p
        candidates.append(p)
    downloads = os.path.join(os.path.expanduser("~"), "Downloads")
    pattern = os.path.join(downloads, "*" + os.path.basename(raw).strip() + "*")
    found = sorted(glob.glob(pattern)) or sorted(
        glob.glob(os.path.join(downloads, "*client_secret*.json")))
    return found[-1] if found else ""


def _import_client_json(raw: str):
    """Uebernimmt Client-ID/Secret - gemeinsam mit allen Google-Werkzeugen."""
    from jarvis import google_oauth as oauth
    ok, msg, _kind = oauth.import_client_json(str(raw or ""))
    return ok, msg


def _login_step(client_json: str = ""):
    note = ""
    if str(client_json or "").strip():
        ok, msg = _import_client_json(client_json)
        if not ok:
            return False, msg
        note = msg + " "
    # Mit einem Desktop-Client laeuft der gemeinsame Browser-Login (alle
    # Dienste, alle Scopes) statt des begrenzten Geraetecodes.
    from jarvis import google_oauth as oauth
    if oauth.client_kind() == "desktop":
        return oauth.login(scopes=oauth.SCOPES_FULL)
    client_id, client_secret = _client()
    missing = []
    if not client_id:
        missing.append("GOOGLE_CLIENT_ID")
    if not client_secret:
        missing.append("GOOGLE_CLIENT_SECRET")
    if missing:
        for name in missing:
            try:
                secrets_store.request(
                    name,
                    label=("Google-OAuth-Client fuer den Kalender: " + name),
                    hint=("Google Cloud Console -> APIs & Dienste -> Anmelde"
                          "daten -> OAuth-Client-ID erstellen, Typ 'TVs and "
                          "Limited Input devices'. Der Wert heisst dort "
                          + ("Client-ID" if name.endswith("ID") else "Clientschluessel")),
                    url="https://console.cloud.google.com/apis/credentials",
                )
            except ValueError:
                pass
        return False, (
            "Mir fehlen noch " + " und ".join(missing) + ". Ich habe dafuer "
            "Eingabefelder geoeffnet - sobald du sie eingetragen hast, sag "
            "'jetzt einloggen', dann starte ich den Google-Code."
        )
    status, data = _request("POST", _DEVICE_URL, {
        "client_id": client_id,
        "scope": SCOPES,
    })
    if status != 200:
        return False, (
            "Google hat die Anmeldung abgelehnt (HTTP %s): %s"
            % (status, data.get("error_description") or data.get("error") or data)
        )
    device_code = str(data.get("device_code") or "")
    user_code = str(data.get("user_code") or "")
    url = str(data.get("verification_url") or "https://www.google.com/device")
    threading.Thread(
        target=_poll_login,
        args=(device_code, data.get("interval", 5), data.get("expires_in", 600)),
        daemon=True, name="google-login",
    ).start()
    return True, (
        note + f"Anmeldung gestartet. Geh auf {url} und gib den Code "
        f"{user_code} ein. Ich merke mir den Zugang automatisch, sobald du "
        "bestaetigt hast - danach laeuft der Kalender ohne weitere Anmeldung."
    )


# ---------------------------------------------------------------------------
# Zeiten
# ---------------------------------------------------------------------------
def _local_tz():
    return _dt.datetime.now().astimezone().tzinfo


_REL_RE = re.compile(
    r"^(heute|morgen|uebermorgen|übermorgen)"
    r"(?:\s+(abend|morgen|frueh|früh|nachmittag|mittag))?\b[\s,]*", re.I)
_WEEKDAY_RE = re.compile(
    r"^(?:(?:am|den|dem|kommenden|naechsten|nächsten)\s+)?"
    r"(montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonnabend|sonntag)"
    r"\b[\s,]*", re.I)
_WEEKDAY_INDEX = {"montag": 0, "dienstag": 1, "mittwoch": 2, "donnerstag": 3,
                  "freitag": 4, "samstag": 5, "sonnabend": 5, "sonntag": 6}
_LEAD_FILLER = re.compile(r"^(am|an|den|dem|um|fuer|für|ab|zum|zur)\s+", re.I)


def _clean(text):
    """Fuellwoerter/Leerzeichen weg, damit 'am 30.11. um 17 Uhr' lesbar wird."""
    raw = str(text or "").replace("\u00a0", " ").strip()
    for _ in range(3):
        new = _LEAD_FILLER.sub("", raw).strip()
        if new == raw:
            break
        raw = new
    return raw


def _clock(text, default_hour=9):
    """Uhrzeit aus einem Resttext: '17:00', '17.30 Uhr', '17 uhr', 'abends'."""
    low = str(text or "").lower()
    hit = re.search(r"(\d{1,2})(?:\s*[:.]\s*(\d{2}))?", low)
    if not hit:
        if "abend" in low or "nachmittag" in low:
            return 18, 0
        if "frueh" in low or "früh" in low or "morgen" in low:
            return 8, 0
        return default_hour, 0
    hour, minute = int(hit.group(1)), int(hit.group(2) or 0)
    if hour <= 12 and re.search(r"abend|nachmittag|\bpm\b", low) and hour < 12:
        hour += 12
    return hour, minute


def _combine(base_date, hour, minute):
    try:
        return _dt.datetime.combine(
            base_date, _dt.time(hour, minute)
        ).replace(tzinfo=_local_tz())
    except ValueError:
        return None


def _parse_start(text):
    raw = _clean(text)
    if not raw:
        return None
    low = raw.lower()
    # Umgangssprache: "heute 8 uhr", "morgen 6:30", "uebermorgen 9 Uhr"
    rel = _REL_RE.match(raw)
    if rel:
        word = rel.group(1).lower()
        part = (rel.group(2) or "").lower()
        days = 0 if word == "heute" else (1 if word == "morgen" else 2)
        default = 18 if part in ("abend", "nachmittag") else (
            8 if part in ("morgen", "frueh", "früh") else 9)
        hour, minute = _clock(raw[rel.end():], default)
        base = (_dt.datetime.now() + _dt.timedelta(days=days)).date()
        return _combine(base, hour, minute)
    # Wochentag: "Montag 8 Uhr", "am Freitag um 17 Uhr"
    wd = _WEEKDAY_RE.match(raw)
    if wd:
        target = _WEEKDAY_INDEX[wd.group(1).lower()]
        today = _dt.datetime.now().date()
        ahead = (target - today.weekday()) % 7
        hour, minute = _clock(raw[wd.end():])
        return _combine(today + _dt.timedelta(days=ahead), hour, minute)
    # "8 uhr" = heute um 8
    bare = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?\s*(uhr|h)?", low)
    if bare:
        hour, minute = int(bare.group(1)), int(bare.group(2) or 0)
        today = _dt.datetime.now()
        return _combine(today.date(), hour, minute)
    native = raw.replace("Z", "+00:00")
    # "um"/"uhr" sind Fuellwoerter: "30.11. um 17 Uhr" -> "30.11. 17"
    native = re.sub(r"\b(uhr|um)\b\s*", " ", native, flags=re.I)
    native = re.sub(r"\s+", " ", native.replace(",", " ")).strip()
    # Datum ohne Jahr: "30.11. 17:00", "30.11."
    short = re.fullmatch(
        r"(\d{1,2})\.\s*(\d{1,2})\.(?:\s*(\d{1,2})(?:[:.](\d{2}))?)?", native)
    if short:
        day, month = int(short.group(1)), int(short.group(2))
        hour, minute = int(short.group(3) or 0), int(short.group(4) or 0)
        year = _dt.datetime.now().year
        dt = _combine_ymd(year, month, day, hour, minute)
        if dt is None:
            return None
        if dt < _dt.datetime.now().astimezone() - _dt.timedelta(days=1):
            dt = _combine_ymd(year + 1, month, day, hour, minute) or dt
        return dt
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M",
                "%d.%m.%Y %H:%M", "%d.%m.%Y %H", "%Y-%m-%d %H",
                "%d.%m.%Y", "%Y-%m-%d", "%H:%M"):
        try:
            dt = _dt.datetime.strptime(native, fmt)
        except ValueError:
            continue
        if fmt == "%H:%M":
            dt = _dt.datetime.now().replace(hour=dt.hour, minute=dt.minute,
                                            second=0, microsecond=0)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_local_tz())
        return dt
    try:
        dt = _dt.datetime.fromisoformat(native)
        return dt if dt.tzinfo else dt.replace(tzinfo=_local_tz())
    except ValueError:
        return None


def _combine_ymd(year, month, day, hour, minute):
    try:
        return _dt.datetime(year, month, day, hour, minute).replace(tzinfo=_local_tz())
    except ValueError:
        return None


def _hint_missing_token():
    return ("Der Kalender ist noch nicht angemeldet. Sag 'jetzt einloggen' "
            "(action='login') - ich zeige dir dann einen Google-Code.")


# ---------------------------------------------------------------------------
# Aktionen
# ---------------------------------------------------------------------------
def _status():
    client_id, client_secret = _client()
    refresh = secrets_store.get("GOOGLE_REFRESH_TOKEN")
    with _LOCK:
        login = dict(_LOGIN)
    if refresh:
        token = _token()
        if token:
            return True, ("Google Kalender ist verbunden (Anmeldung gespeichert, "
                          "Token gueltig). action='termin' oder action='liste'.")
        return False, ("Anmeldung ist gespeichert, aber das Token wird von "
                       "Google abgelehnt (meist nach 7 Tagen im Status "
                       "'Testing'). Sag 'jetzt einloggen' fuer eine neue "
                       "Anmeldung.")
    if client_id and client_secret:
        return True, ("OAuth-Client ist hinterlegt, aber noch nicht angemeldet. "
                      "action='login' zeigt den Google-Code.")
    if login["running"]:
        return True, "Anmeldung laeuft - Code auf google.com/device eingeben."
    return False, ("Es fehlen noch GOOGLE_CLIENT_ID/GOOGLE_CLIENT_SECRET aus der "
                   "Google Cloud Console. action='login' oeffnet die "
                   "Eingabefelder.")


def _parse_end(text, begin):
    """Ende lesen; reine Uhrzeit bekommt das Datum des Beginns."""
    raw = _clean(text)
    if not raw:
        return None
    parsed = _parse_start(raw)
    if parsed is None:
        return None
    has_date = re.search(
        r"\d{1,2}\.\s*\d{1,2}\.|\d{4}-\d{2}-\d{2}"
        r"|heute|morgen|montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag",
        raw, re.I)
    if not has_date and parsed.date() != begin.date():
        parsed = _combine(begin.date(), parsed.hour, parsed.minute)
    return parsed


def _create_event(titel, start, dauer_minuten, ende=""):
    begin = _parse_start(start)
    if begin is None:
        shown = ("'" + str(start).strip() + "'") if str(start or "").strip() else "nichts"
        return False, (
            "Keinen Beginn erkannt (erhalten: %s). Geht so: "
            "startzeit='2026-11-30T17:00:00+01:00' oder datum='30.11.2026' "
            "mit uhrzeit='17:00' oder 'morgen 17 Uhr'." % shown)
    minutes = int(dauer_minuten or 60)
    end = _parse_end(ende, begin)
    if end is None or end <= begin:
        end = begin + _dt.timedelta(minutes=max(5, min(24 * 60, minutes)))
    body = {
        "summary": str(titel or "Termin"),
        "start": {"dateTime": begin.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }
    status, data = _api("POST", "/calendars/primary/events", body)
    if status in (200, 201):
        link = str(data.get("htmlLink") or "")
        return True, (f"Termin '{body['summary']}' ist im Google Kalender "
                      f"eingetragen: {begin.strftime('%d.%m.%Y %H:%M')} bis "
                      f"{end.strftime('%H:%M')}." + (f" {link}" if link else ""))
    if status == 401:
        return False, _hint_missing_token()
    return False, ("Google hat den Termin abgelehnt (HTTP %s): %s"
                   % (status, data.get("error", {}).get("message")
                      if isinstance(data.get("error"), dict)
                      else data.get("error_description") or data))


def _list_events(tage):
    days = max(1, min(60, int(tage or 7)))
    now = _dt.datetime.now().astimezone()
    status, data = _api("GET", "/calendars/primary/events", params={
        "timeMin": now.isoformat(),
        "timeMax": (now + _dt.timedelta(days=days)).isoformat(),
        "singleEvents": "true",
        "orderBy": "startTime",
        "maxResults": "10",
    })
    if status == 401:
        return False, _hint_missing_token()
    if status != 200:
        return False, ("Kalender konnte nicht gelesen werden (HTTP %s): %s"
                       % (status, data))
    items = data.get("items") or []
    if not items:
        return True, f"Keine Termine in den naechsten {days} Tagen."
    rows = []
    for item in items[:10]:
        begin = (item.get("start") or {}).get("dateTime") or (item.get("start") or {}).get("date")
        rows.append(f"- {begin} {item.get('summary') or '(ohne Titel)'}")
    return True, f"Naechste Termine ({len(rows)}):\n" + "\n".join(rows)


def _join_time(datum, uhrzeit, *times):
    """Modelle schicken die Zeit unter wechselnden Namen - alles einsammeln."""
    day = str(datum or "").strip()
    clock = str(uhrzeit or "").strip()
    if day and clock:
        return day + " " + clock
    for value in times:
        if str(value or "").strip():
            return str(value).strip()
    return day or clock


def run(action: str = "status", titel: str = "", start: str = "",
        dauer_minuten: int = 60, tage: int = 7, client_json: str = "",
        zeit: str = "", datum: str = "", uhrzeit: str = "",
        beschreibung: str = "", startzeit: str = "", beginn: str = "",
        von: str = "", endzeit: str = "", ende: str = "", bis: str = "",
        dauer: int = 0):
    what = str(action or "status").strip().lower()
    if what in ("status", "stand"):
        return _status()
    if what in ("login", "anmelden", "einloggen"):
        return _login_step(client_json)
    if what in ("termin", "eintrag", "create", "neu", "erstellen", "eintragen",
                "anlegen", "add", "termin_erstellen", "termin_eintragen"):
        if not _token():
            return False, _hint_missing_token()
        return _create_event(
            titel,
            _join_time(datum, uhrzeit, start, startzeit, beginn, von, zeit),
            int(dauer or dauer_minuten or 60),
            _join_time("", "", endzeit, ende, bis),
        )
    if what in ("liste", "list", "termine"):
        if not _token():
            return False, _hint_missing_token()
        return _list_events(tage)
    return False, ("Unbekannte Aktion '%s'. Erlaubt: status, login, termin, "
                   "liste." % what)
