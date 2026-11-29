"""Gmail: Mails lesen, suchen und senden.

Nutzt den gemeinsamen Google-Zugang (jarvis.google_oauth). Voraussetzung:
einmal mit dem Desktop-Client anmelden (google_konto action=login) und die
Gmail-API im Google-Cloud-Projekt aktivieren.
"""
import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

from jarvis import google_oauth as oauth

TOOL = {
    "name": "gmail",
    "description": (
        "Echtes Gmail: action='liste' zeigt die neuesten Mails (optional "
        "query, z.B. 'is:unread', 'from:amazon'), action='lesen' oeffnet eine "
        "Mail per id, action='senden' verschickt eine Mail (an, betreff, "
        "text). Braucht den Google-Login mit Gmail-Rechten."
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
    msg = EmailMessage()
    msg["To"] = str(an).strip()
    msg["Subject"] = str(betreff or "").strip() or "(ohne Betreff)"
    msg.set_content(str(text or "").strip() or " ")
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
    status, data = _call("POST", "/messages/send", body={"raw": raw})
    if status in (200, 202):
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
