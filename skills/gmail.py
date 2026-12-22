"""Gmail: Mails lesen, suchen und senden.

Nutzt den gemeinsamen Google-Zugang (jarvis.google_oauth). Voraussetzung:
einmal mit dem Desktop-Client anmelden (google_konto action=login) und die
Gmail-API im Google-Cloud-Projekt aktivieren.
"""
import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

from jarvis import google_oauth as oauth
from jarvis.config.settings import data_dir

TOOL = {
    "name": "gmail",
    "description": (
        "Echtes Gmail: action='liste' zeigt die neuesten Mails (optional "
        "query, z.B. 'is:unread', 'from:amazon'), action='lesen' oeffnet eine "
        "Mail per id, action='senden' verschickt eine Mail (an, betreff, "
        "text). Braucht den Google-Login mit Gmail-Rechten. WICHTIG: senden "
        "nur, wenn der Nutzer es ausdruecklich verlangt hat - nie doppelt "
        "schicken, nie Massenmails, keine Beleidigungen oder Drohungen an "
        "Dritte (so etwas sperrt das Google-Konto)."
    ),
    "parameters": {
        "action": {"type": "string", "description": "liste | lesen | senden"},
        "query": {"type": "string", "description": "Gmail-Suchfilter, z.B. 'is:unread' oder 'from:amazon'"},
        "anzahl": {"type": "integer", "description": "Wie viele Mails (1-20, Standard 10)"},
        "id": {"type": "string", "description": "Mail-ID fuer action=lesen"},
        "an": {"type": "string", "description": "Empfaenger (action=senden)"},
        "betreff": {"type": "string", "description": "Betreff (action=senden)"},
        "text": {"type": "string", "description": "Nachrichtentext (action=senden)"},
    },
    "required": [],
    "tier": 2,
}

_API = "https://gmail.googleapis.com/gmail/v1/users/me"

# Missbrauchs-Sperre fuer ausgehende Mail. Grund: Am 30.11.2026 hat Jarvis
# dreimal denselben beleidigenden Text an drei Adressen geschickt (jede Mail
# doppelt, ohne Rueckfrage). Google wertet das als Spam/Belastigung und hat
# das Konto daraufhin zur Wiederherstellung gesperrt. Deshalb: harte
# Obergrenzen, keine Doppel-Sendungen, kein Massenversand.
_MAX_PER_HOUR = 3
_MAX_PER_DAY = 10
_MAX_RECIPIENTS = 3


def _log_path() -> str:
    return os.path.join(data_dir(), "mail_sends.json")


def _read_log():
    try:
        with open(_log_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _write_log(entries) -> None:
    path = _log_path()
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump([e for e in entries if isinstance(e, dict)][-200:], fh,
                      ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except OSError:
        pass


def _recipients(an):
    return [x.strip().lower() for x in str(an or "").replace(";", ",").split(",")
            if x.strip()]


def _fingerprint(addr, betreff, text) -> str:
    raw = "%s|%s|%s" % (str(addr or "").strip().lower(),
                          str(betreff or "").strip().lower(),
                          str(text or "").strip())
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _text_fingerprint(betreff, text) -> str:
    raw = "%s|%s" % (str(betreff or "").strip().lower(),
                      str(text or "").strip())
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def send_guard(entries, an, betreff, text, now=None):
    """Darf diese Mail raus? Rueckgabe: (erlaubt, grund)."""
    now = time.time() if now is None else float(now)
    to = _recipients(an)
    if not to:
        return False, "kein Empfaenger"
    if len(to) > _MAX_RECIPIENTS:
        return False, ("Zu viele Empfaenger auf einmal (%d). Hoechstens %d pro "
                       "Mail - sonst sieht es fuer Google wie Spam aus."
                       % (len(to), _MAX_RECIPIENTS))
    day, hour = [], []
    for entry in entries:
        try:
            ts = float(entry.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if now - ts < 86400:
            day.append((ts, entry))
            if now - ts < 3600:
                hour.append((ts, entry))
    if len(hour) >= _MAX_PER_HOUR:
        return False, ("Sperre: schon %d Mails in der letzten Stunde. Google "
                       "wertet Haeufungen als Spam und sperrt notfalls das "
                       "Konto - spaeter weiterschicken." % len(hour))
    if len(day) >= _MAX_PER_DAY:
        return False, ("Tagesgrenze erreicht (%d Mails in 24 Stunden). Das ist "
                       "die Schutzgrenze fuer dein Google-Konto." % len(day))
    tfp = _text_fingerprint(betreff, text)
    if any(e.get("fp") == _fingerprint(addr, betreff, text)
           for _ts, e in day for addr in to):
        return False, ("Diese Mail ging schon raus (gleicher Empfaenger, "
                       "gleicher Text). Ich schicke sie nicht doppelt.")
    already = {str(e.get("to") or "").lower() for _ts, e in hour
               if e.get("tfp") == tfp}
    if len(already - set(to)) >= 2:
        return False, ("Derselbe Text ging in der letzten Stunde an %d andere "
                       "Empfaenger - das ist Massenversand. Sag ausdruecklich "
                       "Bescheid, wenn es wirklich an viele gehen soll."
                       % len(already - set(to)))
    return True, ""


def _record_sent(an, betreff, text) -> None:
    entries = _read_log()
    now = time.time()
    tfp = _text_fingerprint(betreff, text)
    for addr in _recipients(an):
        entries.append({"ts": now, "to": addr,
                        "betreff": str(betreff or "")[:120],
                        "fp": _fingerprint(addr, betreff, text), "tfp": tfp})
    _write_log(entries)


def _token_error():
    return False, ("Gmail ist noch nicht freigeschaltet. Einmal mit dem "
                   "Desktop-Client anmelden (google_konto action='login') und "
                   "die Gmail-API im Cloud-Projekt aktivieren - danach geht "
                   "alles ohne weitere Anmeldung.")


def _call(method, path, params=None, body=None, base=None):
    token = oauth.access_token()
    if not token:
        return 0, {"error": "kein Token"}
    url = (base or _API) + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = None
    headers = {"Authorization": "Bearer " + token,
               "Accept": "application/json", "User-Agent": "Jarvis/1.0"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            text = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(text) if text.strip() else {})
    except urllib.error.HTTPError as exc:
        text = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(text) if text.strip() else {}
        except ValueError:
            parsed = {"raw": text[:300]}
        return exc.code, parsed
    except Exception as exc:
        return 0, {"error": str(exc)}


def _hint(status, data):
    if status == 401:
        return _token_error()[1]
    if status == 403:
        return ("Google verweigert den Zugriff (403): Entweder fehlt das "
                "Gmail-Recht im Login (neu anmelden) oder die Gmail-API ist im "
                "Cloud-Projekt nicht aktiviert.")
    detail = data.get("error", {})
    if isinstance(detail, dict):
        detail = detail.get("message") or detail
    return "Google-Fehler (HTTP %s): %s" % (status, detail or data)


def _header(payload, name):
    for item in (payload or {}).get("headers") or []:
        if str(item.get("name", "")).lower() == name.lower():
            return str(item.get("value", ""))
    return ""


def _body_text(payload):
    """Sucht den Text-Teil einer Mail (rekursiv) und dekodiert ihn."""
    if not payload:
        return ""
    data = payload.get("body", {}).get("data")
    if data and payload.get("mimeType", "").startswith("text/"):
        try:
            return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        except Exception:
            return ""
    for part in payload.get("parts") or []:
        text = _body_text(part)
        if text:
            return text
    return ""


def _liste(query, anzahl):
    limit = max(1, min(20, int(anzahl or 10)))
    params = {"maxResults": str(limit)}
    if query:
        params["q"] = str(query)
    status, data = _call("GET", "/messages", params=params)
    if status != 200:
        return False, _hint(status, data)
    ids = [m.get("id") for m in data.get("messages") or []]
    if not ids:
        return True, "Keine Mail gefunden" + (" fuer '%s'" % query if query else "") + "."
    rows = []
    for mid in ids[:limit]:
        # metadataHeaders muss MEHRFACH gesendet werden (sonst ignoriert
        # Gmail den Parameter und liefert keine Kopfzeilen).
        s, msg = _call("GET", "/messages/" + str(mid), params=[
            ("format", "metadata"),
            ("metadataHeaders", "From"),
            ("metadataHeaders", "Subject"),
            ("metadataHeaders", "Date"),
        ])
        if s != 200:
            rows.append("- %s (nicht ladbar)" % mid)
            continue
        payload = msg.get("payload") or {}
        rows.append("- %s | %s | %s" % (
            _header(payload, "From")[:60] or "?",
            _header(payload, "Subject")[:80] or "(ohne Betreff)",
            _header(payload, "Date")[:25],
        ) + " | id=%s" % mid)
    return True, "%d Mail(s):\n" % len(rows) + "\n".join(rows)


def _lesen(mid):
    if not str(mid or "").strip():
        return False, "Fuer action='lesen' brauche ich die id aus action='liste'."
    status, data = _call("GET", "/messages/" + str(mid).strip(), params={"format": "full"})
    if status != 200:
        return False, _hint(status, data)
    payload = data.get("payload") or {}
    text = _body_text(payload)[:4000].strip()
    return True, ("Von: %s\nBetreff: %s\nDatum: %s\n\n%s"
                  % (_header(payload, "From"), _header(payload, "Subject"),
                     _header(payload, "Date"), text or "(kein Textteil)"))


def _senden(an, betreff, text):
    if not str(an or "").strip():
        return False, "Wem soll ich schreiben? (an=...)"
    allowed, why = send_guard(_read_log(), an, betreff, text)
    if not allowed:
        return False, "Nicht gesendet: " + why
    msg = EmailMessage()
    msg["To"] = str(an).strip()
    msg["Subject"] = str(betreff or "").strip() or "(ohne Betreff)"
    msg.set_content(str(text or "").strip() or " ")
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    status, data = _call("POST", "/messages/send", body={"raw": raw})
    if status in (200, 202):
        _record_sent(an, betreff, text)
        return True, "Mail an %s ist raus (Betreff: %s)." % (an, msg["Subject"])
    return False, _hint(status, data)


def run(action: str = "liste", query: str = "", anzahl: int = 10, id: str = "",
        an: str = "", betreff: str = "", text: str = ""):
    what = str(action or "liste").strip().lower()
    if not oauth.access_token():
        return _token_error()
    if what in ("liste", "list", "posteingang"):
        return _liste(query, anzahl)
    if what in ("lesen", "read", "oeffnen"):
        return _lesen(id)
    if what in ("senden", "send", "schreiben"):
        return _senden(an, betreff, text)
    return False, "Unbekannte Aktion '%s'. Erlaubt: liste, lesen, senden." % what
